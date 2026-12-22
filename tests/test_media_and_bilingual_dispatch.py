"""
Regression Tests for Mixed EN/VI Media Dispatch & Spotify Song Search Isolation:
1. Natural EN/VI play phrases ('Play Tấm lòng cửu long đi', 'Search Tấm lòng Cửu Long and play it', 'Play')
2. Non-hijack guarantee: song playback invokes spotify:search:<song>, NEVER get_spotify_library_items()
3. Absence of tool-suppressing '[System note: ...]' on step == 0 for Vietnamese inputs
4. Live C# Sidecar ListSpotifyLibrary never returns generic container Group 'Main'
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.core.kernel import (  # noqa: E402
    AgentKernel,
    _translate_vietnamese_if_needed,
    _try_fast_path_dispatch,
)
from jarvis.schemas.media import MediaPlaySchema  # noqa: E402
from jarvis.tools.media_tool import (  # noqa: E402
    _find_spotify_green_play_button,
    handle_play_media,
)
from jarvis.tools.vision_tool import _match_ocr_lines  # noqa: E402


def test_1_bilingual_media_translation_and_fast_path():
    print("\n=== TEST 1: Mixed EN/VI Media Translation & Fast-Path ===")
    t1 = _translate_vietnamese_if_needed("Play Tấm lòng cửu long đi")
    assert t1 == "Play 'Tấm lòng cửu long' on spotify", f"Unexpected translation: {t1}"
    assert _try_fast_path_dispatch(t1) == ("play_media", {"query": "Tấm lòng cửu long", "platform": "spotify", "item_type": "song"})

    assert _try_fast_path_dispatch(_translate_vietnamese_if_needed("Play Tấm lòng cửu long")) == (
        "play_media",
        {"query": "Tấm lòng cửu long", "platform": "spotify", "item_type": "song"},
    )

    t2 = _translate_vietnamese_if_needed("Search Tấm lòng Cửu Long and play it")
    assert t2 == "Play 'Tấm lòng Cửu Long' on spotify", f"Search+play hijacked: {t2}"
    assert _try_fast_path_dispatch(t2) == ("play_media", {"query": "Tấm lòng Cửu Long", "platform": "spotify", "item_type": "song"})

    assert _try_fast_path_dispatch("Play ' Tấm lòng cửu long' on spotify") == (
        "play_media",
        {"query": "Tấm lòng cửu long", "platform": "spotify", "item_type": "song"},
    )
    assert _try_fast_path_dispatch("Play") == ("control_media", {"action": "resume"})
    assert _try_fast_path_dispatch("Play any playlist from my spotify library") == (
        "play_media",
        {"query": "library", "platform": "spotify", "item_type": "playlist"},
    )

    # New UI Play Button, Page Back, and Anaphoric/Profane Guards
    assert _try_fast_path_dispatch("Press play button") == (
        "interact_screen",
        {"action": "click", "target_description": "green play button"},
    )
    assert _try_fast_path_dispatch("Click green play button") == (
        "interact_screen",
        {"action": "click", "target_description": "green play button"},
    )
    assert _try_fast_path_dispatch("Play the fucking song") == (
        "interact_screen",
        {"action": "click", "target_description": "green play button"},
    )
    assert _try_fast_path_dispatch("Play the song") == (
        "interact_screen",
        {"action": "click", "target_description": "green play button"},
    )
    assert _try_fast_path_dispatch(_translate_vietnamese_if_needed("bấm nút play")) == (
        "interact_screen",
        {"action": "click", "target_description": "green play button"},
    )
    assert _try_fast_path_dispatch("Go to previous") == (
        "interact_screen",
        {"action": "click", "target_description": "previous page"},
    )
    assert _try_fast_path_dispatch(_translate_vietnamese_if_needed("quay lại trang trước trên spotify")) == (
        "interact_screen",
        {"action": "click", "target_description": "previous page on spotify"},
    )
    assert _try_fast_path_dispatch("previous song") == ("control_media", {"action": "previous"})
    print("[PASS] Mixed EN/VI music, play button, back page, and profane guards route accurately.")


async def test_2_song_playback_never_hijacks_library():
    print("\n=== TEST 2: Song Search Never Calls play_spotify_library_item ===")
    opened_urls = []
    with patch("jarvis.tools.media_tool.get_spotify_library_items", AsyncMock(return_value=[{"title": "Main", "x": 150, "y": 506}])) as lib_mock, \
         patch("jarvis.tools.media_tool._search_in_spotify_ui", AsyncMock(return_value=False)), \
         patch("jarvis.tools.media_tool.webbrowser.open", side_effect=lambda u: opened_urls.append(u)), \
         patch("jarvis.tools.media_tool._focus_and_maximize_spotify"), \
         patch("jarvis.tools.media_tool._hover_coords_absolute"), \
         patch("jarvis.tools.media_tool._get_spotify_window_title", return_value="Spotify Premium"), \
         patch("jarvis.tools.media_tool._is_spotify_audio_playing", return_value=False), \
         patch("jarvis.tools.media_tool._click_spotify_play_button", return_value=True), \
         patch("jarvis.tools.media_tool._verify_spotify_started", AsyncMock(return_value=(True, "Ricky Star - Tấm Lòng Cửu Long"))):
        out = await handle_play_media(MediaPlaySchema(query="Tấm lòng cửu long", platform="spotify", item_type="song"))
        lib_mock.assert_not_called()
        assert len(opened_urls) == 1 and opened_urls[0].startswith("spotify:search:")
        assert "Main" not in out and "Tấm Lòng Cửu Long" in out
    print("[PASS] Song playback goes directly to spotify:search and verifies real playback.")


async def test_3_no_system_note_suppression_on_step_zero():
    print("\n=== TEST 3: No Tool-Suppressing System Note Appended on step == 0 ===")
    kernel = AgentKernel(model_name="jarvis:latest", load_history=False)
    captured_messages = []

    async def fake_stream(msgs, tools=None, on_token=None, on_sentence=None):
        captured_messages.append(msgs)
        return "Done, sir.", []

    with patch.object(kernel, "_stream_ollama_step", side_effect=fake_stream), \
         patch("jarvis.core.kernel._is_gpu_saturated_by_other_app", return_value=False):
        await kernel.execute("tại sao hôm nay trôi qua nhanh quá vậy?", channel="system")
        assert len(captured_messages) == 1
        last_user = captured_messages[0][-1]["content"]
        assert "[System note:" not in last_user, f"Tool-suppressing system note leaked into user msg: {last_user}"
    print("[PASS] Vietnamese user messages keep tool-calling capability intact on step 0.")


def test_4_green_circular_play_button_clustering():
    print("\n=== TEST 4: Connected-Component Circular Play Button Rejects Distractions ===")
    canvas = np.zeros((1080, 1920, 3), dtype=np.uint8)
    spotify_green = np.array([29, 215, 96], dtype=np.uint8)

    # True 40x40 circular Play button at (1405, 148)
    yy, xx = np.ogrid[:1080, :1920]
    circle_mask = ((xx - 1405) ** 2 + (yy - 148) ** 2) <= (20 ** 2)
    canvas[circle_mask] = spotify_green

    # Fake right-panel green banner (outside content x > 1520 AND huge 160x160 box)
    canvas[150:310, 1600:1760] = spotify_green

    # Fake thin green underline/text inside content area
    canvas[495:503, 520:760] = spotify_green

    hit = _find_spotify_green_play_button(img=Image.fromarray(canvas))
    assert hit is not None, "Expected green play button hit"
    assert abs(hit[0] - 1405) <= 2 and abs(hit[1] - 148) <= 2, f"Wrong cluster centroid: {hit}"
    print(f"[PASS] Green cluster detector locked accurately onto ({hit[0]}, {hit[1]}).")


def test_5_ocr_whole_word_prevents_playlists_false_hit():
    print("\n=== TEST 5: Whole-Word OCR Prevents 'play' Matching 'Playlists' ===")
    def fake_line(text, x, y, w=80, h=20):
        word = SimpleNamespace(text=text, bounding_rect=SimpleNamespace(x=x, y=y, width=w, height=h))
        return SimpleNamespace(text=text, words=[word])

    lines_only_playlists = [fake_line("Playlists", 565, 316)]
    assert _match_ocr_lines(lines_only_playlists, "play") is None, "'play' must NEVER match 'Playlists'"

    lines_with_exact = [fake_line("Playlists", 565, 316), fake_line("Play", 710, 316)]
    assert _match_ocr_lines(lines_with_exact, "play") == (750, 326)
    print("[PASS] Whole-word OCR ignores 'Playlists' and matches standalone 'Play'.")


if __name__ == "__main__":
    test_1_bilingual_media_translation_and_fast_path()
    asyncio.run(test_2_song_playback_never_hijacks_library())
    asyncio.run(test_3_no_system_note_suppression_on_step_zero())
    test_4_green_circular_play_button_clustering()
    test_5_ocr_whole_word_prevents_playlists_false_hit()
    print("\nALL MEDIA & BILINGUAL DISPATCH REGRESSION TESTS PASSED!")
