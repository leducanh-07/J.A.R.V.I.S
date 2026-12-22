"""
Verification tests for Browser Search Fast-Path, Parallel Non-Blocking Execution,
Self-Healing Tool Validation, Clean Reply/TTS Sanitization, and Screen Receipt Filtering.
"""
import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.core import kernel as kernel_mod
from jarvis.core.kernel import (
    AgentKernel,
    _translate_vietnamese_if_needed,
    _try_fast_path_dispatch,
)
from jarvis.gateways.tts import clean_text_for_speech, sanitize_user_reply
from jarvis.tools import search_tool
from jarvis.tools.screen_util import capture_desktop_jpeg_if_valid


def test_browser_fast_path_and_vi_translation():
    print("\n=== TEST 1: Browser Search & Search-Bar Fast-Path ===")
    assert _try_fast_path_dispatch("Search hdtoday on chrome") == (
        "browser_search",
        {"query": "hdtoday", "browser": "chrome", "submit": True},
    )
    assert _try_fast_path_dispatch("Type hdtoday on chrome search bar") == (
        "browser_search",
        {"query": "hdtoday", "browser": "chrome", "submit": False},
    )
    assert _try_fast_path_dispatch("open youtube.com on chrome") == (
        "browser_search",
        {"query": "youtube.com", "browser": "chrome", "submit": True},
    )

    vi_search = _translate_vietnamese_if_needed("Tìm hdtoday trên chrome")
    assert _try_fast_path_dispatch(vi_search) == (
        "browser_search",
        {"query": "hdtoday", "browser": "chrome", "submit": True},
    )

    vi_type = _translate_vietnamese_if_needed("Gõ hdtoday lên thanh tìm kiếm chrome")
    assert _try_fast_path_dispatch(vi_type) == (
        "browser_search",
        {"query": "hdtoday", "browser": "chrome", "submit": False},
    )
    print("[PASS] Browser EN/VI Fast-Path routing verified.")


def test_search_topic_anaphora_resolution():
    print("\n=== TEST 2: Search Topic Anaphora ('Search hdtoday' -> 'Search that on chrome') ===")
    k = AgentKernel(load_history=False)
    _ = k._resolve_context_references("Search hdtoday")
    resolved = k._resolve_context_references("Search that on chrome")
    assert resolved.lower() == "search hdtoday on chrome", f"Unexpected resolution: {resolved}"
    assert _try_fast_path_dispatch(resolved) == (
        "browser_search",
        {"query": "hdtoday", "browser": "chrome", "submit": True},
    )
    print("[PASS] Search topic anaphora resolved deterministically.")


async def test_parallel_non_blocking_execution():
    print("\n=== TEST 3: Non-Blocking Parallel Fast-Path Alongside Slow LLM Task ===")
    k = AgentKernel(load_history=False)

    async def slow_step(*args, **kwargs):
        await asyncio.sleep(0.45)
        return "Completed background research, sir.", []

    async def fake_dispatch(t_name, t_args):
        return f"Executed {t_name}({t_args}), sir."

    with patch.object(kernel_mod, "_is_gpu_saturated_by_other_app", return_value=False), \
         patch.object(k, "_build_runtime_system_context", return_value="You are JARVIS."), \
         patch.object(k, "_stream_ollama_step", side_effect=slow_step), \
         patch.object(kernel_mod.registry, "dispatch", side_effect=fake_dispatch), \
         patch.object(k, "_persist_turn_async"):

        slow_task = asyncio.create_task(k.execute("Explain quantum computing briefly", channel="telegram"))
        await asyncio.sleep(0.05)

        t0 = time.perf_counter()
        fast_res = await k.execute("Type hdtoday on chrome search bar", channel="telegram")
        fast_ms = (time.perf_counter() - t0) * 1000.0
        print(f"Concurrent Fast-Path elapsed while slow LLM ran: {fast_ms:.2f} ms")
        assert fast_res.status == "success"
        assert fast_res.tool_executed == "browser_search"
        assert fast_ms < 150.0, f"Fast-Path blocked on slow LLM task ({fast_ms:.2f} ms)"

        slow_res = await slow_task
        assert slow_res.status == "success"
    print("[PASS] Concurrent Fast-Path bypassed slow background LLM cleanly.")


async def test_validation_error_self_healing_and_no_leak():
    print("\n=== TEST 4: Self-Healing ValidationError & Clean Apology Guard ===")
    k = AgentKernel(load_history=False)

    bad_tc = SimpleNamespace(
        function=SimpleNamespace(
            name="recall_memory",
            arguments={"category": "coding", "content": "wrong schema", "key": "bad"},
        )
    )
    calls = 0

    async def scripted_llm(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return "", [bad_tc]
        return "I checked our records and resolved the query cleanly, sir.", []

    with patch.object(kernel_mod, "_is_gpu_saturated_by_other_app", return_value=False), \
         patch.object(k, "_build_runtime_system_context", return_value="You are JARVIS."), \
         patch.object(k, "_stream_ollama_step", side_effect=scripted_llm), \
         patch.object(k, "_persist_turn_async"):
        res = await k.execute("Remember this AI article", channel="telegram")
        assert "errors.pydantic.dev" not in res.text_response
        assert "MemoryRecallSchema" not in res.text_response
        assert res.status == "success"
        assert calls == 2

    # Unhandled outer exception must also never leak raw trace/URLs
    with patch.object(kernel_mod, "_is_gpu_saturated_by_other_app", side_effect=RuntimeError("https://errors.pydantic.dev/2.14/v/missing")), \
         patch.object(k, "_persist_turn_async"):
        res_err = await k.execute("Explain something complex", channel="telegram")
        assert "errors.pydantic.dev" not in res_err.text_response
        assert "RuntimeError" not in res_err.text_response
    print("[PASS] ValidationError recovered cleanly inside ReAct loop with zero link/trace leak.")


def test_reply_sanitization_and_black_screenshot_guard():
    print("\n=== TEST 5: Sanitization (Markdown/URL/TTS) & Black Screenshot Guard ===")
    raw_msg = (
        "1. **Tech stocks rise** - Check [Reuters](https://news.google.com/rss/articles/CBMi12345) "
        "| URL: https://errors.pydantic.dev/2.14/v/missing"
    )
    clean_chat = sanitize_user_reply(raw_msg, allow_links=False)
    assert "**" not in clean_chat
    assert "https://" not in clean_chat
    assert "Tech stocks rise" in clean_chat

    clean_tts = clean_text_for_speech("See errors.pydantic.dev/2.14/v/missing and {'bad': 'payload_dump_here'} **Sir**!")
    assert "pydantic" not in clean_tts.lower()
    assert "{" not in clean_tts and "**" not in clean_tts

    with patch("jarvis.tools.screen_util.capture_desktop_image", return_value=Image.new("RGB", (64, 36), "black")):
        assert capture_desktop_jpeg_if_valid() is None

    with patch("jarvis.tools.screen_util.capture_desktop_image", return_value=Image.new("RGB", (64, 36), (120, 140, 160))):
        assert capture_desktop_jpeg_if_valid() is not None
    print("[PASS] Clean chat/TTS sanitization & black frame suppression verified.")


async def test_non_news_search_skips_google_news_rss():
    print("\n=== TEST 6: Non-News Web Search Does Not Pollute With Unrelated Google News RSS ===")
    rss_mock = AsyncMock(return_value=[{"title": "Trump News", "snippet": "Unrelated", "url": "https://news.google.com/1", "source": "News"}])
    with patch.object(search_tool, "_search_duckduckgo_html", AsyncMock(return_value=[])), \
         patch.object(search_tool, "_search_duckduckgo_lite", AsyncMock(return_value=[])), \
         patch.object(search_tool, "_search_wikipedia_and_ddg", AsyncMock(return_value=[])), \
         patch.object(search_tool, "_search_google_news_rss", rss_mock):
        res = await search_tool.search_online_knowledge("hdtoday", max_results=4)
        assert res == []
        rss_mock.assert_not_awaited()
    print("[PASS] Non-news queries never fall back into unrelated Google News RSS headlines.")


if __name__ == "__main__":
    test_browser_fast_path_and_vi_translation()
    test_search_topic_anaphora_resolution()
    asyncio.run(test_parallel_non_blocking_execution())
    asyncio.run(test_validation_error_self_healing_and_no_leak())
    test_reply_sanitization_and_black_screenshot_guard()
    asyncio.run(test_non_news_search_skips_google_news_rss())
    print("\nALL PARALLEL, BROWSER FAST-PATH & HYGIENE TESTS PASSED!")
