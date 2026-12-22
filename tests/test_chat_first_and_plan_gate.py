"""
Verification Suite for J.A.R.V.I.S. Cycle 1 — Chat-First, Voice Read-Back & Plan-Before-Execute:
1. Complexity Classifier (Fast-Path, Simple Direct, Multi-Step Plan, Voice Read-Back)
2. Kernel Plan-Before-Execute Gate (Approve, Revise, Zero Pre-Execution)
3. Voice Read-Back Gate -> Telegram Inline Button Push + Voice Confirm/Cancel
4. Telegram Gateway Plan Callbacks (plan_approve, plan_edit, plan_cancel) & /voice on|off
5. PC CLI Chat-First Gateway Commands (y, /edit, n, /voice, /rollback, /sovereign)
6. num_ctx = 3072 ToolRegistry Budget & Non-Interference on channel='system'
"""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.core.kernel import AgentKernel, AgentResult  # noqa: E402
from jarvis.core.plan_gate import (  # noqa: E402
    COMPLEXITY_DIRECT,
    COMPLEXITY_FAST_PATH,
    COMPLEXITY_PLAN,
    COMPLEXITY_VOICE_CONFIRM,
    classify_input_complexity,
    plan_gate,
)
from jarvis.core.tool_registry import registry  # noqa: E402
from jarvis.gateways.cli_gw import handle_cli_command  # noqa: E402
from jarvis.gateways.telegram_gw import TelegramGateway  # noqa: E402
from jarvis.gateways.voice_gw import (  # noqa: E402
    is_voice_enabled,
    process_voice_utterance,
    set_voice_enabled,
)


def _clear_plans():
    plan_gate._pending.clear()


def test_1_complexity_classifier():
    print("\n=== TEST 1: Complexity Classifier (Fast-Path / Simple / Complex / Voice) ===")
    assert classify_input_complexity("flush dns", channel="telegram") == COMPLEXITY_FAST_PATH
    assert classify_input_complexity("set discord volume to 25%", channel="voice") == COMPLEXITY_FAST_PATH
    assert classify_input_complexity("Check live workstation telemetry and summarize VRAM usage.", channel="telegram") == COMPLEXITY_DIRECT
    assert classify_input_complexity("Cho tôi biết lại lịch học AI ở trường?", channel="telegram") == COMPLEXITY_DIRECT
    assert classify_input_complexity("kiểm tra dung lượng cache ổ C rồi kiểm tra port 8080", channel="cli") == COMPLEXITY_PLAN
    assert classify_input_complexity("draw the mindmap from file [source_file: map.xmind]", channel="telegram", has_file=True) == COMPLEXITY_PLAN
    assert classify_input_complexity("open chrome and search for my assignment deadlines on the portal please", channel="voice") == COMPLEXITY_VOICE_CONFIRM
    assert classify_input_complexity("delete temporary cache files", channel="voice") == COMPLEXITY_VOICE_CONFIRM
    print("[PASS] Complexity classification routes Fast-Path/Simple immediately and gates Complex/Voice.")


async def test_2_kernel_plan_approve_and_revise():
    print("\n=== TEST 2: Kernel Plan-Before-Execute & Revise Lifecycle ===")
    _clear_plans()
    kernel = AgentKernel(model_name="jarvis:latest", load_history=False)

    with patch("jarvis.core.plan_gate.TaskPlanGate.build_preview_plan", AsyncMock(return_value=("Goal: Check C caches then port 8080\nSteps:\n1) Scan bloat\n2) Inspect port 8080\nTools: storage_and_registry, network_diagnose_and_fix", ["storage_and_registry", "network_diagnose_and_fix"]))):
        res = await kernel.execute("scan cache bloat then check port 8080", channel="telegram")
        assert res.status == "awaiting_plan_approval"
        assert res.tool_executed is None, "Must NOT execute any tool before plan approval!"
        assert res.pending_plan_id and res.pending_plan_id.startswith("plan_")

        revised = await plan_gate.revise_plan(res.pending_plan_id, "only check port 8080")
        assert revised is not None and "only check port 8080" in revised.effective_input

        plan = plan_gate.pop_plan(res.pending_plan_id)
        assert plan is not None

    with patch.object(kernel, "_stream_ollama_step", AsyncMock(return_value=("Port 8080 inspected, sir.", []))), \
         patch("jarvis.core.kernel._is_gpu_saturated_by_other_app", return_value=False):
        exec_res = await kernel.execute(plan.effective_input, channel="telegram", bypass_plan_gate=True)
        assert exec_res.status == "success"
        assert "Port 8080" in exec_res.text_response

    _clear_plans()
    print("[PASS] Multi-step request paused for approval, revised cleanly, then executed on bypass.")


async def test_3_voice_readback_to_telegram():
    print("\n=== TEST 3: Voice Read-Back -> Telegram 1-Tap Card ===")
    _clear_plans()
    kernel = AgentKernel(model_name="jarvis:latest", load_history=False)
    pushed_plans = []

    async def fake_on_plan(p):
        pushed_plans.append(p)

    fake_pipeline = MagicMock()
    with patch("jarvis.core.plan_gate.TaskPlanGate.build_preview_plan", AsyncMock(return_value=("Goal: Organize downloads folder\n1) Group files by extension\nTools: fs_manage", ["fs_manage"]))), \
         patch("jarvis.gateways.voice_gw.SpeechPipeline", return_value=fake_pipeline), \
         patch("jarvis.gateways.voice_gw.stop_active_speech"):
        res = await process_voice_utterance(
            kernel,
            "Jarvis please organize all files inside my downloads folder right now",
            on_plan_created=fake_on_plan,
        )
        assert res.status == "awaiting_plan_approval"
        assert len(pushed_plans) == 1
        assert pushed_plans[0].heard_transcript == "Jarvis please organize all files inside my downloads folder right now"
        assert fake_pipeline.enqueue.called
        spoken_arg = fake_pipeline.enqueue.call_args[0][0]
        assert "I heard:" in spoken_arg

    # Confirm via quick voice cancellation
    with patch("jarvis.gateways.voice_gw.SpeechPipeline", return_value=fake_pipeline):
        cancel_res = await process_voice_utterance(kernel, "cancel", on_plan_created=fake_on_plan)
        assert cancel_res.status == "cancelled"
        assert plan_gate.get_latest(channel="voice") is None

    _clear_plans()
    print("[PASS] Voice Read-Back spoke heard transcript, pushed plan card, and handled voice cancel.")


async def test_4_telegram_callbacks_and_voice_toggle():
    print("\n=== TEST 4: Telegram Inline Plan Callbacks & /voice Toggle ===")
    _clear_plans()
    mock_kernel = MagicMock()
    mock_kernel.execute = AsyncMock(return_value=AgentResult(text_response="Completed approved plan, sir.", status="success"))
    gw = TelegramGateway(mock_kernel)
    gw.token = "TEST"
    gw.api_url = "https://api.telegram.org/botTEST"
    gw.authorized_chat_id = "123"
    gw.send_message = AsyncMock(return_value=True)
    mock_http = MagicMock()
    mock_http.post = AsyncMock(return_value=MagicMock(status_code=200))

    try:
        # 1. /voice off -> /voice on
        await gw._handle_message(mock_http, {"chat": {"id": "123"}, "text": "/voice off"})
        assert is_voice_enabled() is False
        await gw._handle_message(mock_http, {"chat": {"id": "123"}, "text": "/voice on"})
        assert is_voice_enabled() is True

        # 2. Inline plan_edit -> follow-up text revision -> plan_approve
        with patch("jarvis.core.plan_gate.TaskPlanGate.build_preview_plan", AsyncMock(return_value=("Goal: Test Telegram plan\n1) Step 1\nTools: none", []))):
            plan = await plan_gate.create_pending("step 1 then step 2", "step 1 then step 2", channel="telegram")
            gw.send_plan_prompt = AsyncMock(return_value=True)

            await gw._handle_callback_query(mock_http, {"id": "cb_edit", "message": {"chat": {"id": "123"}}, "data": f"plan_edit:{plan.plan_id}"})
            assert gw._awaiting_plan_edit.get("123") == plan.plan_id

            await gw._handle_message(mock_http, {"chat": {"id": "123"}, "text": "skip step 2"})
            gw.send_plan_prompt.assert_awaited_once()
            assert "skip step 2" in plan.effective_input

            await gw._handle_callback_query(mock_http, {"id": "cb_ok", "message": {"chat": {"id": "123"}}, "data": f"plan_approve:{plan.plan_id}"})
            mock_kernel.execute.assert_awaited_once()
            assert mock_kernel.execute.call_args.kwargs.get("bypass_plan_gate") is True
    finally:
        set_voice_enabled(True)
        _clear_plans()
    print("[PASS] Telegram /voice toggle, plan_edit follow-up, and plan_approve verified.")


async def test_5_cli_chat_first_commands():
    print("\n=== TEST 5: PC CLI Chat-First Gateway Controls ===")
    _clear_plans()
    kernel = AgentKernel(model_name="jarvis:latest", load_history=False)

    try:
        h = await handle_cli_command(kernel, "/help")
        assert h["action"] == "help" and "/rollback" in h["text"]

        v_off = await handle_cli_command(kernel, "/voice off")
        assert v_off["enabled"] is False and is_voice_enabled() is False
        v_on = await handle_cli_command(kernel, "/voice on")
        assert v_on["enabled"] is True and is_voice_enabled() is True

        with patch("jarvis.core.plan_gate.TaskPlanGate.build_preview_plan", AsyncMock(return_value=("Goal: Multi-step CLI\n1) Scan C:\n2) Flush DNS\nTools: storage_and_registry, network_diagnose_and_fix", ["storage_and_registry", "network_diagnose_and_fix"]))):
            asked = await handle_cli_command(kernel, "scan cache bloat then flush dns")
            assert asked["result"].status == "awaiting_plan_approval"
            pid = asked["result"].pending_plan_id

            rev = await handle_cli_command(kernel, "/edit only flush dns")
            assert rev["action"] == "plan_revised" and rev["plan_id"] == pid

        with patch.object(kernel, "execute", AsyncMock(return_value=AgentResult(text_response="Flushed DNS, sir.", status="success"))) as k_exec:
            ok = await handle_cli_command(kernel, "y")
            assert ok["action"] == "plan_approved" and ok["plan_id"] == pid
            k_exec.assert_awaited_once()
            assert k_exec.call_args.kwargs.get("bypass_plan_gate") is True
    finally:
        set_voice_enabled(True)
        _clear_plans()
    print("[PASS] CLI Chat-First commands (/help, /voice, /edit, y approve) verified.")


async def test_6_budget_and_system_channel_compat():
    print("\n=== TEST 6: num_ctx=3072 Tool Budget & channel='system' Non-Interference ===")
    _clear_plans()
    for q in ["", "play spotify", "draw mindmap on chrome", "scan cache bloat then check port 8080"]:
        tools = registry.get_ollama_tools(q)
        assert len(tools) <= 14, f"Too many tools ({len(tools)}) for query '{q}'"

    kernel = AgentKernel(model_name="jarvis:latest", load_history=False)
    with patch.object(kernel, "_stream_ollama_step", AsyncMock(return_value=("Direct system execution OK, sir.", []))), \
         patch("jarvis.core.kernel._is_gpu_saturated_by_other_app", return_value=False):
        res = await kernel.execute("inspect logs then summarize telemetry", channel="system")
        assert res.status == "success" and res.pending_plan_id is None
    print("[PASS] Tool count strictly <= 14 and channel='system' bypasses interactive prompt.")


if __name__ == "__main__":
    test_1_complexity_classifier()
    asyncio.run(test_2_kernel_plan_approve_and_revise())
    asyncio.run(test_3_voice_readback_to_telegram())
    asyncio.run(test_4_telegram_callbacks_and_voice_toggle())
    asyncio.run(test_5_cli_chat_first_commands())
    asyncio.run(test_6_budget_and_system_channel_compat())
    print("\nALL CYCLE 1 CHAT-FIRST & PLAN GATE TESTS PASSED!")
