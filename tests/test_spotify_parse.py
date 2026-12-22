import sys
import os
sys.path.insert(0, os.path.abspath("."))
import asyncio
import io
import re
import time
from jarvis.tools.window_tool import _find_window_by_name, _focus_hwnd
from jarvis.tools.screen_util import capture_desktop_image
import winsdk.windows.media.ocr as ocr
import winsdk.windows.graphics.imaging as imaging
import winsdk.windows.storage.streams as streams

async def parse_spotify_library():
    hwnd = _find_window_by_name("spotify")
    if not hwnd:
        print("Spotify window not found")
        return []
    
    _focus_hwnd(hwnd)
    time.sleep(0.4)
    img = capture_desktop_image()
    if not img:
        print("Failed to capture screen")
        return []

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

    # Collect items in left sidebar (x < 380, 200 <= y <= 950)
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
                "bh": bh,
            })

    raw_lines.sort(key=lambda item: item["by"])

    # Group into primary playlist titles and subtext (e.g. "Playlist • Lducanh", "Artist")
    items = []
    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]
        txt = line["text"]
        # Skip pure subtext lines if they start with Playlist / Artist / Album
        if txt.startswith("Playlist •") or txt.startswith("O Playlist") or txt.startswith("Artist"):
            i += 1
            continue

        item_type = "playlist"
        # Check next line for metadata
        if i + 1 < len(raw_lines):
            next_txt = raw_lines[i + 1]["text"]
            if abs(raw_lines[i + 1]["by"] - line["by"]) < 35:
                if "artist" in next_txt.lower():
                    item_type = "artist"
                elif "playlist" in next_txt.lower():
                    item_type = "playlist"
                elif "album" in next_txt.lower():
                    item_type = "album"

        items.append({
            "title": txt,
            "type": item_type,
            "x": line["x"],
            "y": line["y"],
        })
        i += 1

    print(f"Discovered {len(items)} library items:")
    for it in items:
        print(f"  [{it['type'].upper()}] '{it['title']}' at ({it['x']}, {it['y']})")
    return items

if __name__ == "__main__":
    asyncio.run(parse_spotify_library())
