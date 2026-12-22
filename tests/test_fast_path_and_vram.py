"""
Verification tests for JARVIS 2.0 Fast-Path Dispatch, num_ctx 3072 VRAM fit,
GPU Contention Guard, and Ollama hard timeout protection.
"""
import asyncio
import json
import sys
import time
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.core import kernel as kernel_mod
from jarvis.core.kernel import (
    AgentKernel,
    _is_gpu_saturated_by_other_app,
    _translate_vietnamese_if_needed,
    _try_fast_path_dispatch,
)
from jarvis.core.memory import MemoryManager


def test_fast_path_routing_table():
    print("\n=== TEST 1: Fast-Path Deterministic Routing ===")
    assert _try_fast_path_dispatch("open Spotify") == ("open_app", {"app_name": "spotify"})
    assert _try_fast_path_dispatch("close Chrome") == ("control_window", {"app_name": "chrome", "action": "close"})
    assert _try_fast_path_dispatch("Pause music") == ("control_media", {"action": "pause"})
    assert _try_fast_path_dispatch("Set volume to 50%") == ("control_volume", {"action": "set", "level": 50})
    assert _try_fast_path_dispatch("you see the Spotify screen") == (
        "interact_screen",
        {"action": "inspect", "target_description": "spotify library"},
    )
    translated = _translate_vietnamese_if_needed("Chia đôi màn hình Chrome sang trái")
    snap_hit = _try_fast_path_dispatch(translated)
    assert snap_hit is not None and snap_hit[0] == "control_window", f"Unexpected snap hit: {translated} -> {snap_hit}"
    assert snap_hit[1].get("action") == "snap" and snap_hit[1].get("snap_position") == "left_half"

    # Analytical / open-ended queries MUST return None so LLM handles them
    assert _try_fast_path_dispatch("Check live workstation telemetry and summarize system performance") is None
    assert _try_fast_path_dispatch("Search online for latest RTX 5090 benchmarks") is None
    assert _try_fast_path_dispatch("Cho tôi biết lịch học AI") is None
    print("[PASS] Fast-Path matching & analytical exclusions verified.")


async def test_fast_path_latency_bypasses_llm():
    print("\n=== TEST 2: Fast-Path Latency & LLM/Embed Bypass ===")
    k = AgentKernel(load_history=False)

    async def fake_dispatch(tool_name, args):
        return f"Executed {tool_name}({args}), sir."

    with patch.object(kernel_mod.registry, "dispatch", side_effect=fake_dispatch), \
         patch.object(k, "_persist_turn_async"), \
         patch.object(k, "_ollama_client", side_effect=AssertionError("LLM must not be called on fast-path")), \
         patch.object(MemoryManager, "embed_text", side_effect=AssertionError("bge-m3 embed must not be called on fast-path")):
        t0 = time.perf_counter()
        res = await k.execute("open Spotify", channel="voice")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        print(f"Fast-Path latency: {elapsed_ms:.2f} ms | Response: {res.text_response}")
        assert res.status == "success"
        assert res.tool_executed == "open_app"
        assert res.tool_arguments == {"app_name": "spotify"}
        assert elapsed_ms < 200.0, f"Fast-Path too slow: {elapsed_ms:.2f} ms"
    print("[PASS] Fast-Path executed in <200ms with zero LLM or bge-m3 overhead.")


async def test_gpu_contention_guard_and_timeout():
    print("\n=== TEST 3: GPU Contention Guard & Hard Timeout Fallback ===")
    k = AgentKernel(load_history=False)

    # 3a. Saturated GPU + Ollama < 2500 MB VRAM -> instant polite guard
    mock_ps_resp = MagicMock()
    mock_ps_resp.json.return_value = {"models": [{"name": "jarvis:latest", "size_vram": 900 * 1024 * 1024}]}
    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.get.return_value = mock_ps_resp

    with patch("jarvis.core.kernel._get_gpu_vram_pressure", return_value=(5800, 6144, 96)), \
         patch("jarvis.core.kernel.httpx.Client", return_value=mock_http):
        assert _is_gpu_saturated_by_other_app() is True
        res = await k.execute("Explain why GPUs get saturated during gaming", channel="voice")
        print(f"GPU Guard response: {res.text_response}")
        assert "VRAM" in res.text_response or "saturated" in res.text_response.lower()

    # 3b. Hard timeout inside Ollama client returns clean message instead of hanging
    mock_client = MagicMock()
    mock_client.chat.side_effect = httpx.ReadTimeout("timed out")
    with patch("jarvis.core.kernel._is_gpu_saturated_by_other_app", return_value=False), \
         patch.object(k, "_build_runtime_system_context", return_value="You are JARVIS."), \
         patch.object(k, "_ollama_client", return_value=mock_client):
        res_to = await k.execute("Explain quantum tunneling concisely", channel="text")
        print(f"Timeout Guard response: {res_to.text_response}")
        assert "timed out" in res_to.text_response.lower()
    print("[PASS] GPU Contention Guard and hard timeout protection verified.")


def test_keep_alive_and_live_num_ctx():
    print("\n=== TEST 4: Embed keep_alive='15m' & Live jarvis:latest num_ctx == 3072 ===")
    mgr = MemoryManager()
    captured = {}

    def fake_embed(**kwargs):
        captured.update(kwargs)
        return {"embeddings": [[0.1] * 1024]}

    with patch("jarvis.core.memory.ollama.embed", side_effect=fake_embed):
        vec = mgr.embed_text("open Spotify")
        assert len(vec) == 1024
        assert captured.get("keep_alive") == "15m", f"Expected keep_alive='15m', got {captured}"

    ps = json.loads(urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=5).read())
    models = {m["name"]: m for m in ps.get("models", [])}
    if "jarvis:latest" not in models:
        import ollama
        ollama.Client(host="http://127.0.0.1:11434", timeout=30.0).chat(
            model="jarvis",
            messages=[{"role": "user", "content": "Say OK."}],
            options={"num_predict": 3},
        )
        ps = json.loads(urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=5).read())
        models = {m["name"]: m for m in ps.get("models", [])}
    assert "jarvis:latest" in models, f"jarvis:latest not loaded in /api/ps: {models}"
    ctx_len = models["jarvis:latest"].get("context_length")
    size_mb = models["jarvis:latest"].get("size", 0) // (1024 * 1024)
    vram_mb = models["jarvis:latest"].get("size_vram", 0) // (1024 * 1024)
    print(f"Live /api/ps jarvis:latest -> context_length={ctx_len}, size={size_mb} MB, size_vram={vram_mb} MB")
    assert ctx_len == 3072, f"Expected context_length 3072, got {ctx_len}"
    print("[PASS] keep_alive='15m' and live Modelfile context_length=3072 verified.")


if __name__ == "__main__":
    test_fast_path_routing_table()
    asyncio.run(test_fast_path_latency_bypasses_llm())
    asyncio.run(test_gpu_contention_guard_and_timeout())
    test_keep_alive_and_live_num_ctx()
    print("\nALL FAST-PATH & VRAM GUARD TESTS PASSED!")
