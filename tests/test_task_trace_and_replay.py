"""
Verification Suite for J.A.R.V.I.S. Cycle 3 — Execution Traceability, Post-Action Verifier & Replay:
1. TaskTracer JSONL persistence, recent(), get(), format_history()
2. Post-Action Verifier (verify_tool_outcome catches hidden failures & passes healthy outputs)
3. AgentKernel automatic trace recording on Fast-Path
4. Telegram /history inline buttons & trace_retry:<id> callback + /retry command
5. PC CLI /history & /retry [trace_id] [override]
"""
import asyncio
import shutil
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.core.kernel import AgentKernel, AgentResult  # noqa: E402
from jarvis.core.task_tracer import TaskTracer, task_tracer, verify_tool_outcome  # noqa: E402
from jarvis.gateways.cli_gw import handle_cli_command  # noqa: E402
from jarvis.gateways.telegram_gw import TelegramGateway  # noqa: E402


def test_1_verifier_and_jsonl_tracer():
    print("\n=== TEST 1: Post-Action Verifier & TaskTracer JSONL Persistence ===")
    ok1, note1 = verify_tool_outcome("network_diagnose_and_fix", "Flushed the Windows DNS resolver cache cleanly, sir.")
    assert ok1 is True and note1 == "verified_ok"

    ok2, note2 = verify_tool_outcome("service_and_startup", "Service 'Spooler' control requires Administrator privileges, sir.")
    assert ok2 is False and "requires administrator" in note2

    ok3, note3 = verify_tool_outcome("process_governor", "Access denied terminating 'app.exe', sir.")
    assert ok3 is False and "access denied" in note3

    ok4, note4 = verify_tool_outcome("process_governor", "")
    assert ok4 is False and note4 == "empty_tool_output"

    tmp_dir = ROOT / "temp" / "test_cycle3_traces"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        tracer = TaskTracer(trace_file=tmp_dir / "traces.jsonl", max_entries=10)
        t1 = tracer.record("cli", "flush dns", "network_diagnose_and_fix", {"action": "flush_dns"}, "Flushed DNS cleanly.", "Flushed DNS cleanly.", 14.2)
        t2 = tracer.record("telegram", "restart Spooler", "service_and_startup", {"action": "restart_service"}, "Requires Administrator privileges.", "Requires Admin.", 9.8)
        assert t1.verified_ok is True and t1.status == "success"
        assert t2.verified_ok is False and t2.status == "partial_or_failed"

        rec = tracer.recent(limit=5)
        assert len(rec) == 2 and rec[0].trace_id == t2.trace_id
        assert tracer.get(t1.trace_id).user_input == "flush dns"
        hist = tracer.format_history(limit=5)
        assert t1.trace_id in hist and t2.trace_id in hist and "✅" in hist and "⚠️" in hist
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("[PASS] Post-action verifier and JSONL trace persistence verified.")


async def test_2_kernel_records_fast_path_trace():
    print("\n=== TEST 2: AgentKernel Fast-Path Trace Recording ===")
    tmp_dir = ROOT / "temp" / "test_cycle3_kernel"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    orig_file = task_tracer.trace_file
    task_tracer.trace_file = tmp_dir / "traces.jsonl"
    try:
        kernel = AgentKernel(model_name="jarvis:latest", load_history=False)
        with patch("jarvis.core.kernel.registry.dispatch", AsyncMock(return_value="Flushed DNS cleanly, sir.")):
            res = await kernel.execute("flush dns", channel="cli")
            assert res.status == "success" and res.trace_id and res.trace_id.startswith("trace_")
            saved = task_tracer.get(res.trace_id)
            assert saved is not None and saved.tool_name == "network_diagnose_and_fix" and saved.verified_ok is True
    finally:
        task_tracer.trace_file = orig_file
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("[PASS] AgentKernel automatically records structured Fast-Path traces.")


async def test_3_telegram_and_cli_history_retry():
    print("\n=== TEST 3: Telegram & PC CLI /history and /retry Replay ===")
    tmp_dir = ROOT / "temp" / "test_cycle3_gw"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    orig_file = task_tracer.trace_file
    task_tracer.trace_file = tmp_dir / "traces.jsonl"
    try:
        t = task_tracer.record("telegram", "scan cache bloat", "storage_and_registry", {"action": "scan_bloat"}, "Drive C: 42 GB free", "Drive C: 42 GB free", 21.5)

        mock_kernel = MagicMock()
        mock_kernel.execute = AsyncMock(return_value=AgentResult(text_response="Replayed scan cleanly, sir.", status="success"))

        # Telegram /history + inline trace_retry callback
        gw = TelegramGateway(mock_kernel)
        gw.token = "TEST"
        gw.api_url = "https://api.telegram.org/botTEST"
        gw.authorized_chat_id = "123"
        gw.send_message = AsyncMock(return_value=True)
        mock_http = MagicMock()
        mock_http.post = AsyncMock(return_value=MagicMock(status_code=200))

        await gw._handle_message(mock_http, {"chat": {"id": "123"}, "text": "/history 3"})
        assert mock_http.post.await_count >= 1
        sent_json = mock_http.post.call_args.kwargs.get("json", {})
        assert t.trace_id in sent_json.get("text", "")

        await gw._handle_callback_query(mock_http, {"id": "cb_r", "message": {"chat": {"id": "123"}}, "data": f"trace_retry:{t.trace_id}"})
        mock_kernel.execute.assert_awaited_once()
        assert mock_kernel.execute.call_args.args[0] == "scan cache bloat"
        assert mock_kernel.execute.call_args.kwargs.get("bypass_plan_gate") is True

        # PC CLI /history + /retry with refinement
        cli_h = await handle_cli_command(mock_kernel, "/history 3")
        assert cli_h["action"] == "history" and t.trace_id in cli_h["text"]

        mock_kernel.execute.reset_mock()
        cli_r = await handle_cli_command(mock_kernel, f"/retry {t.trace_id} include D drive")
        assert cli_r["action"] == "trace_retried" and cli_r["trace_id"] == t.trace_id
        assert "include D drive" in mock_kernel.execute.call_args.args[0]
        assert mock_kernel.execute.call_args.kwargs.get("bypass_plan_gate") is False
    finally:
        task_tracer.trace_file = orig_file
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("[PASS] Telegram & CLI /history and /retry replay verified.")


if __name__ == "__main__":
    test_1_verifier_and_jsonl_tracer()
    asyncio.run(test_2_kernel_records_fast_path_trace())
    asyncio.run(test_3_telegram_and_cli_history_retry())
    print("\nALL CYCLE 3 EXECUTION TRACEABILITY & REPLAY TESTS PASSED!")
