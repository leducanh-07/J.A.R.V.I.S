"""
Verification Suite for J.A.R.V.I.S. 3.0 Multitasking & System Intelligence (Phases A-E):
- Phase A: PriorityLLMExecutor (P1 jumps ahead of P3) & Non-Focus-Stealing Browser Tab Leases
- Phase B: GoalDAGRunner (parallel waves, {{step_id.result}} piping, cycle guard, pause/resume/cancel)
- Phase C: Governed OS FileOps (list, glob, grep, organize + dry_run + undo_last, zip, recycle boundary) & Shell allowlist
- Phase D: Persistent Cron Scheduler (survives reload) + FolderWatcher / HealthWatchdog + Telegram inline callback
- Phase E: Fused UIA+OCR Screen Inspector + Voice Clone Virtual Cable sidecar PCM routing + Meeting sliding VAD
"""
import asyncio
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.browser.cdp_bridge import BrowserSessionManager
from jarvis.core.compute_scheduler import (
    PRIORITY_BACKGROUND,
    PRIORITY_INTERACTIVE,
    PriorityLLMExecutor,
)
from jarvis.core.dag_planner import DAGNode, GoalDAGRunner
from jarvis.core.event_watchers import FolderWatcher, HealthWatchdog
from jarvis.core.scheduler import SchedulerManager
from jarvis.core.task_engine import AutonomousTaskEngine
from jarvis.gateways.telegram_gw import TelegramGateway
from jarvis.modules.voice_clone import speak_to_meeting
from jarvis.schemas.os_ops import FsManageSchema, ShellExecuteSchema
from jarvis.tools.os_ops_tool import handle_fs_manage, handle_shell_execute
from jarvis.tools.screen_inspector import inspect_desktop_state


def test_phase_a_priority_arbiter_and_tab_leases():
    print("\n=== TEST 1 (Phase A): PriorityLLMExecutor & Isolated CDP Tab Leases ===")
    arb = PriorityLLMExecutor()
    order = []
    gate = threading.Event()

    def blocker():
        gate.wait(timeout=2.0)
        order.append("blocker")

    arb.submit_sync(blocker, priority=PRIORITY_INTERACTIVE)
    f_bg1 = arb.submit_sync(lambda: order.append("P3_bg_1"), priority=PRIORITY_BACKGROUND)
    f_bg2 = arb.submit_sync(lambda: order.append("P3_bg_2"), priority=PRIORITY_BACKGROUND)
    f_hi = arb.submit_sync(lambda: order.append("P1_interactive"), priority=PRIORITY_INTERACTIVE)
    gate.set()

    f_hi.result(timeout=3.0)
    f_bg1.result(timeout=3.0)
    f_bg2.result(timeout=3.0)
    print(f"Execution order: {order}")
    assert order.index("P1_interactive") < order.index("P3_bg_1"), f"P1 did not preempt P3: {order}"

    async def _tab_lease_test():
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(f"<html><title>Tab {self.path}</title><body><button id='b'>{self.path}</button></body></html>".encode())

        srv = HTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        from playwright.async_api import async_playwright
        pw = await async_playwright().start()
        try:
            browser = await pw.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context()
        p0 = await ctx.new_page()
        bridge = BrowserSessionManager()
        bridge._pw = pw
        bridge._browser = browser
        bridge._context = ctx
        bridge._active_page = p0

        try:
            t1_page = await bridge.acquire_task_page("task_a", url_hint=f"http://127.0.0.1:{port}/a", steal_focus=False)
            t2_page = await bridge.acquire_task_page("task_b", url_hint=f"http://127.0.0.1:{port}/b", steal_focus=False)
            assert t1_page is not t2_page, "Concurrent tasks must receive isolated tabs!"
            await bridge.release_task_page("task_a", close_tab=True)
            await bridge.release_task_page("task_b", close_tab=True)
        finally:
            await browser.close()
            await pw.stop()
            srv.shutdown()

    asyncio.run(_tab_lease_test())
    print("[PASS] Priority arbiter preemption and isolated browser tab leasing verified.")


async def test_phase_b_goal_dag_and_pause_resume():
    print("\n=== TEST 2 (Phase B): Goal-DAG Orchestrator & Task Pause/Resume ===")
    runner = GoalDAGRunner()
    nodes = [
        DAGNode("step_a", "research", "alpha", params={"query": "python"}),
        DAGNode("step_b", "code_sandbox", "run math", params={"code": "print(21*2)"}),
        DAGNode("step_c", "code_sandbox", "combine", params={"code": "print('''{{step_b.result}}''' + '_ok')"}, depends_on=["step_a", "step_b"]),
    ]

    with patch("jarvis.tools.search_tool.search_online_knowledge", AsyncMock(return_value=[{"title": "Python", "snippet": "Lang"}])):
        res = await runner.execute_dag("Cross-worker pipeline", nodes)
        print(f"DAG result: {res}")
        assert res["ok"] is True
        assert res["waves"] == 2
        assert "42" in res["outputs"]["step_c"]

    engine = AutonomousTaskEngine()
    from jarvis.core.task_engine import TaskRun
    tr = TaskRun(task_id="t99", goal="Test Pause")
    engine._active_runs["t99"] = tr
    assert engine.pause_task("t99") is True and tr.status == "paused"
    assert not tr.resume_event.is_set()
    assert engine.resume_task("t99") is True and tr.status == "running"
    assert tr.resume_event.is_set()
    engine._active_runs.pop("t99", None)
    print("[PASS] Parallel DAG waves, variable piping, and task pause/resume verified.")


async def test_phase_c_os_ops_and_governed_shell():
    print("\n=== TEST 3 (Phase C): Governed OS FileOps (Dry-Run + Undo) & Allowlisted Shell ===")
    tmp_dir = ROOT / "temp" / "test_phase_c"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        (tmp_dir / "notes.txt").write_text("hello jarvis multitask", encoding="utf-8")
        (tmp_dir / "photo.png").write_bytes(b"PNG")
        (tmp_dir / "script.py").write_text("print('hi')\n", encoding="utf-8")

        grep_out = await handle_fs_manage(FsManageSchema(action="grep_text", path=str(tmp_dir), query="multitask"))
        assert "notes.txt" in grep_out

        dry = await handle_fs_manage(FsManageSchema(action="organize_by_type", path=str(tmp_dir), dry_run=True))
        assert "Dry-run preview" in dry and (tmp_dir / "notes.txt").is_file()

        real = await handle_fs_manage(FsManageSchema(action="organize_by_type", path=str(tmp_dir), dry_run=False))
        assert "Organized 3 file(s)" in real and (tmp_dir / "Documents" / "notes.txt").is_file()

        undone = await handle_fs_manage(FsManageSchema(action="undo_last", path=str(tmp_dir)))
        assert "restored 3 file(s)" in undone and (tmp_dir / "notes.txt").is_file()

        # Shell allowlist checks
        safe_cmd = await handle_shell_execute(ShellExecuteSchema(command="python --version"))
        assert "Exit 0" in safe_cmd and "Python" in safe_cmd

        blocked = await handle_shell_execute(ShellExecuteSchema(command="Remove-Item -Recurse C:\\Windows"))
        assert "Blocked" in blocked
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("[PASS] Reversible file organization, grep, shell allowlist & safety block verified.")


async def test_phase_d_scheduler_watchers_and_callbacks():
    print("\n=== TEST 4 (Phase D): Persistent Scheduler, Watchers & Telegram Callbacks ===")
    tmp_dir = ROOT / "temp" / "test_phase_d"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        db_file = tmp_dir / "sched.db"
        s1 = SchedulerManager(sqlite_path=db_file)
        s1.add_reminder(30, "Persistent LMS deadline check", recurring=True)
        assert len(s1.list_reminders()) == 1

        # Simulate process restart with new SchedulerManager instance
        s2 = SchedulerManager(sqlite_path=db_file)
        restored = s2.load_persisted_jobs()
        assert restored == 1 and s2.list_reminders()[0]["recurring"] is True
        s2.clear_all()

        watch_dir = tmp_dir / "downloads"
        watch_dir.mkdir()
        fw = FolderWatcher(directories=[watch_dir])
        fw.prime()
        (watch_dir / "lecture4.xmind").write_bytes(b"PK")
        new_files = fw.poll_new_files()
        assert len(new_files) == 1 and new_files[0].name == "lecture4.xmind"

        hw = HealthWatchdog(min_disk_gb=99999.0, cooldown_sec=60.0)
        alerts = hw.check_once()
        assert any("Low disk warning" in a for a in alerts)

        # Telegram inline callback_query confirm test
        gw = TelegramGateway(MagicMock())
        gw.token = "TEST"
        gw.api_url = "https://api.telegram.org/botTEST"
        gw.authorized_chat_id = "123"
        gw.send_message = AsyncMock(return_value=True)
        mock_http = MagicMock()
        mock_http.post = AsyncMock()
        with patch("jarvis.core.task_engine.task_engine.pop_pending_confirmation", return_value={"action": "click", "target": "Submit", "description": "Submit test"}), \
             patch("jarvis.browser.cdp_bridge.browser_bridge.perform_action", AsyncMock(return_value={"ok": True})) as act_mock:
            await gw._handle_callback_query(mock_http, {"id": "cb1", "message": {"chat": {"id": "123"}}, "data": "confirm:abc123"})
            act_mock.assert_awaited_once()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("[PASS] Persistent cron restore, folder/health watchers & Telegram callback confirm verified.")


async def test_phase_e_fused_vision_and_virtual_cable_routing():
    print("\n=== TEST 5 (Phase E): Fused UIA+OCR Screen Inspector & Virtual Cable Routing ===")
    with patch("jarvis.tools.screen_inspector.get_foreground_window_details", return_value={"title": "MockApp", "process": "app.exe"}), \
         patch("jarvis.bridge.win_sidecar.sidecar.is_alive", return_value=True), \
         patch("jarvis.bridge.win_sidecar.sidecar.call", return_value=[{"type": "Button", "name": "Submit Work", "x": 100, "y": 200}]), \
         patch("jarvis.tools.screen_inspector.capture_desktop_image", return_value=None):
        summary = await inspect_desktop_state()
        assert "Submit Work" in summary and "MockApp" in summary

    with patch("jarvis.modules.voice_clone.edge_tts.Communicate") as comm_cls, \
         patch("jarvis.modules.voice_clone.unmute_meeting", return_value=True), \
         patch("jarvis.modules.voice_clone.mute_meeting", return_value=True), \
         patch("jarvis.modules.voice_clone.find_virtual_cable_speaker", return_value=SimpleNamespace(name="CABLE Input")), \
         patch("jarvis.bridge.win_sidecar.sidecar.is_alive", return_value=True), \
         patch("jarvis.bridge.win_sidecar.sidecar.play_audio_to_device", return_value=True) as play_mock:
        inst = MagicMock()
        async def fake_save(p):
            Path(p).write_bytes(b"ID3")
        inst.save = fake_save
        comm_cls.return_value = inst
        ok = await speak_to_meeting("Dạ em trình bày câu trả lời ạ.", language="vi")
        assert ok is True
        play_mock.assert_called_once()
        assert play_mock.call_args[0][1] == "cable input"
    print("[PASS] Fused UIA+OCR inspector and NAudio Virtual Cable PCM routing verified.")


if __name__ == "__main__":
    test_phase_a_priority_arbiter_and_tab_leases()
    asyncio.run(test_phase_b_goal_dag_and_pause_resume())
    asyncio.run(test_phase_c_os_ops_and_governed_shell())
    asyncio.run(test_phase_d_scheduler_watchers_and_callbacks())
    asyncio.run(test_phase_e_fused_vision_and_virtual_cable_routing())
    print("\nALL MULTITASKING & SYSTEM INTELLIGENCE TESTS (PHASES A-E) PASSED!")
