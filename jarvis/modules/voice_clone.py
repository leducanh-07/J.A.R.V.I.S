"""
J.A.R.V.I.S. 2.0 Virtual Microphone & Meeting Voice Actuator
Synthesizes spoken audio and directly routes it into VB-Audio Virtual Cable
to speak on behalf of Sir in Zoom or Google Meet classes.
"""
from __future__ import annotations
import io
import time
import uuid
import ctypes
import logging
import asyncio
from pathlib import Path
from typing import Optional
import edge_tts
import pygame
import soundcard as sc

logger = logging.getLogger("jarvis.modules.voice_clone")

TEMP_AUDIO_DIR = Path("temp/meeting_voice")
TEMP_AUDIO_DIR.mkdir(parents=True, exist_ok=True)

VOICE_VIETNAMESE = "vi-VN-NamMinhNeural"
VOICE_ENGLISH = "en-GB-RyanNeural"


def find_virtual_cable_speaker() -> Optional[sc.Speaker]:
    """Finds VB-Audio Virtual Cable (CABLE Input) speaker device."""
    try:
        speakers = sc.all_speakers()
        for spk in speakers:
            name_lower = spk.name.lower()
            if "cable input" in name_lower or "virtual cable" in name_lower:
                return spk
    except Exception as e:
        logger.debug(f"Speaker enumeration note: {e}")
    return None


def unmute_meeting() -> bool:
    """Toggles unmute in Zoom (Alt + A) or Google Meet (Ctrl + D)."""
    try:
        import pyautogui
        import win32gui
        import win32con

        # Find Zoom or Meet window
        zoom_hwnd = None
        def _enum_win(hwnd, _):
            nonlocal zoom_hwnd
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd).lower()
                if "zoom meeting" in title or "zoom" in title or "meet.google.com" in title:
                    zoom_hwnd = hwnd
                    return False
            return True

        win32gui.EnumWindows(_enum_win, None)

        if zoom_hwnd:
            win32gui.ShowWindow(zoom_hwnd, win32con.SW_SHOW)
            win32gui.SetForegroundWindow(zoom_hwnd)
            time.sleep(0.1)
            pyautogui.hotkey("alt", "a")
            logger.info("🎙️ Zoom unmuted via Alt + A.")
            return True
        else:
            # Fallback global Alt+A
            pyautogui.hotkey("alt", "a")
            return True
    except Exception as e:
        logger.warning(f"Could not toggle meeting unmute: {e}")
        return False


def mute_meeting() -> bool:
    """Re-mutes meeting (Alt + A)."""
    try:
        import pyautogui
        pyautogui.hotkey("alt", "a")
        logger.info("🔇 Zoom muted via Alt + A.")
        return True
    except Exception as e:
        logger.warning(f"Could not toggle meeting mute: {e}")
        return False


def _play_via_pygame_default(audio_file: Path) -> None:
    """Fallback playback to the default system speaker via pygame mixer."""
    pygame.mixer.init()
    pygame.mixer.music.load(str(audio_file))
    pygame.mixer.music.play()
    while pygame.mixer.music.get_busy():
        pygame.time.Clock().tick(20)
    pygame.mixer.music.unload()


async def speak_to_meeting(text: str, language: str = "vi") -> bool:
    """
    Synthesizes audio, unmutes meeting, streams audio directly into VB-Audio Virtual Cable
    via C# NAudio WASAPI (with speaker fallback), and re-mutes meeting.
    """
    voice = VOICE_VIETNAMESE if language == "vi" else VOICE_ENGLISH
    temp_file = TEMP_AUDIO_DIR / f"reply_{uuid.uuid4().hex[:8]}.mp3"

    try:
        # 1. Synthesize audio file cleanly
        communicate = edge_tts.Communicate(text, voice)
        await communicate.save(str(temp_file))

        # 2. Unmute meeting
        unmute_meeting()
        await asyncio.sleep(0.25)

        # 3. Route audio directly to Virtual Cable via C# NAudio WASAPI endpoint
        cable_speaker = find_virtual_cable_speaker()
        routed_via_sidecar = False
        try:
            from jarvis.bridge.win_sidecar import sidecar
            if sidecar.is_alive():
                hint = "cable input" if cable_speaker else ""
                logger.info(f"Routing meeting audio via C# NAudio WASAPI (device_hint='{hint or 'default'}')")
                routed_via_sidecar = await asyncio.to_thread(sidecar.play_audio_to_device, str(temp_file), hint)
        except Exception as e:
            logger.debug(f"Sidecar Virtual Cable note: {e}")

        if not routed_via_sidecar:
            logger.info("Using pygame fallback audio playback for meeting speech.")
            await asyncio.to_thread(_play_via_pygame_default, temp_file)

        await asyncio.sleep(0.25)
        # 4. Mute meeting back
        mute_meeting()
        return True

    except Exception as e:
        logger.error(f"Failed to speak to meeting: {e}")
        return False
    finally:
        if temp_file.exists():
            try:
                temp_file.unlink()
            except Exception:
                pass
