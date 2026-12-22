"""
J.A.R.V.I.S. 2.0 Visual Computer-Use & Motor Control Tool
Integrates sub-200ms WinRT Media OCR, heuristic UI icon grounding,
coordinate clicks, drag-and-drop, system shortcuts, and screen inspection.
"""
import io
import re
import time
import logging
import asyncio
from typing import Optional, Tuple, List
import pyautogui
import pyperclip

from jarvis.schemas.vision import VisionInteractSchema
from jarvis.core.tool_registry import registry
from jarvis.tools.screen_util import capture_desktop_image
from jarvis.tools.screen_inspector import detect_common_ui_anchor, inspect_desktop_state

logger = logging.getLogger("jarvis.tools.vision")

pyautogui.FAILSAFE = False


def _clean_target_text(target: str) -> str:
    """Strips conversational noise phrases to extract core visual anchor words."""
    if not target:
        return ""
    raw = target.lower().strip()
    noise_phrases = [
        "click into the", "click on the", "click onto the", "click into", "click on", "click",
        "double click on", "double click", "right click on", "right click",
        "press the button", "press button", "press on", "press",
        "bấm vào nút", "nhấn vào nút", "click vào nút", "nhấp vào nút",
        "bấm nút", "nhấn nút", "click nút", "nhấp nút", "nút", "ô", "mục",
        "button", "icon", "tab", "link",
        "on the screen", "on screen", "trên màn hình", "ở màn hình",
        "please", "sir", "for me", "hộ tôi", "giúp tôi", "cho tôi"
    ]
    for noise in sorted(noise_phrases, key=len, reverse=True):
        raw = raw.replace(noise, " ")
    cleaned = " ".join(raw.split()).strip()
    return cleaned if cleaned else target.strip()


_SHORT_EXACT_OCR_KEYWORDS = {
    "play", "pause", "back", "next", "prev", "home", "stop", "like", "mute", "open"
}


def _match_ocr_lines(lines, search_keyword: str) -> Optional[Tuple[int, int]]:
    """
    Matches target text against WinRT OCR lines using strict whole-word priority first,
    never allowing short control words like 'play' to substring-match 'Playlists'.
    """
    if not search_keyword:
        return None

    whole_re = re.compile(rf"(?<!\w){re.escape(search_keyword)}(?!\w)", re.IGNORECASE)
    kw_tokens = [t for t in re.findall(r"[^\W_]+", search_keyword.lower()) if t]

    # 1. Whole-word / exact phrase match in line text
    for line in lines:
        line_text = getattr(line, "text", "") or ""
        if whole_re.search(line_text):
            words = getattr(line, "words", []) or []
            matching_words = [
                w for w in words
                if w.text.lower() in kw_tokens or whole_re.search(w.text)
            ]
            if not matching_words:
                matching_words = [
                    w for w in words
                    if any(re.search(rf"(?<!\w){re.escape(t)}(?!\w)", w.text, re.IGNORECASE) for t in kw_tokens)
                ]
            if matching_words:
                min_x = min(w.bounding_rect.x for w in matching_words)
                max_x = max(w.bounding_rect.x + w.bounding_rect.width for w in matching_words)
                min_y = min(w.bounding_rect.y for w in matching_words)
                max_y = max(w.bounding_rect.y + w.bounding_rect.height for w in matching_words)
                cx, cy = int((min_x + max_x) / 2), int((min_y + max_y) / 2)
                logger.info(f"WinRT OCR whole-word match for '{search_keyword}' at ({cx}, {cy})")
                return cx, cy

    allow_substring = (
        len(search_keyword) >= 5 and search_keyword.lower() not in _SHORT_EXACT_OCR_KEYWORDS
    )
    if not allow_substring:
        return None

    # 2. Controlled substring match for longer labels (>= 5 chars)
    for line in lines:
        line_low = (getattr(line, "text", "") or "").lower()
        if search_keyword in line_low:
            words = getattr(line, "words", []) or []
            matching_words = [
                w for w in words
                if w.text.lower() in search_keyword or search_keyword in w.text.lower()
            ]
            if matching_words:
                min_x = min(w.bounding_rect.x for w in matching_words)
                max_x = max(w.bounding_rect.x + w.bounding_rect.width for w in matching_words)
                min_y = min(w.bounding_rect.y for w in matching_words)
                max_y = max(w.bounding_rect.y + w.bounding_rect.height for w in matching_words)
                cx, cy = int((min_x + max_x) / 2), int((min_y + max_y) / 2)
                logger.info(f"WinRT OCR located '{search_keyword}' at ({cx}, {cy})")
                return cx, cy

    # 3. Multi-word token match (skip short reserved words)
    tokens = [t for t in search_keyword.split() if len(t) >= 3 and t not in _SHORT_EXACT_OCR_KEYWORDS]
    if tokens:
        for line in lines:
            line_low = (getattr(line, "text", "") or "").lower()
            if any(re.search(rf"(?<!\w){re.escape(t)}(?!\w)", line_low) for t in tokens):
                words = getattr(line, "words", []) or []
                matched = [w for w in words if any(t == w.text.lower() for t in tokens)]
                if matched:
                    cx = int(sum(w.bounding_rect.x + w.bounding_rect.width / 2 for w in matched) / len(matched))
                    cy = int(sum(w.bounding_rect.y + w.bounding_rect.height / 2 for w in matched) / len(matched))
                    logger.info(f"WinRT OCR token match for '{search_keyword}' at ({cx}, {cy})")
                    return cx, cy

    return None


async def _ocr_locate_text(target_text: str) -> Optional[Tuple[int, int]]:
    """Uses Windows WinRT OCR engine on high-res screen capture to locate text coordinates (cx, cy)."""
    search_keyword = _clean_target_text(target_text)
    if not search_keyword:
        return None

    try:
        import winsdk.windows.media.ocr as ocr
        import winsdk.windows.graphics.imaging as imaging
        import winsdk.windows.storage.streams as streams

        # 1. Reliable capture using isolated desktop attachment pool
        img = capture_desktop_image()
        if not img:
            return None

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

        hit = _match_ocr_lines(ocr_result.lines, search_keyword)
        if hit:
            return hit

    except Exception as e:
        logger.warning(f"WinRT OCR execution failed: {e}")

    return None


@registry.register(name="interact_screen", schema_cls=VisionInteractSchema)
async def handle_vision_interact(params: VisionInteractSchema) -> str:
    """Executes visual computer-use desktop interaction."""
    action = params.action
    target_desc = (params.target_description or "").strip()
    text_to_type = params.text_to_type
    scroll_dir = params.scroll_direction or "down"
    coords = params.coords
    keys = params.keys

    # 1. Screen State Inspection
    if action == "inspect":
        logger.info("Inspecting active desktop screen state...")
        summary = await inspect_desktop_state()
        return summary

    # 2. System Hotkey Combination (e.g. Ctrl+S, Alt+Tab, Win+D, Ctrl+W)
    elif action == "hotkey":
        if not keys:
            return "No key combination specified to press, sir."
        clean_keys = [k.lower().strip() for k in keys]
        logger.info(f"Executing system hotkey: {' + '.join(clean_keys)}")
        from jarvis.bridge.win_sidecar import sidecar
        if not (sidecar.is_alive() and sidecar.send_hotkey(clean_keys)):
            pyautogui.hotkey(*clean_keys)
        return f"Pressed system hotkey {' + '.join(clean_keys).upper()}, sir."

    # 3. Single Key Press (e.g. Enter, Escape, Tab, Backspace, F5)
    elif action == "key":
        key_name = keys[0].lower().strip() if keys else "enter"
        logger.info(f"Executing single key press: {key_name}")
        from jarvis.bridge.win_sidecar import sidecar
        if not (sidecar.is_alive() and sidecar.send_hotkey([key_name])):
            pyautogui.press(key_name)
        return f"Pressed key {key_name.upper()}, sir."

    # 4. Explicit Coordinate Click
    elif action == "click_coords":
        if not coords or len(coords) < 2:
            return "Please provide [x, y] coordinates to click, sir."
        cx, cy = int(coords[0]), int(coords[1])
        from jarvis.bridge.win_sidecar import sidecar
        if not (sidecar.is_alive() and sidecar.click(cx, cy)):
            pyautogui.moveTo(cx, cy, duration=0.2)
            pyautogui.click(cx, cy)
        return f"Clicked at coordinates ({cx}, {cy}), sir."

    # 5. Drag and Drop (from [x1, y1] to [x2, y2])
    elif action == "drag":
        if not coords or len(coords) < 4:
            return "Please provide [x1, y1, x2, y2] coordinates to execute drag, sir."
        x1, y1, x2, y2 = int(coords[0]), int(coords[1]), int(coords[2]), int(coords[3])
        logger.info(f"Executing drag from ({x1}, {y1}) to ({x2}, {y2})")
        from jarvis.bridge.win_sidecar import sidecar
        if not (sidecar.is_alive() and sidecar.drag(x1, y1, x2, y2)):
            pyautogui.moveTo(x1, y1, duration=0.2)
            pyautogui.dragTo(x2, y2, duration=0.5, button="left")
        return f"Dragged from ({x1}, {y1}) to ({x2}, {y2}), sir."

    # 6. Click by Target Name (Semantic Icon Handlers -> Anchor -> C# UIA -> WinRT OCR)
    elif action in ["click", "double_click", "right_click"]:
        td_low = target_desc.lower().strip()

        # 6a. Semantic icon targets (never let OCR match 'play' to 'Playlists')
        if (
            re.search(r"\b(?:green\s+)?play(?:\s+button|\s+icon)?\b", td_low)
            or any(k in td_low for k in ["nút play", "nút phát"])
        ) and "playlist" not in td_low:
            from jarvis.tools.media_tool import play_current_spotify_page
            return await play_current_spotify_page()

        if re.search(r"\b(?:go\s+back|back\s+button|previous\s+page|go\s+to\s+previous|prev\s+page|back\s+page)\b", td_low) or any(
            k in td_low for k in ["quay lại", "trang trước", "lùi trang"]
        ):
            from jarvis.tools.media_tool import navigate_app_history
            app_hint = "spotify" if "spotify" in td_low else ""
            return navigate_app_history(direction="back", app_hint=app_hint)

        if re.search(r"\b(?:go\s+forward|forward\s+button|next\s+page|forward\s+page)\b", td_low) or any(
            k in td_low for k in ["trang sau", "tiến trang"]
        ):
            from jarvis.tools.media_tool import navigate_app_history
            app_hint = "spotify" if "spotify" in td_low else ""
            return navigate_app_history(direction="forward", app_hint=app_hint)

        # A. Check heuristic UI anchor (Close, Minimize, Maximize, Address Bar, Center)
        found_coords = detect_common_ui_anchor(target_desc)

        # C. Try native C# Windows UI Automation tree lookup
        from jarvis.bridge.win_sidecar import sidecar
        if not found_coords and sidecar.is_alive():
            uia_hit = sidecar.find_ui_element(_clean_target_text(target_desc))
            if uia_hit:
                found_coords = (int(uia_hit["x"]), int(uia_hit["y"]))
                logger.info(f"🎯 C# UIA located '{target_desc}' -> '{uia_hit.get('name')}' at {found_coords}")

        # D. Perform WinRT OCR lookup fallback
        if not found_coords:
            found_coords = await _ocr_locate_text(target_desc)

        if not found_coords:
            return f"Unable to locate '{target_desc}' on screen, sir."

        cx, cy = found_coords
        clicks = 2 if action == "double_click" else 1
        btn = "right" if action == "right_click" else "left"
        if not (sidecar.is_alive() and sidecar.click(cx, cy, button=btn, clicks=clicks)):
            pyautogui.moveTo(cx, cy, duration=0.2)
            if action == "click":
                pyautogui.click(cx, cy)
            elif action == "double_click":
                pyautogui.doubleClick(cx, cy)
            elif action == "right_click":
                pyautogui.rightClick(cx, cy)

        verb = {"click": "Clicked", "double_click": "Double-clicked", "right_click": "Right-clicked"}[action]
        return f"{verb} on '{target_desc}' at ({cx}, {cy}), sir."

    # 7. Type Text
    elif action == "type":
        if not text_to_type:
            return "No text provided to inject, sir."
        from jarvis.bridge.win_sidecar import sidecar
        if target_desc and target_desc.lower() not in ["current", "active", "focus", "here"]:
            uia_hit = sidecar.find_ui_element(_clean_target_text(target_desc)) if sidecar.is_alive() else None
            found_coords = detect_common_ui_anchor(target_desc) or ((int(uia_hit["x"]), int(uia_hit["y"])) if uia_hit else None) or (await _ocr_locate_text(target_desc))
            if found_coords:
                if not (sidecar.is_alive() and sidecar.click(found_coords[0], found_coords[1])):
                    pyautogui.click(found_coords[0], found_coords[1])
                time.sleep(0.2)

        if not (sidecar.is_alive() and sidecar.type_text(text_to_type)):
            pyperclip.copy(text_to_type)
            time.sleep(0.05)
            pyautogui.hotkey("ctrl", "v")
        return "Injected text into the active field, sir."

    # 8. Mouse Wheel Scroll
    elif action == "scroll":
        amount = -500 if scroll_dir == "down" else 500
        from jarvis.bridge.win_sidecar import sidecar
        if not (sidecar.is_alive() and sidecar.scroll(amount)):
            pyautogui.scroll(amount)
        return f"Scrolled the view {scroll_dir}, sir."

    else:
        return f"Screen interaction action '{action}' is unrecognized, sir."
