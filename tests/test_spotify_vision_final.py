import sys, os
sys.path.insert(0, os.path.abspath("."))
import asyncio
from jarvis.core.kernel import _translate_vietnamese_if_needed
from jarvis.tools.media_tool import get_spotify_library_items
from jarvis.tools.screen_inspector import inspect_desktop_state

async def test_spotify_vision_final():
    print("=== Testing Spotify Vision & Translation Logic ===")
    
    # 1. Test Vietnamese inquiry translation
    q1 = "có nhìn thấy các playlist trên danh sách thư viện của tôi ko"
    t1 = _translate_vietnamese_if_needed(q1)
    print(f"1. Inquiry: '{q1}' -> '{t1}'")
    assert "Spotify library" in t1 or "Inspect" in t1, f"Failed inquiry translation: {t1}"

    # 2. Test Play Any Playlist translation
    q2 = "chơi bất kì cái playlist đang có trên màn hình thư viện spotify của tôi"
    t2 = _translate_vietnamese_if_needed(q2)
    print(f"2. Play Any: '{q2}' -> '{t2}'")
    assert "Play any playlist" in t2, f"Failed play any translation: {t2}"

    # 3. Test Vietnamese artist name preservation
    q3 = "bật nhạc Sơn Tùng M-TP"
    t3 = _translate_vietnamese_if_needed(q3)
    print(f"3. Artist: '{q3}' -> '{t3}'")
    assert "Sơn Tùng M-TP" in t3, f"Failed artist name: {t3}"

    q4 = "chơi bài của HIEUTHUHAI"
    t4 = _translate_vietnamese_if_needed(q4)
    print(f"4. Artist 2: '{q4}' -> '{t4}'")
    assert "HIEUTHUHAI" in t4, f"Failed artist name: {t4}"

    # 5. Test English inquiry fast-path
    q5 = "in my library there's a playlist"
    t5 = _translate_vietnamese_if_needed(q5)
    print(f"5. English input: '{q5}' -> '{t5}'")
    assert "Spotify library" in t5, f"Failed English fast-path: {t5}"

    # 6. Test Spotify Library perception
    print("\n=== Testing Spotify Library OCR Perception ===")
    items = await get_spotify_library_items()
    print(f"Discovered {len(items)} items in library sidebar:")
    for it in items[:6]:
        print(f"  • {it['title']} at (x={it['x']}, y={it['y']})")
    assert len(items) > 0, "No library items discovered!"

    # 7. Test desktop state inspection for Spotify
    print("\n=== Testing Desktop State Inspection ===")
    summary = await inspect_desktop_state()
    print("Inspector summary:", summary)
    assert "Spotify" in summary or "sir" in summary.lower(), "Inspector summary missing context!"

    print("\n ALL VERIFICATION CHECKS PASSED PERFECTLY!")

if __name__ == "__main__":
    asyncio.run(test_spotify_vision_final())
