"""
Verification Suite for J.A.R.V.I.S. Cycle 4 — Hybrid ModelRouter Tier-2 (Opt-In Cloud Escalation):
1. Default 'local' protection, sensitive-prompt privacy block, and 'hybrid' escalation logic
2. Tier-2 Cloud Planner HTTP adapter (Gemini REST & OpenAI-compatible mocked httpx)
3. TaskPlanGate Tier-2 escalation when GPU is saturated under hybrid mode
4. /router [local|hybrid|status] controls on Telegram and PC CLI
"""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.core.model_router import ModelRouter, ModelTier, model_router  # noqa: E402
from jarvis.core.plan_gate import TaskPlanGate  # noqa: E402
from jarvis.gateways.cli_gw import handle_cli_command  # noqa: E402
from jarvis.gateways.telegram_gw import TelegramGateway  # noqa: E402


def test_1_routing_and_privacy_guard():
    print("\n=== TEST 1: Default Local Protection, Hybrid Escalation & Privacy Guard ===")
    r = ModelRouter()
    r.set_mode("local")
    with patch("jarvis.core.model_router._read_router_env", return_value={"GEMINI_API_KEY": "fake-key"}):
        # Local mode never escalates
        assert r.should_escalate_to_cloud("analyze huge file", gpu_saturated=True, has_large_doc=True) is False
        assert r.select_tier(gpu_saturated=True, prompt="analyze huge file").tier == ModelTier.LOCAL_LLM

        # Hybrid mode escalates when GPU busy or large doc, EXCEPT sensitive prompts
        r.set_mode("hybrid")
        assert r.should_escalate_to_cloud("summarize chapter 1 pdf", gpu_saturated=True) is True
        assert r.should_escalate_to_cloud("summarize chapter 1 pdf", has_large_doc=True) is True
        assert r.select_tier(gpu_saturated=True, prompt="summarize chapter 1 pdf").tier == ModelTier.CLOUD_PLANNER

        # Privacy guard blocks Registry/secret/password/token prompts from ever going to cloud
        assert r.should_escalate_to_cloud("edit HKCU registry key and read .env token", gpu_saturated=True) is False
        assert r.should_escalate_to_cloud("my password is secret", has_large_doc=True) is False

    # No API key -> safely stays local even in hybrid mode
    with patch("jarvis.core.model_router._read_router_env", return_value={}):
        assert r.should_escalate_to_cloud("summarize chapter 1", gpu_saturated=True) is False
    print("[PASS] Local default, hybrid escalation triggers, and sensitive-data privacy block verified.")


async def test_2_cloud_planner_and_plan_gate_integration():
    print("\n=== TEST 2: Cloud Planner Adapter & PlanGate GPU-Busy Escalation ===")
    orig_mode = model_router.get_mode()
    try:
        model_router.set_mode("hybrid")
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "Goal: Summarize PDF\n1) Parse document\n2) Synthesize key points\nTools: parse_file"}
                        ]
                    }
                }
            ]
        }
        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=None)
        fake_client.post = AsyncMock(return_value=fake_resp)

        gate = TaskPlanGate()
        with patch("jarvis.core.model_router._read_router_env", return_value={"GEMINI_API_KEY": "fake-key"}), \
             patch("jarvis.core.model_router.httpx.AsyncClient", return_value=fake_client), \
             patch("jarvis.core.kernel._is_gpu_saturated_by_other_app", return_value=True):
            summary, _tools = await gate.build_preview_plan("summarize slides.pdf then draw mindmap", has_file=True)
            assert "Summarize PDF" in summary and "Parse document" in summary
            fake_client.post.assert_awaited_once()
    finally:
        model_router.set_mode(orig_mode)
    print("[PASS] Tier-2 Cloud Planner escalated cleanly while GPU was saturated.")


async def test_3_router_commands_telegram_and_cli():
    print("\n=== TEST 3: /router [local|hybrid|status] Across Telegram & PC CLI ===")
    orig_mode = model_router.get_mode()
    mock_kernel = MagicMock()
    gw = TelegramGateway(mock_kernel)
    gw.token = "TEST"
    gw.api_url = "https://api.telegram.org/botTEST"
    gw.authorized_chat_id = "123"
    gw.send_message = AsyncMock(return_value=True)
    mock_http = MagicMock()

    try:
        await gw._handle_message(mock_http, {"chat": {"id": "123"}, "text": "/router hybrid"})
        assert model_router.get_mode() == "hybrid"

        cli_st = await handle_cli_command(mock_kernel, "/router status")
        assert cli_st["action"] == "router" and cli_st["mode"] == "hybrid"

        cli_loc = await handle_cli_command(mock_kernel, "/router local")
        assert cli_loc["mode"] == "local" and model_router.get_mode() == "local"
    finally:
        model_router.set_mode(orig_mode)
    print("[PASS] /router commands synchronized cleanly across Telegram and PC CLI.")


if __name__ == "__main__":
    test_1_routing_and_privacy_guard()
    asyncio.run(test_2_cloud_planner_and_plan_gate_integration())
    asyncio.run(test_3_router_commands_telegram_and_cli())
    print("\nALL CYCLE 4 HYBRID MODEL ROUTER TESTS PASSED!")
