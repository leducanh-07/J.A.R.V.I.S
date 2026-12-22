"""
Verification Suite: Live Web Search + Fetcher, Detailed Telemetry, Multi-Step ReAct,
Real-Time Token/Sentence Streaming, and Evidence-Backed Replies.
"""
import sys
import asyncio
import logging
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from jarvis.core.kernel import AgentKernel, _extract_complete_sentences
from jarvis.core.tool_registry import registry
import jarvis.tools

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


async def run_tests():
    print("=================================================================")
    print("J.A.R.V.I.S. 2.0 - REAL-TIME COMMUNICATION & STREAMING VERIFICATION")
    print("=================================================================")

    # 1. Sentence splitter safety with decimals & abbreviations
    sents, rem = _extract_complete_sentences("GPU is at 85.4°C on C: drive. J.A.R.V.I.S. found 8.29 GB free. Please check ")
    assert len(sents) == 2, f"Expected 2 sentences without splitting decimals, got: {sents}"
    assert "85.4°C" in sents[0] and "8.29 GB" in sents[1]
    assert rem == "Please check "
    print("[PASS] Sentence splitter preserves decimals and J.A.R.V.I.S. acronym.")

    # 2. Expanded workstation telemetry (GPU temp, watts, disks, top RAM)
    tel = await registry.dispatch("system_control", {"action": "telemetry"})
    print(f"[PASS] Detailed telemetry:\n{tel}\n")
    assert "°C" in tel and "Disk space" in tel and "Top RAM processes" in tel
    assert "RTX 3050" in tel and " 0.0°C" not in tel, f"GPU telemetry unexpectedly zeroed: {tel}"

    # 3. Live Web Search + Webpage Fetch
    search_res = await registry.dispatch("web_search", {"query": "Python 3.13 release date", "max_results": 3})
    print(f"[PASS] Live Web Search:\n{search_res[:350]}...\n")
    assert "Live web search results" in search_res and ("http://" in search_res or "https://" in search_res)

    fetch_res = await registry.dispatch("fetch_webpage", {"url": "https://www.python.org/", "max_chars": 1200})
    print(f"[PASS] Webpage Fetcher:\n{fetch_res[:250]}...\n")
    assert "Extracted content" in fetch_res and "Python" in fetch_res

    # 4. Streaming tokens + sentences + status callback + concrete numbers synthesis via Kernel
    kernel = AgentKernel(model_name="jarvis:latest", load_history=False)
    tokens = []
    sentences = []
    statuses = []

    res = await kernel.execute(
        "Check live workstation telemetry and summarize the exact GPU temperature, VRAM usage, and C drive free space.",
        channel="cli",
        on_token=lambda t: tokens.append(t),
        on_sentence=lambda s: sentences.append(s),
        on_status=lambda st: statuses.append(st),
    )
    print(f"[PASS] Streaming stats -> tokens={len(tokens)}, sentences={len(sentences)}, statuses={statuses}")
    print(f"[PASS] Synthesized Telemetry Reply:\n{res.text_response}\n")
    assert res.status == "success"
    assert res.tool_executed == "system_control"
    assert len(tokens) > 0 and len(sentences) > 0 and len(statuses) > 0
    assert "gb" in res.text_response.lower() or "mb" in res.text_response.lower()

    print("ALL REAL-TIME COMMUNICATION & GROUNDING TESTS PASSED!")


if __name__ == "__main__":
    asyncio.run(run_tests())
