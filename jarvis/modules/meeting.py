"""
J.A.R.V.I.S. 2.0 Lecture Listener & Wake Detection Module
Listens to incoming online lecture audio (Zoom / Google Meet / Teams)
via Windows WASAPI Loopback Capture without picking up ambient room noise.
"""
from __future__ import annotations
import io
import time
import wave
import logging
import asyncio
import threading
from typing import Optional, List, Callable
import numpy as np
import soundcard as sc
import speech_recognition as sr

logger = logging.getLogger("jarvis.modules.meeting")

DEFAULT_TRIGGERS = [
    "đức anh",
    "bạn đức anh",
    "lê đức anh",
    "anh đức anh",
    "duc anh",
    "bạn duc anh",
    "le duc anh",
]


class MeetingMonitor:
    def __init__(
        self,
        trigger_words: Optional[List[str]] = None,
        on_trigger_detected: Optional[Callable[[str], None]] = None,
        sample_rate: int = 16000,
        chunk_seconds: float = 3.5,
        energy_threshold: float = 0.015,
    ):
        self.trigger_words = [w.lower() for w in (trigger_words or DEFAULT_TRIGGERS)]
        self.on_trigger_detected = on_trigger_detected
        self.sample_rate = sample_rate
        self.chunk_seconds = chunk_seconds
        self.energy_threshold = energy_threshold

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._recognizer = sr.Recognizer()

    def is_active(self) -> bool:
        return self._running

    def _transcribe_audio_chunk(self, audio_data: np.ndarray) -> Optional[str]:
        """Converts float numpy audio array to 16-bit PCM WAV and performs speech recognition."""
        try:
            # Check energy gating
            rms = np.sqrt(np.mean(audio_data ** 2))
            if rms < self.energy_threshold:
                return None

            int16_data = np.int16(audio_data * 32767)
            wav_buf = io.BytesIO()
            with wave.open(wav_buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.sample_rate)
                wf.writeframes(int16_data.tobytes())

            wav_buf.seek(0)
            with sr.AudioFile(wav_buf) as source:
                audio = self._recognizer.record(source)

            # Transcribe Vietnamese
            text = self._recognizer.recognize_google(audio, language="vi-VN")
            return text.strip()
        except sr.UnknownValueError:
            return None
        except Exception as e:
            logger.debug(f"STT chunk note: {e}")
            return None

    def _loopback_listen_thread(self):
        """Worker thread recording speaker loopback with sliding-window VAD phrase accumulation."""
        logger.info("🎧 WASAPI Loopback listener (sliding VAD) started.")
        try:
            spk = sc.default_speaker()
            mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
            if not mic:
                logger.error("Could not obtain loopback microphone device.")
                return

            subchunk_frames = int(self.sample_rate * 0.5)
            phrase_chunks: List[np.ndarray] = []
            silent_subchunks = 0

            with mic.recorder(samplerate=self.sample_rate, channels=1) as recorder:
                while self._running:
                    data = recorder.record(numframes=subchunk_frames)
                    if data is None or len(data) == 0:
                        continue

                    mono_data = data[:, 0] if data.ndim > 1 else data
                    rms = float(np.sqrt(np.mean(mono_data ** 2)))

                    if rms >= self.energy_threshold:
                        phrase_chunks.append(mono_data)
                        silent_subchunks = 0
                    elif phrase_chunks:
                        silent_subchunks += 1
                        phrase_chunks.append(mono_data)

                    # Flush complete utterance on ~1s pause or max duration (~6s) to preserve whole words
                    should_flush = bool(phrase_chunks) and (silent_subchunks >= 2 or len(phrase_chunks) >= 12)
                    if should_flush:
                        full_audio = np.concatenate(phrase_chunks)
                        phrase_chunks.clear()
                        silent_subchunks = 0
                        transcript = self._transcribe_audio_chunk(full_audio)
                        if transcript:
                            logger.info(f"🎓 Lecture audio: '{transcript}'")
                            lower_text = transcript.lower()
                            if any(trigger in lower_text for trigger in self.trigger_words):
                                logger.warning(f"🚨 TRIGGER DETECTED: Sir was mentioned: '{transcript}'")
                                if self.on_trigger_detected:
                                    self.on_trigger_detected(transcript)

        except Exception as e:
            logger.error(f"Loopback listener thread error: {e}")
        finally:
            self._running = False
            logger.info("WASAPI Loopback listener terminated.")

    def start(self) -> bool:
        if self._running:
            return False
        self._running = True
        self._thread = threading.Thread(target=self._loopback_listen_thread, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> bool:
        if not self._running:
            return False
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)
        return True


# Global singleton instance
meeting_monitor = MeetingMonitor()
