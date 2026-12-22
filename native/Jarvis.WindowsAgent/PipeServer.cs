using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Pipes;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace Jarvis.WindowsAgent;

public sealed class PipeServer
{
    public const string PipeName = "jarvis_ipc";
    private readonly HudWindow _hud;
    private readonly CancellationTokenSource _cts = new();

    public PipeServer(HudWindow hud)
    {
        _hud = hud;
    }

    public void Start()
    {
        // Run 4 concurrent async pipe server listeners for multi-client/reconnect resilience
        for (int i = 0; i < 4; i++)
        {
            _ = Task.Run(() => ListenLoopAsync(_cts.Token));
        }
    }

    public void Stop() => _cts.Cancel();

    private static PipeSecurity CreatePipeSecurity()
    {
        var ps = new PipeSecurity();
        var currentUser = WindowsIdentity.GetCurrent().User;
        if (currentUser != null)
            ps.AddAccessRule(new PipeAccessRule(currentUser, PipeAccessRights.FullControl, AccessControlType.Allow));
        var admins = new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null);
        ps.AddAccessRule(new PipeAccessRule(admins, PipeAccessRights.FullControl, AccessControlType.Allow));
        return ps;
    }

    private async Task ListenLoopAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            NamedPipeServerStream? pipe = null;
            try
            {
                try
                {
                    pipe = NamedPipeServerStreamAcl.Create(
                        PipeName,
                        PipeDirection.InOut,
                        4,
                        PipeTransmissionMode.Byte,
                        PipeOptions.Asynchronous,
                        0,
                        0,
                        CreatePipeSecurity());
                }
                catch
                {
                    pipe = new NamedPipeServerStream(
                        PipeName,
                        PipeDirection.InOut,
                        4,
                        PipeTransmissionMode.Byte,
                        PipeOptions.Asynchronous);
                }

                await pipe.WaitForConnectionAsync(ct);

                using var reader = new StreamReader(pipe, Encoding.UTF8, leaveOpen: true);
                using var writer = new StreamWriter(pipe, new UTF8Encoding(false), leaveOpen: true) { AutoFlush = true };

                while (pipe.IsConnected && !ct.IsCancellationRequested)
                {
                    string? line = await reader.ReadLineAsync(ct);
                    if (line == null) break;
                    if (string.IsNullOrWhiteSpace(line)) continue;

                    string responseJson = await HandleRequestAsync(line);
                    await writer.WriteLineAsync(responseJson);
                }
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch
            {
                await Task.Delay(100, CancellationToken.None);
            }
            finally
            {
                pipe?.Dispose();
            }
        }
    }

    private async Task<string> HandleRequestAsync(string rawJson)
    {
        string id = "";
        NativeInput.AttachInputDesktop();
        try
        {
            using var doc = JsonDocument.Parse(rawJson);
            var root = doc.RootElement;
            if (root.TryGetProperty("id", out var idProp))
                id = idProp.ToString();

            string method = root.TryGetProperty("method", out var mProp) ? (mProp.GetString() ?? "") : "";
            JsonElement prms = root.TryGetProperty("params", out var pProp) ? pProp : default;

            object? result = method switch
            {
                "ping" => new Dictionary<string, object>
                {
                    ["pong"] = true,
                    ["pid"] = Environment.ProcessId,
                    ["runtime"] = Environment.Version.ToString()
                },
                "window.list" => NativeInput.ListWindows(),
                "window.focus" => HandleWindowFocus(prms),
                "window.snap" => HandleWindowSnap(prms),
                "window.launch_chrome_cdp" => NativeInput.LaunchChromeWithCdp(GetStr(prms, "profile_dir", "data\\chrome_profile"), GetInt(prms, "port", 9222)),
                "dialog.select_file" => NativeInput.SelectOsFileDialog(GetStr(prms, "file_path")),
                "uia.inspect_window" => HandleUiaInspect(prms),
                "uia.list_spotify_library" => UiAutomationService.ListSpotifyLibrary(),
                "uia.find_element" => HandleUiaFind(prms),
                "uia.click_element" => HandleUiaClick(prms),
                "input.click" => HandleInputClick(prms),
                "input.drag" => HandleInputDrag(prms),
                "input.scroll" => HandleInputScroll(prms),
                "input.type" => HandleInputType(prms),
                "input.hotkey" => HandleInputHotkey(prms),
                "input.get_ptt_state" => NativeInput.GetPushToTalkState(GetStr(prms, "hotkey", "ctrl+space")),
                "hud.set_state" => HandleHudState(prms),
                "audio.get_devices" => AudioService.GetAudioDevices(),
                "audio.list_sessions" => AudioService.ListAppAudioSessions(),
                "audio.set_app_volume" => AudioService.SetAppAudioVolume(GetStr(prms, "app"), GetNullableFloat(prms, "level"), GetNullableBool(prms, "mute")),
                "audio.capture_once" => await HandleAudioCaptureOnce(prms),
                "audio.play_device" => await AudioService.PlayAudioFileToDeviceAsync(GetStr(prms, "path"), GetStr(prms, "device_hint", "cable input")),
                "process.check_hung" => NativeInput.CheckHungWindows(),
                "memory.purge_standby" => NativeInput.PurgeStandbyMemory(),
                _ => throw new InvalidOperationException($"Unknown RPC method: {method}")
            };

            return JsonSerializer.Serialize(new { id, ok = true, result });
        }
        catch (Exception ex)
        {
            return JsonSerializer.Serialize(new { id, ok = false, error = ex.Message });
        }
    }

    private static string GetStr(JsonElement el, string key, string def = "") =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.String
            ? (v.GetString() ?? def)
            : def;

    private static int GetInt(JsonElement el, string key, int def = 0) =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(key, out var v) && v.TryGetInt32(out int num)
            ? num
            : def;

    private static bool GetBool(JsonElement el, string key, bool def = false) =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(key, out var v) && (v.ValueKind == JsonValueKind.True || v.ValueKind == JsonValueKind.False)
            ? v.GetBoolean()
            : def;

    private static float? GetNullableFloat(JsonElement el, string key) =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(key, out var v) && v.TryGetSingle(out float num)
            ? num
            : null;

    private static bool? GetNullableBool(JsonElement el, string key) =>
        el.ValueKind == JsonValueKind.Object && el.TryGetProperty(key, out var v) && (v.ValueKind == JsonValueKind.True || v.ValueKind == JsonValueKind.False)
            ? v.GetBoolean()
            : null;

    private static bool HandleWindowFocus(JsonElement prms)
    {
        IntPtr hwnd = NativeInput.FindWindowByQuery(GetStr(prms, "app_name"));
        return NativeInput.FocusWindow(hwnd, GetBool(prms, "maximize", false));
    }

    private static bool HandleWindowSnap(JsonElement prms)
    {
        IntPtr hwnd = NativeInput.FindWindowByQuery(GetStr(prms, "app_name"));
        return NativeInput.SnapWindow(hwnd, GetStr(prms, "position", "left_half"));
    }

    private static object HandleUiaInspect(JsonElement prms)
    {
        string app = GetStr(prms, "app_name");
        IntPtr hwnd = string.IsNullOrEmpty(app) ? NativeInput.GetForegroundWindow() : NativeInput.FindWindowByQuery(app);
        return UiAutomationService.InspectElements(hwnd, GetInt(prms, "max_items", 60));
    }

    private static object? HandleUiaFind(JsonElement prms) =>
        UiAutomationService.FindElement(GetStr(prms, "query"), GetStr(prms, "app_name"));

    private static object HandleUiaClick(JsonElement prms) =>
        UiAutomationService.ClickElement(GetStr(prms, "query"), GetStr(prms, "app_name"), GetInt(prms, "clicks", 1));

    private static bool HandleInputClick(JsonElement prms)
    {
        NativeInput.Click(GetInt(prms, "x"), GetInt(prms, "y"), GetStr(prms, "button", "left"), GetInt(prms, "clicks", 1));
        return true;
    }

    private static bool HandleInputDrag(JsonElement prms)
    {
        NativeInput.Drag(GetInt(prms, "x1"), GetInt(prms, "y1"), GetInt(prms, "x2"), GetInt(prms, "y2"));
        return true;
    }

    private static bool HandleInputScroll(JsonElement prms)
    {
        NativeInput.Scroll(GetInt(prms, "delta", -360));
        return true;
    }

    private static bool HandleInputType(JsonElement prms)
    {
        NativeInput.TypeUnicode(GetStr(prms, "text"));
        return true;
    }

    private static bool HandleInputHotkey(JsonElement prms)
    {
        var keys = new List<string>();
        if (prms.ValueKind == JsonValueKind.Object && prms.TryGetProperty("keys", out var arr) && arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in arr.EnumerateArray())
                if (item.GetString() is { } s) keys.Add(s);
        }
        return NativeInput.SendHotkey(keys);
    }

    private object HandleHudState(JsonElement prms)
    {
        string? state = prms.ValueKind == JsonValueKind.Object && prms.TryGetProperty("state", out var s) ? s.GetString() : null;
        string? text = prms.ValueKind == JsonValueKind.Object && prms.TryGetProperty("text", out var t) ? t.GetString() : null;
        bool append = GetBool(prms, "append", false);
        bool visible = GetBool(prms, "visible", true);
        int progressPct = GetInt(prms, "progress_pct", -1);
        string? tasksSummary = prms.ValueKind == JsonValueKind.Object && prms.TryGetProperty("tasks_summary", out var tsProp) && tsProp.ValueKind == JsonValueKind.String
            ? tsProp.GetString()
            : null;

        _hud.Dispatcher.Invoke(() =>
        {
            if (visible && !_hud.IsVisible) _hud.Show();
            else if (!visible && _hud.IsVisible) _hud.Hide();
        });
        _hud.UpdateHud(state, text, append, progressPct, tasksSummary);
        return true;
    }

    private static async Task<object> HandleAudioCaptureOnce(JsonElement prms)
    {
        bool loopback = GetBool(prms, "loopback", false);
        int maxWait = GetInt(prms, "max_wait_ms", 6000);
        int maxPhrase = GetInt(prms, "max_phrase_ms", 10000);
        string wavB64 = await AudioService.CaptureSpeechOnceAsync(loopback, maxWait, maxPhrase);
        return new Dictionary<string, object> { ["wav_base64"] = wavB64, ["has_speech"] = !string.IsNullOrEmpty(wavB64) };
    }
}
