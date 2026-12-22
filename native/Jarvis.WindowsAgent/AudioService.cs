using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using NAudio.CoreAudioApi;
using NAudio.Wave;

namespace Jarvis.WindowsAgent;

public static class AudioService
{
    public static List<Dictionary<string, object>> GetAudioDevices()
    {
        var devices = new List<Dictionary<string, object>>();
        try
        {
            using var enumerator = new MMDeviceEnumerator();
            foreach (var dev in enumerator.EnumerateAudioEndPoints(DataFlow.All, DeviceState.Active))
            {
                devices.Add(new Dictionary<string, object>
                {
                    ["id"] = dev.ID,
                    ["name"] = dev.FriendlyName,
                    ["flow"] = dev.DataFlow.ToString()
                });
            }
        }
        catch { }
        return devices;
    }

    public static List<Dictionary<string, object>> ListAppAudioSessions()
    {
        var list = new List<Dictionary<string, object>>();
        try
        {
            using var enumerator = new MMDeviceEnumerator();
            using var dev = enumerator.GetDefaultAudioEndpoint(DataFlow.Render, Role.Multimedia);
            var sessions = dev.AudioSessionManager.Sessions;
            for (int i = 0; i < sessions.Count; i++)
            {
                using var s = sessions[i];
                int pid = (int)s.GetProcessID;
                string procName = "";
                try
                {
                    if (pid > 0) procName = Process.GetProcessById(pid).ProcessName;
                }
                catch { }
                string displayName = string.IsNullOrWhiteSpace(s.DisplayName) ? procName : s.DisplayName;
                list.Add(new Dictionary<string, object>
                {
                    ["pid"] = pid,
                    ["process"] = procName,
                    ["display_name"] = displayName,
                    ["volume"] = Math.Round(s.SimpleAudioVolume.Volume * 100f, 1),
                    ["muted"] = s.SimpleAudioVolume.Mute,
                    ["state"] = s.State.ToString()
                });
            }
        }
        catch { }
        return list;
    }

    public static Dictionary<string, object> SetAppAudioVolume(string appQuery, float? level0To100, bool? mute)
    {
        string q = (appQuery ?? "").Trim().ToLowerInvariant();
        if (string.IsNullOrEmpty(q))
            return new Dictionary<string, object> { ["ok"] = false, ["error"] = "missing_app_query" };

        int matched = 0;
        string matchedName = "";
        double lastVol = -1;
        bool lastMute = false;

        try
        {
            using var enumerator = new MMDeviceEnumerator();
            foreach (var dev in enumerator.EnumerateAudioEndPoints(DataFlow.Render, DeviceState.Active))
            {
                var sessions = dev.AudioSessionManager.Sessions;
                for (int i = 0; i < sessions.Count; i++)
                {
                    using var s = sessions[i];
                    int pid = (int)s.GetProcessID;
                    string procName = "";
                    try
                    {
                        if (pid > 0) procName = Process.GetProcessById(pid).ProcessName;
                    }
                    catch { }
                    string disp = s.DisplayName ?? "";
                    if (procName.ToLowerInvariant().Contains(q) || disp.ToLowerInvariant().Contains(q))
                    {
                        if (level0To100.HasValue)
                            s.SimpleAudioVolume.Volume = Math.Clamp(level0To100.Value / 100f, 0f, 1f);
                        if (mute.HasValue)
                            s.SimpleAudioVolume.Mute = mute.Value;

                        matched++;
                        if (string.IsNullOrEmpty(matchedName))
                            matchedName = !string.IsNullOrEmpty(procName) ? procName : disp;
                        lastVol = Math.Round(s.SimpleAudioVolume.Volume * 100f, 1);
                        lastMute = s.SimpleAudioVolume.Mute;
                    }
                }
            }
        }
        catch (Exception ex)
        {
            return new Dictionary<string, object> { ["ok"] = false, ["error"] = ex.Message };
        }

        return new Dictionary<string, object>
        {
            ["ok"] = matched > 0,
            ["matched"] = matched,
            ["app"] = matchedName,
            ["volume"] = lastVol,
            ["muted"] = lastMute
        };
    }

    /// <summary>
    /// Captures speech from the default microphone or speaker loopback using native WASAPI
    /// and local RMS Voice Activity Detection (zero subprocess spawn latency).
    /// Returns base64-encoded 16kHz mono PCM WAV or empty string on silence/timeout.
    /// </summary>
    public static async Task<string> CaptureSpeechOnceAsync(
        bool loopback = false,
        int maxWaitMs = 6000,
        int maxPhraseMs = 10000,
        double rmsThreshold = 0.015)
    {
        var tcs = new TaskCompletionSource<string>();
        using var ms = new MemoryStream();
        var targetFormat = new WaveFormat(16000, 16, 1);
        WaveFileWriter? writer = null;

        bool speechStarted = false;
        long speechStartTick = 0;
        long lastVoiceTick = 0;
        long startTick = Environment.TickCount64;

        try
        {
            IWaveIn capture = loopback ? new WasapiLoopbackCapture() : new WasapiCapture();
            writer = new WaveFileWriter(new IgnoreDisposeStream(ms), targetFormat);

            capture.DataAvailable += (_, e) =>
            {
                if (e.BytesRecorded <= 0) return;

                // Convert captured IEEE float or PCM chunk to 16kHz mono PCM16 and measure RMS
                byte[] pcm16 = ConvertTo16kMono(e.Buffer, e.BytesRecorded, capture.WaveFormat, out double rms);
                long now = Environment.TickCount64;

                if (rms >= rmsThreshold)
                {
                    if (!speechStarted)
                    {
                        speechStarted = true;
                        speechStartTick = now;
                    }
                    lastVoiceTick = now;
                }

                if (speechStarted && pcm16.Length > 0)
                {
                    writer.Write(pcm16, 0, pcm16.Length);
                }

                bool timedOutWaiting = !speechStarted && (now - startTick) >= maxWaitMs;
                bool silenceAfterSpeech = speechStarted && (now - lastVoiceTick) >= 900;
                bool phraseLimitReached = speechStarted && (now - speechStartTick) >= maxPhraseMs;

                if (timedOutWaiting || silenceAfterSpeech || phraseLimitReached)
                {
                    try { capture.StopRecording(); } catch { }
                }
            };

            capture.RecordingStopped += (_, _) =>
            {
                try
                {
                    writer?.Flush();
                    writer?.Dispose();
                    writer = null;
                    capture.Dispose();
                    tcs.TrySetResult(speechStarted && ms.Length > 1000 ? Convert.ToBase64String(ms.ToArray()) : "");
                }
                catch
                {
                    tcs.TrySetResult("");
                }
            };

            capture.StartRecording();
            using var cts = new CancellationTokenSource(maxWaitMs + maxPhraseMs + 1500);
            cts.Token.Register(() =>
            {
                try { capture.StopRecording(); } catch { }
                tcs.TrySetResult("");
            });

            return await tcs.Task;
        }
        catch
        {
            writer?.Dispose();
            return "";
        }
    }

    /// <summary>
    /// Streams an MP3/WAV audio file directly into a named WASAPI render endpoint (e.g. VB-Audio CABLE Input).
    /// </summary>
    public static async Task<bool> PlayAudioFileToDeviceAsync(string audioPath, string deviceHint = "cable input")
    {
        if (string.IsNullOrWhiteSpace(audioPath) || !File.Exists(audioPath))
            return false;

        try
        {
            using var enumerator = new MMDeviceEnumerator();
            MMDevice? targetDevice = null;
            string hintLow = (deviceHint ?? "").Trim().ToLowerInvariant();
            if (!string.IsNullOrEmpty(hintLow))
            {
                foreach (var dev in enumerator.EnumerateAudioEndPoints(DataFlow.Render, DeviceState.Active))
                {
                    if (dev.FriendlyName.ToLowerInvariant().Contains(hintLow))
                    {
                        targetDevice = dev;
                        break;
                    }
                }
            }
            targetDevice ??= enumerator.GetDefaultAudioEndpoint(DataFlow.Render, Role.Multimedia);

            using var reader = new AudioFileReader(audioPath);
            using var output = new WasapiOut(targetDevice, AudioClientShareMode.Shared, true, 120);
            var done = new TaskCompletionSource<bool>();
            output.PlaybackStopped += (_, _) => done.TrySetResult(true);
            output.Init(reader);
            output.Play();
            await done.Task;
            return true;
        }
        catch
        {
            return false;
        }
    }

    private static byte[] ConvertTo16kMono(byte[] buffer, int bytesRecorded, WaveFormat srcFmt, out double rms)
    {
        rms = 0.0;
        if (srcFmt.Encoding != WaveFormatEncoding.IeeeFloat || srcFmt.BitsPerSample != 32)
            return [];

        int channels = Math.Max(1, srcFmt.Channels);
        int sampleFrames = bytesRecorded / (4 * channels);
        if (sampleFrames == 0) return [];

        double step = srcFmt.SampleRate / 16000.0;
        int outFrames = (int)Math.Floor(sampleFrames / step);
        if (outFrames <= 0) return [];

        byte[] outBytes = new byte[outFrames * 2];
        double sumSq = 0.0;

        for (int i = 0; i < outFrames; i++)
        {
            int srcIdx = Math.Min(sampleFrames - 1, (int)(i * step));
            float mono = 0f;
            for (int c = 0; c < channels; c++)
                mono += BitConverter.ToSingle(buffer, (srcIdx * channels + c) * 4);
            mono /= channels;

            sumSq += mono * mono;
            short s16 = (short)Math.Clamp(mono * 32767f, short.MinValue, short.MaxValue);
            outBytes[i * 2] = (byte)(s16 & 0xFF);
            outBytes[i * 2 + 1] = (byte)((s16 >> 8) & 0xFF);
        }

        rms = Math.Sqrt(sumSq / outFrames);
        return outBytes;
    }

    private sealed class IgnoreDisposeStream(Stream inner) : Stream
    {
        public override bool CanRead => inner.CanRead;
        public override bool CanSeek => inner.CanSeek;
        public override bool CanWrite => inner.CanWrite;
        public override long Length => inner.Length;
        public override long Position { get => inner.Position; set => inner.Position = value; }
        public override void Flush() => inner.Flush();
        public override int Read(byte[] buffer, int offset, int count) => inner.Read(buffer, offset, count);
        public override long Seek(long offset, SeekOrigin origin) => inner.Seek(offset, origin);
        public override void SetLength(long value) => inner.SetLength(value);
        public override void Write(byte[] buffer, int offset, int count) => inner.Write(buffer, offset, count);
        protected override void Dispose(bool disposing) { }
    }
}
