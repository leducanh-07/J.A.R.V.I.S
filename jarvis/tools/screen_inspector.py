"""
J.A.R.V.I.S. 2.0 Omni-Visual Screen Inspector & UI Grounding Engine
Provides full-screen visual awareness, foreground application inspection,
and heuristic anchors for common non-text UI elements (Close, Minimize, Maximize, Address Bar).
"""
import io
import ctypes
import logging
import win32gui
import win32con
import win32service
import win32process
import psutil
from typing import Optional, Tuple, Dict, Any, List
from PIL import Image

from jarvis.tools.screen_util import capture_desktop_image

logger = logging.getLogger("jarvis.tools.inspector")


def _attach_input_desktop():
    """Attaches current thread to active input desktop."""
    try:
        user32 = ctypes.windll.user32
        hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
        if hdesk:
            user32.SetThreadDesktop(hdesk)
    except Exception:
        pass


def get_foreground_window_details() -> Dict[str, Any]:
    """Retrieves metadata of the currently active foreground application window."""
    _attach_input_desktop()
    try:
        hwnd = 0
        try:
            hwnd = win32gui.GetForegroundWindow()
        except Exception:
            pass

        if not hwnd or not win32gui.IsWindow(hwnd):
            # Fallback: discover the topmost visible user window via EnumDesktopWindows
            top_hwnds: List[int] = []

            def _top_cb(h, _):
                if win32gui.IsWindow(h) and win32gui.IsWindowVisible(h):
                    t = win32gui.GetWindowText(h).strip()
                    if t and t not in ["Program Manager", "Settings", "Nahimic", "Windows Input Experience"]:
                        r = win32gui.GetWindowRect(h)
                        if (r[2] - r[0]) > 200 and (r[3] - r[1]) > 200:
                            top_hwnds.append(h)
                return True

            try:
                hdesk = win32service.OpenInputDesktop(0, False, win32con.GENERIC_ALL)
                win32gui.EnumDesktopWindows(hdesk, _top_cb, None)
                if top_hwnds:
                    hwnd = top_hwnds[0]
            except Exception:
                try:
                    win32gui.EnumWindows(_top_cb, None)
                    if top_hwnds:
                        hwnd = top_hwnds[0]
                except Exception:
                    pass

        if not hwnd or not win32gui.IsWindow(hwnd):
            return {"hwnd": 0, "title": "Không xác định", "process": "system", "rect": (0, 0, 1920, 1080), "width": 1920, "height": 1080}

        title = win32gui.GetWindowText(hwnd).strip() or "Cửa sổ không tiêu đề"
        rect = win32gui.GetWindowRect(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        pname = "unknown"
        if psutil.pid_exists(pid):
            try:
                pname = psutil.Process(pid).name()
            except Exception:
                pass

        return {
            "hwnd": hwnd,
            "title": title,
            "process": pname,
            "rect": rect,  # (left, top, right, bottom)
            "width": max(0, rect[2] - rect[0]),
            "height": max(0, rect[3] - rect[1]),
        }
    except Exception as e:
        logger.debug(f"Foreground inspection note: {e}")
        return {"hwnd": 0, "title": "Desktop", "process": "explorer.exe", "rect": (0, 0, 1920, 1080), "width": 1920, "height": 1080}


def detect_common_ui_anchor(target_desc: str) -> Optional[Tuple[int, int]]:
    """
    Locates common non-text visual controls using geometry relative to the foreground window.
    Supports Close (X), Maximize, Minimize, Address Bar, Search Bar, Center.
    """
    desc = target_desc.lower().strip()
    fg = get_foreground_window_details()
    left, top, right, bottom = fg["rect"]
    w, h = fg["width"], fg["height"]

    # 1. Close Button (Nút X tắt ứng dụng)
    if any(k in desc for k in ["close button", "nút đóng", "nút tắt", "nút x", "close", "đóng cửa sổ"]):
        cx = right - 25
        cy = top + 15
        logger.info(f"🎯 Heuristic Anchor: Close Button at ({cx}, {cy})")
        return cx, cy

    # 2. Maximize Button (Nút phóng to)
    if any(k in desc for k in ["maximize button", "nút phóng to", "phóng to"]):
        cx = right - 70
        cy = top + 15
        logger.info(f"🎯 Heuristic Anchor: Maximize Button at ({cx}, {cy})")
        return cx, cy

    # 3. Minimize Button (Nút thu nhỏ)
    if any(k in desc for k in ["minimize button", "nút thu nhỏ", "thu nhỏ"]):
        cx = right - 115
        cy = top + 15
        logger.info(f"🎯 Heuristic Anchor: Minimize Button at ({cx}, {cy})")
        return cx, cy

    # 4. Address Bar (Thanh địa chỉ URL trình duyệt)
    if any(k in desc for k in ["address bar", "thanh địa chỉ", "thanh url", "url bar", "address"]):
        cx = left + (w // 2)
        cy = top + 80
        logger.info(f"🎯 Heuristic Anchor: Browser Address Bar at ({cx}, {cy})")
        return cx, cy

    # 5. Center of Screen / Center of Window
    if any(k in desc for k in ["center", "giữa màn hình", "chính giữa"]):
        cx = left + (w // 2)
        cy = top + (h // 2)
        logger.info(f"🎯 Heuristic Anchor: Center at ({cx}, {cy})")
        return cx, cy

    # 6. Green Play Button (Spotify)
    if "green" in desc and "play" in desc:
        from jarvis.tools.media_tool import _click_spotify_play_button
        # Handled in media_tool

    return None


async def inspect_desktop_state() -> str:
    """
    Captures screen and fuses native C# Windows UIA controls with full spatial WinRT OCR
    for accurate desktop and non-DOM application understanding.
    """
    fg = get_foreground_window_details()
    title = fg["title"]
    pname = fg["process"]

    # 1. Inspect native Windows UIA controls via C# Sidecar if online
    uia_controls: List[str] = []
    try:
        from jarvis.bridge.win_sidecar import sidecar
        if sidecar.is_alive():
            raw_ctrls = sidecar.call("uia.inspect_window", {"max_items": 25})
            if isinstance(raw_ctrls, list):
                for c in raw_ctrls[:15]:
                    cname = str(c.get("name", "")).strip()
                    if cname:
                        uia_controls.append(f"<{c.get('type', 'Ctrl')}> \"{cname[:40]}\" @({c.get('x')},{c.get('y')})")
    except Exception as e:
        logger.debug(f"UIA fusion skipped: {e}")

    # 2. Full spatial OCR lines across screen regions
    img = capture_desktop_image()
    ocr_lines: List[str] = []
    if img:
        try:
            import winsdk.windows.media.ocr as ocr
            import winsdk.windows.graphics.imaging as imaging
            import winsdk.windows.storage.streams as streams

            buf = io.BytesIO()
            img.save(buf, format="PNG")
            png_bytes = buf.getvalue()

            mem_stream = streams.InMemoryRandomAccessStream()
            writer = streams.DataWriter(mem_stream)
            writer.write_bytes(png_bytes)
            await writer.store_async()
            await writer.flush_async()
            mem_stream.seek(0)

            decoder = await imaging.BitmapDecoder.create_async(mem_stream)
            software_bitmap = await decoder.get_software_bitmap_async()
            engine = ocr.OcrEngine.try_create_from_user_profile_languages()
            ocr_result = await engine.recognize_async(software_bitmap)

            for line in ocr_result.lines[:24]:
                txt = line.text.strip()
                if len(txt) > 2:
                    ocr_lines.append(txt[:80])
        except Exception as e:
            logger.debug(f"OCR scan note: {e}")

    summary_parts = [
        f"The active screen is currently focused on '{title}' ({pname}), sir."
    ]
    if uia_controls:
        summary_parts.append(f"Interactive UIA controls: {', '.join(uia_controls[:8])}.")
    if ocr_lines:
        summary_parts.append(f"Visible items observed: {', '.join(ocr_lines[:10])}.")

    return " ".join(summary_parts)
