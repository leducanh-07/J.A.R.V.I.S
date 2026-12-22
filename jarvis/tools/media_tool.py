"""
J.A.R.V.I.S. 2.0 Media Playback & Spotify Library Vision Tool
Provides deterministic Spotify playback, Shell URI searching, WinRT Library OCR perception,
direct sidebar playlist selection, and global hardware media key management.
"""
import io
import os
import re
import time
import asyncio
import ctypes
import logging
import urllib.parse
import webbrowser
from collections import deque
import win32gui
import win32con
import numpy as np
from typing import Optional, List, Dict, Any, Tuple

from jarvis.schemas.media import MediaPlaySchema, MediaControlSchema
from jarvis.core.tool_registry import registry
from jarvis.tools.screen_util import capture_desktop_image
from jarvis.tools.screen_inspector import _attach_input_desktop

logger = logging.getLogger("jarvis.tools.media")


def _get_screen_size() -> Tuple[int, int]:
    """Returns primary virtual/screen width and height dynamically."""
    try:
        user32 = ctypes.windll.user32
        w = int(user32.GetSystemMetrics(0) or 1920)
        h = int(user32.GetSystemMetrics(1) or 1080)
        if w > 0 and h > 0:
            return w, h
    except Exception:
        pass
    return 1920, 1080


def _find_spotify_hwnd() -> Optional[int]:
    """Finds visible Spotify main window HWND safely using process name and window title."""
    try:
        from jarvis.tools.window_tool import _find_window_by_name
        return _find_window_by_name("spotify")
    except Exception:
        return None


def _get_spotify_window_title() -> str:
    """Returns current window title of the Spotify Desktop main window."""
    hwnd = _find_spotify_hwnd()
    if not hwnd:
        return ""
    try:
        return (win32gui.GetWindowText(hwnd) or "").strip()
    except Exception:
        return ""


def _is_spotify_title_playing(title: str) -> bool:
    """Spotify Desktop changes window title from 'Spotify Premium'/'Spotify' to '<Artist> - <Song>' when playing."""
    if not title:
        return False
    low = title.strip().lower()
    if low in {"spotify", "spotify premium", "spotify free", "spotify - desktop"}:
        return False
    return " - " in title


def _get_spotify_audio_peak() -> float:
    """Samples Windows WASAPI peak audio meter across all Spotify processes (0.0 when silent/paused)."""
    try:
        import comtypes
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

        max_peak = 0.0
        for session in AudioUtilities.GetAllSessions():
            proc = getattr(session, "Process", None)
            if proc and "spotify" in (proc.name() or "").lower():
                try:
                    meter = session._ctl.QueryInterface(IAudioMeterInformation)
                    val = float(meter.GetPeakValue() or 0.0)
                    if val > max_peak:
                        max_peak = val
                except Exception:
                    continue
        return max_peak
    except Exception:
        return 0.0


def _is_spotify_audio_playing(threshold: float = 0.0005) -> bool:
    """Checks via WASAPI audio meter whether Spotify is actively outputting sound right now."""
    if _get_spotify_audio_peak() > threshold:
        return True
    time.sleep(0.08)
    return _get_spotify_audio_peak() > threshold


def _title_matches_query(title: str, query: str) -> bool:
    if not title or not query:
        return False
    t_low = title.lower()
    tokens = [tok for tok in re.findall(r"[^\W_]{3,}", query.lower())]
    return any(tok in t_low for tok in tokens)


async def _verify_spotify_started(
    prev_title: str,
    prev_playing: bool = False,
    query: str = "",
    timeout_sec: float = 1.8,
) -> Tuple[bool, str]:
    """
    Polls Spotify window title AND real WASAPI audio peak meter to verify that
    playback actually started (and matches requested query when provided).
    """
    deadline = time.monotonic() + max(0.3, timeout_sec)
    while True:
        cur_title = _get_spotify_window_title()
        cur_playing = _is_spotify_audio_playing()
        if query:
            matches_q = _title_matches_query(cur_title, query)
            if matches_q:
                if not _title_matches_query(prev_title, query):
                    if cur_playing or _is_spotify_title_playing(cur_title):
                        return True, cur_title
                elif cur_playing and (not prev_playing or cur_title != prev_title or matches_q):
                    return True, cur_title
        else:
            if not prev_playing and cur_playing:
                return True, cur_title
            if prev_playing and cur_title != prev_title and cur_playing:
                return True, cur_title

        if time.monotonic() >= deadline:
            return False, cur_title
        await asyncio.sleep(0.25)


def _focus_and_maximize_spotify() -> bool:
    """Brings Spotify to the foreground and enforces full-screen maximization."""
    hwnd = _find_spotify_hwnd()
    if not hwnd:
        return False
    try:
        from jarvis.tools.window_tool import _maximize_and_focus_hwnd
        return _maximize_and_focus_hwnd(hwnd)
    except Exception as e:
        logger.warning(f"Could not focus Spotify: {e}")
        return False


def _hover_coords_absolute(x: int, y: int):
    """Moves mouse cursor safely onto an element (e.g. Spotify Top Result card) to reveal hover Play button."""
    try:
        _attach_input_desktop()
        sw, sh = _get_screen_size()
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        nx = int(x * 65535 / max(1, sw - 1))
        ny = int(y * 65535 / max(1, sh - 1))
        user32.mouse_event(0x8000 | 0x0001, nx, ny, 0, 0)
    except Exception:
        pass


def _click_coords_absolute(x: int, y: int, clicks: int = 1):
    """Sends mouse click via C# desktop sidecar (auto-started if built), falling back to attached Win32 SetCursorPos + mouse_event."""
    try:
        from jarvis.bridge.win_sidecar import ensure_sidecar_running, sidecar
        if (sidecar.is_alive() or ensure_sidecar_running()) and sidecar.click(x, y, button="left", clicks=clicks):
            return
    except Exception:
        pass

    _attach_input_desktop()
    sw, sh = _get_screen_size()
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    nx = int(x * 65535 / max(1, sw - 1))
    ny = int(y * 65535 / max(1, sh - 1))

    for _ in range(clicks):
        user32.mouse_event(0x8000 | 0x0001, nx, ny, 0, 0)
        time.sleep(0.04)
        user32.mouse_event(0x8000 | 0x0002, nx, ny, 0, 0)
        time.sleep(0.04)
        user32.mouse_event(0x8000 | 0x0004, nx, ny, 0, 0)
        time.sleep(0.04)


def _find_spotify_green_play_button(
    img=None,
    region: Optional[Tuple[int, int, int, int]] = None,
) -> Optional[Tuple[int, int]]:
    """
    Detects genuine circular Spotify green Play buttons (#1DB954 / #1ED760) using
    connected-component clustering and geometric circularity/area filtering.
    Rejects thin green text, checkmarks, album artwork, and right-hand Now Playing panels.
    """
    try:
        if img is None:
            img = capture_desktop_image()
        if img is None:
            return None

        arr = np.array(img)
        if arr.ndim < 3 or arr.shape[2] < 3:
            return None

        img_h, img_w = arr.shape[:2]
        if region is not None:
            rx1, ry1, rx2, ry2 = region
            rx1 = max(0, min(img_w - 1, int(rx1)))
            ry1 = max(0, min(img_h - 1, int(ry1)))
            rx2 = max(rx1 + 1, min(img_w, int(rx2)))
            ry2 = max(ry1 + 1, min(img_h, int(ry2)))
        else:
            rx1, ry1 = 260, 100
            rx2 = min(img_w - 260, 1520) if img_w > 600 else img_w
            ry2 = min(img_h - 105, 950) if img_h > 260 else img_h
            if rx2 <= rx1 or ry2 <= ry1:
                rx1, ry1, rx2, ry2 = 0, 0, img_w, img_h

        sub = arr[ry1:ry2, rx1:rx2]
        r = sub[:, :, 0].astype(np.int16)
        g = sub[:, :, 1].astype(np.int16)
        b = sub[:, :, 2].astype(np.int16)

        mask = (
            (r >= 15) & (r <= 80) &
            (g >= 170) & (g <= 250) &
            (b >= 55) & (b <= 145) &
            ((g - r) >= 95) &
            ((g - b) >= 55)
        )
        if int(mask.sum()) < 420:
            return None

        cell = 4
        h_sub, w_sub = mask.shape
        gh = h_sub // cell
        gw = w_sub // cell
        if gh == 0 or gw == 0:
            return None

        grid = mask[: gh * cell, : gw * cell].reshape(gh, cell, gw, cell).any(axis=(1, 3))
        visited = np.zeros_like(grid, dtype=bool)

        candidates: List[Tuple[float, int, int]] = []
        occ_r, occ_c = np.where(grid)
        for sr, sc in zip(occ_r.tolist(), occ_c.tolist()):
            if visited[sr, sc]:
                continue
            comp_cells: List[Tuple[int, int]] = []
            q = deque([(sr, sc)])
            visited[sr, sc] = True
            while q:
                cr, cc = q.popleft()
                comp_cells.append((cr, cc))
                for nr, nc in ((cr - 1, cc), (cr + 1, cc), (cr, cc - 1), (cr, cc + 1)):
                    if 0 <= nr < gh and 0 <= nc < gw and grid[nr, nc] and not visited[nr, nc]:
                        visited[nr, nc] = True
                        q.append((nr, nc))

            if len(comp_cells) < 25:
                continue

            xs_all: List[np.ndarray] = []
            ys_all: List[np.ndarray] = []
            for cr, cc in comp_cells:
                py0, py1 = cr * cell, (cr + 1) * cell
                px0, px1 = cc * cell, (cc + 1) * cell
                lys, lxs = np.where(mask[py0:py1, px0:px1])
                if len(lxs):
                    xs_all.append(lxs + px0)
                    ys_all.append(lys + py0)

            if not xs_all:
                continue

            pxs = np.concatenate(xs_all)
            pys = np.concatenate(ys_all)
            area = int(len(pxs))
            if area < 420:
                continue

            bx1 = int(pxs.min())
            bx2 = int(pxs.max()) + 1
            by1 = int(pys.min())
            by2 = int(pys.max()) + 1
            bw = bx2 - bx1
            bh = by2 - by1
            if not (28 <= bw <= 90 and 28 <= bh <= 90):
                continue

            aspect = bw / max(1, bh)
            if not (0.68 <= aspect <= 1.45):
                continue

            fill = area / max(1, bw * bh)
            if fill < 0.35:
                continue

            cx = rx1 + int(np.mean(pxs))
            cy = ry1 + int(np.mean(pys))
            rank_score = float(area) - 0.5 * cy - 0.25 * cx
            candidates.append((rank_score, cx, cy))

        if not candidates:
            return None

        candidates.sort(key=lambda item: item[0], reverse=True)
        _, best_x, best_y = candidates[0]
        return best_x, best_y
    except Exception as e:
        logger.debug(f"Green button detection note: {e}")
    return None


def _click_spotify_play_button(
    region: Optional[Tuple[int, int, int, int]] = None,
) -> bool:
    """
    Scans the desktop (or target bounding region) for a verified circular green
    Spotify Play button (#1DB954 / #1ED760) and clicks its centroid.
    """
    coords = _find_spotify_green_play_button(region=region)
    if not coords:
        return False
    target_x, target_y = coords
    _click_coords_absolute(target_x, target_y)
    logger.info(f"Green Spotify Play button clicked at ({target_x}, {target_y})")
    return True


async def _ocr_spotify_search_anchors(img=None, query: str = "") -> Dict[str, Tuple[int, int]]:
    """
    Runs WinRT OCR across Spotify's main content pane (x >= 250, 120 <= y <= 880)
    to locate 'Top result' card coordinates, 'Songs' section header, and direct query hits.
    """
    anchors: Dict[str, Tuple[int, int]] = {}
    if img is None:
        img = capture_desktop_image()
    if img is None:
        return anchors

    try:
        import winsdk.windows.media.ocr as ocr
        import winsdk.windows.graphics.imaging as imaging
        import winsdk.windows.storage.streams as streams

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        mem_stream = streams.InMemoryRandomAccessStream()
        writer = streams.DataWriter(mem_stream)
        writer.write_bytes(buf.getvalue())
        await writer.store_async()
        await writer.flush_async()
        mem_stream.seek(0)
        decoder = await imaging.BitmapDecoder.create_async(mem_stream)
        software_bitmap = await decoder.get_software_bitmap_async()
        engine = ocr.OcrEngine.try_create_from_user_profile_languages()
        ocr_result = await engine.recognize_async(software_bitmap)

        q_tokens = [tok for tok in re.findall(r"[^\W_]{3,}", (query or "").lower())]

        for line in ocr_result.lines:
            if not line.words:
                continue
            bx = int(min(w.bounding_rect.x for w in line.words))
            by = int(min(w.bounding_rect.y for w in line.words))
            bx2 = int(max(w.bounding_rect.x + w.bounding_rect.width for w in line.words))
            by2 = int(max(w.bounding_rect.y + w.bounding_rect.height for w in line.words))
            if bx < 250 or not (110 <= by <= 880):
                continue

            txt = line.text.strip()
            low_txt = txt.lower()

            if "top_result" not in anchors and (
                low_txt in {"top result", "top results", "kết quả hàng đầu"}
                or low_txt.startswith("top result")
                or low_txt.startswith("kết quả hàng đầu")
            ):
                anchors["top_result"] = (bx, by)

            if "first_song_row" not in anchors and 480 <= bx <= 900 and 120 <= by <= 650:
                if re.match(r"^(?:song|bài hát)\s*[•·\-]", low_txt) or low_txt.startswith("song "):
                    anchors["first_song_row"] = (bx + 80, max(120, by - 14))

            if "songs" not in anchors and len(low_txt) <= 14 and (
                re.match(r"^(?:songs|bài hát|tracks?)$", low_txt)
            ):
                anchors["songs"] = (bx, by)

            if q_tokens and "query_hit" not in anchors and by >= 110 and bx >= 300:
                if any(tok in low_txt for tok in q_tokens):
                    anchors["query_hit"] = (int((bx + bx2) / 2), int((by + by2) / 2))

        if anchors:
            logger.info(f"Spotify OCR anchors: {anchors}")
    except Exception as e:
        logger.debug(f"Spotify search OCR anchor note: {e}")

    return anchors


async def get_spotify_library_items() -> List[Dict[str, Any]]:
    """
    Scans the Spotify 'Your Library' left sidebar via C# UI Automation first (exact Unicode),
    falling back to WinRT OCR when the native tree is unavailable.
    """
    try:
        from jarvis.bridge.win_sidecar import sidecar
        if sidecar.is_alive():
            uia_items = sidecar.list_spotify_library()
            if uia_items:
                logger.info(f"Retrieved {len(uia_items)} Spotify library items via C# UI Automation.")
                return uia_items
    except Exception:
        pass

    hwnd = _find_spotify_hwnd()
    if hwnd:
        _focus_and_maximize_spotify()
        time.sleep(0.3)

    img = capture_desktop_image()
    if not img:
        return []

    try:
        import winsdk.windows.media.ocr as ocr
        import winsdk.windows.graphics.imaging as imaging
        import winsdk.windows.storage.streams as streams

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        mem_stream = streams.InMemoryRandomAccessStream()
        writer = streams.DataWriter(mem_stream)
        writer.write_bytes(buf.getvalue())
        await writer.store_async()
        await writer.flush_async()
        mem_stream.seek(0)
        decoder = await imaging.BitmapDecoder.create_async(mem_stream)
        software_bitmap = await decoder.get_software_bitmap_async()
        engine = ocr.OcrEngine.try_create_from_user_profile_languages()
        ocr_result = await engine.recognize_async(software_bitmap)

        # Scan left sidebar bounding box (x < 380, 200 <= y <= 950)
        raw_lines = []
        for line in ocr_result.lines:
            bx = min(w.bounding_rect.x for w in line.words) if line.words else 0
            by = min(w.bounding_rect.y for w in line.words) if line.words else 0
            bw = max(w.bounding_rect.x + w.bounding_rect.width for w in line.words) - bx if line.words else 0
            bh = max(w.bounding_rect.y + w.bounding_rect.height for w in line.words) - by if line.words else 0
            if bx < 380 and 200 <= by <= 950:
                raw_lines.append({
                    "text": line.text.strip(),
                    "x": int(bx + bw / 2),
                    "y": int(by + bh / 2),
                    "by": by,
                })

        raw_lines.sort(key=lambda item: item["by"])

        items = []
        skip_phrases = ["Playlist •", "O Playlist", "Artist", "Album", "Downloaded", "Recents"]
        for line in raw_lines:
            txt = line["text"]
            if any(txt.startswith(p) for p in skip_phrases):
                continue
            # Normalize title
            clean_title = txt
            replacements = [
                ("cüa", "của"),
                ("son Ting", "Sơn Tùng"),
                ("Ting M-TP", "Sơn Tùng M-TP"),
                ("HOCBÅI", "HỌC BÀI"),
                ("cu6n", "siêu cuốn"),
                ("Nhac", "Nhạc"),
            ]
            for old, new in replacements:
                clean_title = re.sub(re.escape(old), new, clean_title, flags=re.IGNORECASE)

            items.append({
                "title": clean_title.strip(),
                "x": 150,  # Click safely in the row content area
                "y": line["y"],
            })

        return items
    except Exception as e:
        logger.error(f"Spotify library scan error: {e}")
        return []


async def play_spotify_library_item(query: Optional[str] = None) -> str:
    """
    Directly opens and plays a playlist or artist visible in the Spotify library sidebar.
    """
    _focus_and_maximize_spotify()
    time.sleep(0.3)

    items = await get_spotify_library_items()
    if not items:
        # Fallback to direct resume
        _send_hardware_media_key(0xB3)
        return "Resumed Spotify playback for you, sir."

    chosen_item = None
    clean_q = (query or "").lower().strip()

    # Filter out common inquiry tokens
    for ign in ["library", "my library", "thư viện", "any playlist", "any", "bất kì", "bất kỳ", "playlist", "ngẫu nhiên"]:
        clean_q = clean_q.replace(ign, "").strip()

    _LIBRARY_CHROME_IGNORE = {"main", "home", "search", "navigation", "your library", "playlists", "artists", "downloaded", "recents", "create"}

    valid_items = [
        it for it in items
        if len(it.get("title", "").strip()) >= 3 and it.get("title", "").strip().lower() not in _LIBRARY_CHROME_IGNORE
    ]
    if not valid_items:
        _send_hardware_media_key(0xB3)
        return "Resumed Spotify playback for you, sir."

    if clean_q:
        # Search best matching item (require >= 3 chars to avoid substring noise)
        for item in valid_items:
            t = item["title"].lower()
            if clean_q in t or (len(t) >= 4 and t in clean_q):
                chosen_item = item
                break

    if not chosen_item:
        # Pick prominent playlist from the top of the library
        for item in valid_items:
            if "playlist" in item["title"].lower() or "liked" in item["title"].lower() or "remix" in item["title"].lower():
                chosen_item = item
                break
        if not chosen_item:
            chosen_item = valid_items[0]

    logger.info(f"Selecting Spotify library item: '{chosen_item['title']}' at (150, {chosen_item['y']})")
    _click_coords_absolute(150, chosen_item["y"], clicks=1)
    time.sleep(0.5)

    # Click the green play button on the opened playlist page
    clicked_play = _click_spotify_play_button()
    if not clicked_play:
        # Fallback: click play button area or press Space
        _click_coords_absolute(405, 375)
        time.sleep(0.3)
        user32 = ctypes.windll.user32
        user32.keybd_event(0x20, 0, 0, 0)
        time.sleep(0.04)
        user32.keybd_event(0x20, 0, 2, 0)

    return f"Playing '{chosen_item['title']}' from your Spotify library for you, sir."


def _click_spotify_bottom_play_pause() -> bool:
    """Clicks Spotify's bottom player bar circular Play/Pause button ((left+right)//2, bottom-55)."""
    hwnd = _find_spotify_hwnd()
    if not hwnd:
        return False
    _focus_and_maximize_spotify()
    time.sleep(0.25)
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        cx = (left + right) // 2
        cy = bottom - 55
        _click_coords_absolute(cx, cy, clicks=1)
        logger.info(f"Clicked Spotify bottom Play/Pause button at ({cx}, {cy})")
        return True
    except Exception as e:
        logger.debug(f"Bottom Play/Pause click note: {e}")
        return False


def _send_spotify_appcommand(hwnd: int, cmd_id: int) -> bool:
    """Sends WM_APPCOMMAND (0x0319) directly to Spotify main window handle."""
    try:
        win32gui.PostMessage(hwnd, 0x0319, hwnd, cmd_id << 16)
        return True
    except Exception:
        return False


async def _format_spotify_playing_reply(now_title: str) -> str:
    """Refreshes Spotify window title briefly if still showing generic placeholder after audio starts."""
    if not _is_spotify_title_playing(now_title):
        await asyncio.sleep(0.3)
        refreshed = _get_spotify_window_title()
        if _is_spotify_title_playing(refreshed):
            now_title = refreshed
    if _is_spotify_title_playing(now_title):
        return f"Now playing '{now_title}' on Spotify for you, sir."
    return "Started playback on Spotify, sir."


async def _search_in_spotify_ui(query: str) -> bool:
    """
    Searches directly inside an already-open Spotify window by clicking its top-center search input
    (giving real Chromium keyboard focus), clearing, typing the query, and pressing Enter.
    Returns False if Spotify is not currently running.
    """
    hwnd = _find_spotify_hwnd()
    if not hwnd:
        return False

    _focus_and_maximize_spotify()
    await asyncio.sleep(0.35)

    try:
        left, top, right, _ = win32gui.GetWindowRect(hwnd)
        sx = (left + right) // 2
        sy = top + 33
        _click_coords_absolute(sx, sy, clicks=1)
        await asyncio.sleep(0.22)

        from jarvis.bridge.win_sidecar import ensure_sidecar_running, sidecar
        if sidecar.is_alive() or ensure_sidecar_running():
            sidecar.send_hotkey(["ctrl", "a"])
            await asyncio.sleep(0.08)
            sidecar.send_hotkey(["backspace"])
            await asyncio.sleep(0.08)
            sidecar.type_text(query)
            await asyncio.sleep(0.18)
            sidecar.send_hotkey(["enter"])
        else:
            import pyautogui
            import pyperclip
            _attach_input_desktop()
            pyperclip.copy(query)
            pyautogui.hotkey("ctrl", "a")
            await asyncio.sleep(0.08)
            pyautogui.press("backspace")
            await asyncio.sleep(0.08)
            pyautogui.hotkey("ctrl", "v")
            await asyncio.sleep(0.15)
            pyautogui.press("enter")

        logger.info(f"Typed Spotify UI search query at ({sx}, {sy}): '{query}'")
        await asyncio.sleep(1.8)
        return True
    except Exception as e:
        logger.debug(f"Spotify UI search bar note: {e}")
        return False


async def play_current_spotify_page() -> str:
    """
    Finds and clicks the green circular Play button on the currently open Spotify view
    (or triggers first Song / bottom player Play button), verifying via WASAPI audio peak.
    """
    _focus_and_maximize_spotify()
    await asyncio.sleep(0.35)

    prev_title = _get_spotify_window_title()
    was_playing = _is_spotify_audio_playing()

    # Attempt 1: Directly visible circular green Play button on the current view
    if _click_spotify_play_button():
        started, now_title = await _verify_spotify_started(prev_title, was_playing, timeout_sec=1.4)
        if started:
            return await _format_spotify_playing_reply(now_title)

    # Attempt 2: OCR-anchored first Song row, Top Result hover, or 'Songs' header
    anchors = await _ocr_spotify_search_anchors()
    if anchors.get("first_song_row"):
        fx, fy = anchors["first_song_row"]
        _click_coords_absolute(fx, fy, clicks=2)
        started, now_title = await _verify_spotify_started(prev_title, was_playing, timeout_sec=1.4)
        if started:
            return await _format_spotify_playing_reply(now_title)

    if anchors.get("top_result"):
        tx, ty = anchors["top_result"]
        _hover_coords_absolute(tx + 140, ty + 120)
        await asyncio.sleep(0.4)
        region = (max(250, tx - 30), ty + 15, tx + 520, ty + 290)
        if _click_spotify_play_button(region=region):
            started, now_title = await _verify_spotify_started(prev_title, was_playing, timeout_sec=1.3)
            if started:
                return await _format_spotify_playing_reply(now_title)

    if anchors.get("songs"):
        sx, sy = anchors["songs"]
        _hover_coords_absolute(sx + 30, sy + 52)
        await asyncio.sleep(0.25)
        _click_coords_absolute(sx + 150, sy + 52, clicks=2)
        started, now_title = await _verify_spotify_started(prev_title, was_playing, timeout_sec=1.3)
        if started:
            return await _format_spotify_playing_reply(now_title)

    # Attempt 3: Bottom player Play/Pause button (when track is paused) + global media key fallback
    if not _is_spotify_audio_playing():
        _click_spotify_bottom_play_pause()
        started, now_title = await _verify_spotify_started(prev_title, was_playing, timeout_sec=1.2)
        if started:
            return await _format_spotify_playing_reply(now_title)
        _send_hardware_media_key(0xB3)
        started, now_title = await _verify_spotify_started(prev_title, was_playing, timeout_sec=1.0)
        if started:
            return await _format_spotify_playing_reply(now_title)

    now_title = _get_spotify_window_title()
    if _is_spotify_audio_playing() and _is_spotify_title_playing(now_title):
        return f"Playback active on Spotify ('{now_title}'), sir."
    return "I pressed Play on Spotify, sir, though no active audio playback was detected yet."


def navigate_app_history(direction: str = "back", app_hint: str = "") -> str:
    """
    Navigates Backward or Forward in the active application.
    For Spotify Desktop, clicks its exact top-left Back (<) / Forward (>) chevron directly.
    """
    nav_dir = "forward" if direction.lower() == "forward" else "back"

    fg_proc = ""
    try:
        from jarvis.tools.screen_inspector import get_foreground_window_details
        fg_proc = (get_foreground_window_details().get("process") or "").lower()
    except Exception:
        pass

    is_spotify = (app_hint and app_hint.lower() == "spotify") or ("spotify" in fg_proc)
    if is_spotify:
        hwnd = _find_spotify_hwnd()
        if hwnd:
            _focus_and_maximize_spotify()
            time.sleep(0.25)
            try:
                left, top, _, _ = win32gui.GetWindowRect(hwnd)
                cx = (left + 110) if nav_dir == "forward" else (left + 85)
                cy = top + 33
                _click_coords_absolute(cx, cy, clicks=1)
                logger.info(f"Clicked Spotify {nav_dir} chevron at ({cx}, {cy})")
                return (
                    f"Navigated {nav_dir} to the {'next' if nav_dir == 'forward' else 'previous'} page on Spotify, sir."
                )
            except Exception as e:
                logger.debug(f"Spotify chevron navigation note: {e}")

    hotkey = ["alt", "right"] if nav_dir == "forward" else ["alt", "left"]
    try:
        from jarvis.bridge.win_sidecar import sidecar
        if sidecar.is_alive() and sidecar.send_hotkey(hotkey):
            return f"Navigated {nav_dir} to the {'next' if nav_dir == 'forward' else 'previous'} page, sir."
    except Exception:
        pass

    try:
        import pyautogui
        pyautogui.hotkey(*hotkey)
        return f"Navigated {nav_dir} to the {'next' if nav_dir == 'forward' else 'previous'} page, sir."
    except Exception as e:
        logger.debug(f"App history navigation note: {e}")
        return f"Could not trigger {nav_dir} navigation, sir."


@registry.register(name="play_media", schema_cls=MediaPlaySchema)
async def handle_play_media(params: MediaPlaySchema) -> str:
    """Dispatches media playback to Spotify or YouTube."""
    platform = params.platform.lower()
    query = (params.query or "").strip()
    item_type = params.item_type

    if platform == "spotify":
        logger.info(f"Triggering Spotify playback: '{query}' ({item_type})")

        # 1. Library playback ONLY when explicitly requesting library/playlist (never hijack song searches!)
        low_q = query.lower()
        wants_library = item_type == "playlist" or not query or any(
            k in low_q for k in ["library", "my library", "thư viện", "any playlist", "any", "bất kì", "bất kỳ", "random", "playlist"]
        )
        if wants_library:
            return await play_spotify_library_item(query)

        # 2. Direct in-app Search bar typing when Spotify is open, falling back to Shell URI launch
        prev_title = _get_spotify_window_title()
        prev_playing = _is_spotify_audio_playing()
        if not await _search_in_spotify_ui(query):
            encoded_query = urllib.parse.quote(query)
            webbrowser.open(f"spotify:search:{encoded_query}")
            await asyncio.sleep(2.0)
            _focus_and_maximize_spotify()
            await asyncio.sleep(0.45)

        # Strategy 1: Direct circular green Play button across main content pane (handles Top Result at (1405, 148))
        if _click_spotify_play_button():
            started, now_title = await _verify_spotify_started(
                prev_title, prev_playing, query, timeout_sec=1.6
            )
            if started:
                return await _format_spotify_playing_reply(now_title)

        # Strategy 2: OCR-Anchored 'top_result' hover OR 'first_song_row' / 'songs' double-click
        anchors = await _ocr_spotify_search_anchors(query=query)
        if anchors.get("top_result"):
            tx, ty = anchors["top_result"]
            _hover_coords_absolute(tx + 140, ty + 120)
            await asyncio.sleep(0.4)
            if _click_spotify_play_button():
                started, now_title = await _verify_spotify_started(
                    prev_title, prev_playing, query, timeout_sec=1.5
                )
                if started:
                    return await _format_spotify_playing_reply(now_title)

        if anchors.get("first_song_row"):
            fx, fy = anchors["first_song_row"]
            _click_coords_absolute(fx, fy, clicks=2)
            started, now_title = await _verify_spotify_started(
                prev_title, prev_playing, query, timeout_sec=1.5
            )
            if started:
                return await _format_spotify_playing_reply(now_title)

        if anchors.get("songs"):
            sx, sy = anchors["songs"]
            _hover_coords_absolute(sx + 30, sy + 52)
            await asyncio.sleep(0.25)
            _click_coords_absolute(sx + 150, sy + 52, clicks=2)
            started, now_title = await _verify_spotify_started(
                prev_title, prev_playing, query, timeout_sec=1.4
            )
            if started:
                return await _format_spotify_playing_reply(now_title)

        # Strategy 3: OCR query hit double-click
        if anchors.get("query_hit"):
            qx, qy = anchors["query_hit"]
            _click_coords_absolute(qx, qy, clicks=2)
            started, now_title = await _verify_spotify_started(
                prev_title, prev_playing, query, timeout_sec=1.4
            )
            if started:
                return await _format_spotify_playing_reply(now_title)

        now_title = _get_spotify_window_title()
        if _is_spotify_audio_playing() and _title_matches_query(now_title, query):
            return await _format_spotify_playing_reply(now_title)
        return (
            f"I opened Spotify search results for '{query}', sir, but Spotify did not start playing automatically. "
            "Please check the active Spotify window or ask me to press play."
        )

    elif platform == "youtube":
        logger.info(f"Triggering YouTube playback: '{query}'")
        encoded_query = urllib.parse.quote(query)
        url = f"https://www.youtube.com/results?search_query={encoded_query}"
        webbrowser.open(url)
        return f"Opening '{query}' on YouTube for you, sir."

    else:
        return f"Media platform '{platform}' is not currently supported, sir."


def _send_hardware_media_key(vk_code: int):
    """Sends global hardware media key event with KEYEVENTF_EXTENDEDKEY flag."""
    try:
        user32 = ctypes.windll.user32
        user32.keybd_event(vk_code, 0, 0x0001, 0)
        time.sleep(0.05)
        user32.keybd_event(vk_code, 0, 0x0001 | 0x0002, 0)
    except Exception as e:
        logger.debug(f"Media key error: {e}")


@registry.register(name="control_media", schema_cls=MediaControlSchema)
async def handle_control_media(params: MediaControlSchema) -> str:
    """Executes verified media playback control (WM_APPCOMMAND + Spotify UI fallback + hardware keys)."""
    action = params.action
    logger.info(f"Executing media action: {action}")

    VK_MEDIA_NEXT = 0xB0
    VK_MEDIA_PREV = 0xB1
    VK_MEDIA_PLAY_PAUSE = 0xB3
    APPCOMMAND_NEXT = 11
    APPCOMMAND_PREV = 12
    APPCOMMAND_PLAY_PAUSE = 14

    hwnd = _find_spotify_hwnd()

    if action in ["toggle", "pause", "resume"]:
        if hwnd:
            was_playing = _is_spotify_audio_playing()
            if action == "pause" and not was_playing:
                return "Spotify playback is already paused, sir."
            if action == "resume" and was_playing:
                cur_title = _get_spotify_window_title()
                return f"Spotify is already playing ('{cur_title}'), sir."

            _send_spotify_appcommand(hwnd, APPCOMMAND_PLAY_PAUSE)
            await asyncio.sleep(0.45)
            now_playing = _is_spotify_audio_playing()

            if now_playing == was_playing:
                _click_spotify_bottom_play_pause()
                await asyncio.sleep(0.45)
                now_playing = _is_spotify_audio_playing()

            if action == "pause":
                return "Paused Spotify playback, sir." if not now_playing else "Attempted to pause Spotify, sir, though audio is still active."
            if action == "resume":
                return "Resumed Spotify playback, sir." if now_playing else "Attempted to resume Spotify, sir, though no audio was detected."
            return "Toggled Spotify playback state, sir."

        _send_hardware_media_key(VK_MEDIA_PLAY_PAUSE)
        if action == "pause":
            return "Paused media playback, sir."
        elif action == "resume":
            return "Resumed media playback, sir."
        else:
            return "Toggled media playback state, sir."

    elif action == "next":
        if hwnd and _send_spotify_appcommand(hwnd, APPCOMMAND_NEXT):
            await asyncio.sleep(0.35)
            return "Skipped to the next track on Spotify, sir."
        _send_hardware_media_key(VK_MEDIA_NEXT)
        return "Skipped to the next track, sir."

    elif action == "previous":
        if hwnd and _send_spotify_appcommand(hwnd, APPCOMMAND_PREV):
            await asyncio.sleep(0.35)
            return "Returned to the previous track on Spotify, sir."
        _send_hardware_media_key(VK_MEDIA_PREV)
        return "Returned to the previous track, sir."

    else:
        return f"Media control action '{action}' is unrecognized, sir."
