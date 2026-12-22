"""
J.A.R.V.I.S. 2.0 Neural Text-To-Speech Gateway
Supports both synchronous single-shot speech and pipelined sentence-by-sentence
streaming speech via edge-tts (en-GB-RyanNeural) + pygame mixer.
"""
import re
import uuid
import queue
import asyncio
import logging
import threading
import concurrent.futures
from pathlib import Path
from typing import Optional
import edge_tts
import pygame

logger = logging.getLogger("jarvis.tts")

VOICE_VIETNAMESE = "vi-VN-NamMinhNeural"
VOICE_BRITISH = "en-GB-RyanNeural"
AUDIO_TEMP_DIR = Path("temp/audio_v2")
AUDIO_TEMP_DIR.mkdir(parents=True, exist_ok=True)

_mixer_initialized = False
_mixer_lock = threading.Lock()
_active_pipelines: set["SpeechPipeline"] = set()
_pipelines_lock = threading.Lock()


def sanitize_user_reply(text: str, allow_links: bool = False) -> str:
    """
    Cleans raw markdown asterisks, unrequested noisy URLs, and formatting artifacts
    for clean human-readable Telegram messages and UI output.
    """
    if not text:
        return ""
    t = text.strip()
    # Replace markdown links [Label](https://...) -> Label (or Label (url) if links explicitly requested)
    if allow_links:
        t = re.sub(r"\[([^\]]+)\]\((https?://[^\)]+)\)", r"\1 (\2)", t)
    else:
        t = re.sub(r"\[([^\]]+)\]\(https?://[^\)]+\)", r"\1", t)
        t = re.sub(r"\s*\|\s*URL:\s*https?://\S+", "", t, flags=re.IGNORECASE)
        t = re.sub(r"\(\s*https?://[^\)]+\s*\)", "", t)
        t = re.sub(r"https?://\S+", "", t)
        t = re.sub(r"\bwww\.\S+", "", t, flags=re.IGNORECASE)

    # Strip raw bold/italic/heading markers that look broken on plain Telegram text
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"__(.+?)__", r"\1", t)
    t = re.sub(r"(?m)^#{1,6}\s+", "", t)
    t = re.sub(r"(?<!`)`([^`\n]+)`(?!`)", r"\1", t)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    t = re.sub(r"\s{2,}", " ", t) if "\n" not in t else t
    return t.strip()


def clean_text_for_speech(text: str) -> str:
    """Strips markdown asterisks, bullet points, URLs, domain paths, and technical blobs for natural speech."""
    t = sanitize_user_reply(text, allow_links=False)
    t = re.sub(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)+/\S*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\{[^}]{12,}\}", "", t)
    t = re.sub(r"(?m)^[•\-\*]\s+", "", t)
    t = re.sub(r"[\*_`#\[\]]", "", t)
    t = re.sub(r"[\U00010000-\U0010ffff]", "", t)
    return " ".join(t.split()).strip()


def stop_active_speech() -> None:
    """Immediately stops any currently playing TTS audio and clears active queued pipelines (barge-in)."""
    with _pipelines_lock:
        pipelines = list(_active_pipelines)
    for p in pipelines:
        p.interrupt()
    try:
        if pygame.mixer.get_init() and pygame.mixer.music.get_busy():
            pygame.mixer.music.stop()
    except Exception:
        pass


def _ensure_mixer_init():
    global _mixer_initialized
    with _mixer_lock:
        if not _mixer_initialized or not pygame.mixer.get_init():
            try:
                pygame.mixer.init()
                _mixer_initialized = True
            except Exception as e:
                logger.warning(f"Could not initialize pygame mixer: {e}")


def _detect_voice_for_text(text: str) -> str:
    """Selects British voice (en-GB-RyanNeural) by default for English communication."""
    vi_pattern = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.IGNORECASE)
    if vi_pattern.search(text):
        return VOICE_VIETNAMESE
    return VOICE_BRITISH


async def synthesize_speech_file(text: str, output_path: str) -> bool:
    """Asynchronously generates MP3 speech file using neural voice with automatic language fallback."""
    clean_text = clean_text_for_speech(text)
    if not clean_text:
        return False
    primary_voice = _detect_voice_for_text(clean_text)
    fallback_voice = VOICE_BRITISH if primary_voice == VOICE_VIETNAMESE else VOICE_VIETNAMESE

    for voice in (primary_voice, fallback_voice):
        try:
            communicate = edge_tts.Communicate(clean_text, voice)
            await communicate.save(output_path)
            return True
        except Exception as e:
            logger.debug(f"Voice ({voice}) synthesis notice: {e}")
    logger.error("TTS synthesis failed on both primary and fallback voices.")
    return False


def _synthesize_blocking(text: str, output_path: str) -> bool:
    """Runs async TTS synthesis cleanly inside any worker thread."""
    try:
        return asyncio.run(synthesize_speech_file(text, output_path))
    except Exception as e:
        logger.debug(f"Blocking TTS note: {e}")
        return False


def _play_audio_file(temp_file: Path):
    """Plays an audio file safely via pygame mixer and removes it afterwards."""
    try:
        if not temp_file.exists():
            return
        _ensure_mixer_init()
        if pygame.mixer.get_init():
            pygame.mixer.music.load(str(temp_file))
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                pygame.time.Clock().tick(25)
            pygame.mixer.music.unload()
    except Exception as e:
        logger.error(f"Failed to play speech: {e}")
    finally:
        if temp_file.exists():
            try:
                temp_file.unlink()
            except Exception:
                pass


class SpeechPipeline:
    """
    Overlap-synthesizes and plays streamed sentences sequentially.
    Sentence N+1 synthesizes via edge-tts while Sentence N plays over speakers.
    """

    def __init__(self):
        self._queue: queue.Queue[Optional[tuple[concurrent.futures.Future, Path]]] = queue.Queue()
        self._synth_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self._interrupted = threading.Event()
        self._closed = False
        with _pipelines_lock:
            _active_pipelines.add(self)
        self._player_thread = threading.Thread(target=self._playback_loop, daemon=True)
        self._player_thread.start()

    def interrupt(self):
        """Stops playback immediately and discards remaining queued sentences."""
        self._interrupted.set()
        self._closed = True
        while not self._queue.empty():
            try:
                item = self._queue.get_nowait()
                if item is not None and item[1].exists():
                    try:
                        item[1].unlink()
                    except Exception:
                        pass
                self._queue.task_done()
            except Exception:
                break
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass

    def enqueue(self, sentence: str):
        """Queues a sentence for immediate background TTS synthesis and ordered playback."""
        if self._closed or self._interrupted.is_set():
            return
        clean = clean_text_for_speech(sentence)
        if not clean:
            return
        temp_file = AUDIO_TEMP_DIR / f"jarvis_{uuid.uuid4().hex[:8]}.mp3"
        fut = self._synth_pool.submit(_synthesize_blocking, clean, str(temp_file))
        self._queue.put((fut, temp_file))

    def _playback_loop(self):
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    self._queue.task_done()
                    break
                fut, temp_file = item
                try:
                    if not self._interrupted.is_set():
                        ok = fut.result(timeout=12.0)
                        if ok and not self._interrupted.is_set():
                            _play_audio_file(temp_file)
                except Exception as e:
                    logger.debug(f"Speech pipeline item skipped: {e}")
                finally:
                    if temp_file.exists():
                        try:
                            temp_file.unlink()
                        except Exception:
                            pass
                    self._queue.task_done()
        finally:
            with _pipelines_lock:
                _active_pipelines.discard(self)

    def finish(self, timeout_sec: float = 20.0):
        """Signals end of stream and waits up to timeout_sec for queued playback."""
        if not self._closed:
            self._closed = True
            self._queue.put(None)
        self._player_thread.join(timeout=timeout_sec)
        self._synth_pool.shutdown(wait=False)
        with _pipelines_lock:
            _active_pipelines.discard(self)


def speak(text: str) -> None:
    """Speaks the text aloud in Paul Bettany's British voice."""
    clean_text = clean_text_for_speech(text)
    if not clean_text:
        return
    temp_file = AUDIO_TEMP_DIR / f"jarvis_{uuid.uuid4().hex[:8]}.mp3"
    if _synthesize_blocking(clean_text, str(temp_file)):
        _play_audio_file(temp_file)
