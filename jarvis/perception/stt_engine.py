"""
J.A.R.V.I.S. 3.x Local Bilingual STT Engine & App Glossary Normalizer (Cycle 2)
- Supports optional local CPU/INT8 faster-whisper (0 MB VRAM impact on RTX 3050) biased with
  Sir's installed app glossary from apps_cache.json.
- Falls back seamlessly to concurrent bilingual Google Speech Recognition (vi-VN + en-US).
- Applies whole-word regex normalization for frequent Vietnamese-English phonetic mishearings.
"""
from __future__ import annotations

import concurrent.futures
import io
import json
import logging
import os
import re
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger("jarvis.perception.stt")

VI_PATTERN = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.IGNORECASE)
VI_KEYWORDS = (
    "mở", "bật", "tắt", "đóng", "bài", "hát", "ca sĩ", "thư viện", "danh sách", "playlist", "phát", "nhạc",
    "màn hình", "chơi", "bất kì", "bất kỳ", "của", "trên", "trong", "ở", "hộ", "giúp", "cho", "xem", "coi",
    "thấy", "nhìn", "hieuthuhai", "mono", "sơn tùng", "son tung", "mtp", "đen vâu", "vũ", "jack",
)

CORE_GLOSSARY_TERMS = [
    "JARVIS",
    "Spotify",
    "Discord",
    "Chrome",
    "Antigravity",
    "Wuthering Waves",
    "Call of Duty",
    "COD",
    "VS Code",
    "Lark",
    "Zalo",
    "Rikkei",
    "Telegram",
    "PowerShell",
    "YouTube",
    "CapCut",
    "Cursor",
]

# Whole-word phonetic normalization rules for mixed Vietnamese-English transcripts
_GLOSSARY_REPLACEMENTS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"(?i)(?<!\w)(?:en\s*ti\s*gra\s*vi\s*ti|anti\s+gravity)(?!\w)"), "Antigravity"),
    (re.compile(r"(?i)(?<!\w)(?:sờ\s*pót\s*ti\s*phai|sportify|spot\s+ti\s+fi)(?!\w)"), "Spotify"),
    (re.compile(r"(?i)(?<!\w)(?:đít\s*cót|đít\s*cốt|dis\s+cord)(?!\w)"), "Discord"),
    (re.compile(r"(?i)(?<!\w)(?:gu\s*thơ\s*ring(?:\s*wây(?:s)?)?|wu\s*thơ\s*ring)(?!\w)"), "Wuthering Waves"),
    (re.compile(r"(?i)(?<!\w)(?:cờ\s*ô\s*đê|cô\s*ô\s*đê)(?!\w)"), "COD"),
    (re.compile(r"(?i)(?<!\w)(?:vi\s*ét\s*cốt|vê\s*ét\s*cốt|vs\s+code)(?!\w)"), "VS Code"),
    (re.compile(r"(?i)(?<!\w)(?:cơ\s*rôm|chờ\s*rôm)(?!\w)"), "Chrome"),
    (re.compile(r"(?i)(?<!\w)za\s*lô(?!\w)"), "Zalo"),
    (re.compile(r"(?i)(?<!\w)(?:ri\s*cây|ríc\s*cây)(?!\w)"), "Rikkei"),
    (re.compile(r"(?i)(?<!\w)(?:giao\s*vít|gia\s*vít|ja\s*vít|cha\s*vít)(?!\w)"), "Jarvis"),
)


def load_app_glossary(cache_path: Path = Path("apps_cache.json"), max_apps: int = 40) -> List[str]:
    """Collects core domain terms merged with installed workstation app names from apps_cache.json."""
    terms: List[str] = list(CORE_GLOSSARY_TERMS)
    seen = {t.lower() for t in terms}

    if cache_path.is_file():
        try:
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for app_name in raw.keys():
                    clean = str(app_name).strip()
                    if not clean or len(clean) > 28 or clean.lower() in seen:
                        continue
                    terms.append(clean)
                    seen.add(clean.lower())
                    if len(terms) >= max_apps:
                        break
        except Exception as e:
            logger.debug(f"Could not read apps_cache.json for STT glossary: {e}")
    return terms


def build_whisper_initial_prompt(cache_path: Path = Path("apps_cache.json")) -> str:
    """Builds a compact bilingual initial_prompt biasing faster-whisper toward Sir's apps and commands."""
    terms = load_app_glossary(cache_path=cache_path, max_apps=36)
    return "Commands for Sir in English and Vietnamese. Apps & terms: " + ", ".join(terms) + "."


def normalize_stt_transcript(text: str) -> str:
    """Normalizes known Vietnamese-English phonetic STT mishearings using strict word boundaries."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    for pattern, replacement in _GLOSSARY_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    return " ".join(cleaned.split())


def select_bilingual_transcript(res_vi: Optional[str], res_en: Optional[str]) -> Optional[str]:
    if res_vi and (VI_PATTERN.search(res_vi) or any(k in res_vi.lower() for k in VI_KEYWORDS)):
        return res_vi.strip()
    if res_en:
        return res_en.strip()
    return res_vi.strip() if res_vi else None


class BilingualSTTEngine:
    """CPU/INT8 faster-whisper primary engine with transparent bilingual Google STT fallback."""

    def __init__(self, model_size: Optional[str] = None, cache_path: Path = Path("apps_cache.json")):
        self.model_size = model_size or os.getenv("WHISPER_MODEL_SIZE", "base")
        self.cache_path = cache_path
        self._whisper_model = None
        self._whisper_unavailable = False
        self.initial_prompt = build_whisper_initial_prompt(cache_path=cache_path)

    def _get_whisper_model(self):
        if self._whisper_model is not None:
            return self._whisper_model
        if self._whisper_unavailable:
            return None
        try:
            from faster_whisper import WhisperModel  # type: ignore

            logger.info(f"Loading local CPU/INT8 faster-whisper ({self.model_size})...")
            self._whisper_model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
            return self._whisper_model
        except Exception as e:
            logger.debug(f"Local faster-whisper unavailable ({e}); using bilingual Google STT fallback.")
            self._whisper_unavailable = True
            return None

    def _transcribe_local_whisper(self, wav_bytes: bytes) -> Optional[str]:
        model = self._get_whisper_model()
        if model is None:
            return None
        try:
            segments, _info = model.transcribe(
                io.BytesIO(wav_bytes),
                initial_prompt=self.initial_prompt,
                vad_filter=True,
                beam_size=2,
            )
            text = " ".join(getattr(seg, "text", "").strip() for seg in segments).strip()
            return text or None
        except Exception as e:
            logger.debug(f"Local faster-whisper transcription fallback: {e}")
            return None

    def _transcribe_google_bilingual(self, wav_bytes: bytes) -> Optional[str]:
        try:
            import speech_recognition as sr

            r = sr.Recognizer()
            with sr.AudioFile(io.BytesIO(wav_bytes)) as src:
                audio = r.record(src)
            res_vi, res_en = None, None
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                f_vi = ex.submit(r.recognize_google, audio, language="vi-VN")
                f_en = ex.submit(r.recognize_google, audio, language="en-US")
                try:
                    res_vi = f_vi.result(timeout=6.0)
                except Exception:
                    pass
                try:
                    res_en = f_en.result(timeout=6.0)
                except Exception:
                    pass
            return select_bilingual_transcript(res_vi, res_en)
        except Exception as e:
            logger.debug(f"Google bilingual STT note: {e}")
            return None

    def transcribe_wav_bytes(self, wav_bytes: bytes) -> Optional[str]:
        """Transcribes 16kHz PCM WAV bytes via local faster-whisper (if available) or Google fallback, then normalizes."""
        if not wav_bytes:
            return None
        raw = self._transcribe_local_whisper(wav_bytes)
        if not raw:
            raw = self._transcribe_google_bilingual(wav_bytes)
        return normalize_stt_transcript(raw) if raw else None


stt_engine = BilingualSTTEngine()
