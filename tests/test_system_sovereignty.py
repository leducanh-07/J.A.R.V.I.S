"""
Verification Suite for J.A.R.V.I.S. System Sovereignty & Auto-Remediation:
1. Transactional File (.bak) & Registry (.reg) Snapshot + Rollback
2. 3-Tier AuthorityPolicy (Level 3 confirmation queue, /sovereign unlock, catastrophic block preserved)
3. C# Sidecar Named Pipe ACL, Per-App Audio Sessions, Hung Window Check, Standby RAM RPC & Critical Process Guard
4. Network Port Owner, DNS Flush & Storage Bloat Scan Tools
5. AutoRemediationEngine Game Autopilot Enter/Exit Lifecycle
6. Dynamic ToolRegistry Scoping (<= 14 tools per turn for num_ctx=3072)
"""
import asyncio
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import jarvis.tools  # noqa: E402
from jarvis.bridge.win_sidecar import ensure_sidecar_running, sidecar  # noqa: E402
from jarvis.core.authority_policy import (  # noqa: E402
    AuthorityPolicy,
    SystemSnapshotManager,
    authority_policy,
)
from jarvis.core.remediation_engine import HIGH_PERF_POWER_GUID, AutoRemediationEngine  # noqa: E402
from jarvis.core.tool_registry import registry  # noqa: E402
from jarvis.schemas.os_ops import ShellExecuteSchema  # noqa: E402
from jarvis.schemas.system_sovereignty import (  # noqa: E402
    NetworkToolSchema,
    ProcessGovernorSchema,
    StorageRegistrySchema,
)
from jarvis.tools.os_ops_tool import handle_shell_execute  # noqa: E402
from jarvis.tools.system_sovereignty_tool import (  # noqa: E402
    handle_network_tool,
    handle_process_governor,
    handle_storage_and_registry,
)


def test_1_snapshots_file_and_registry_rollback():
    print("\n=== TEST 1: Transactional File (.bak) & Registry (.reg) Snapshot + Rollback ===")
    tmp_dir = ROOT / "temp" / "test_sovereignty_snap"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    test_reg_key = r"HKCU\Software\JarvisSovereigntyUnitTest"

    try:
        mgr = SystemSnapshotManager(
            snapshot_dir=tmp_dir / "snaps",
            audit_log=tmp_dir / "audit.jsonl",
        )
        sample_file = tmp_dir / "sample_config.txt"
        sample_file.write_text("original_v1", encoding="utf-8")

        snap = mgr.backup_file(sample_file)
        assert snap["existed"] is True and snap["backup_path"] is not None
        sample_file.write_text("broken_v2", encoding="utf-8")
        assert sample_file.read_text(encoding="utf-8") == "broken_v2"

        rb = mgr.rollback_last(snap["id"])
        assert rb["ok"] is True, f"File rollback failed: {rb}"
        assert sample_file.read_text(encoding="utf-8") == "original_v1"

        # Registry HKCU snapshot & rollback
        subprocess.run(["reg", "delete", test_reg_key, "/f"], capture_output=True, check=False)
        add1 = subprocess.run(
            ["reg", "add", test_reg_key, "/v", "TestVal", "/t", "REG_DWORD", "/d", "123", "/f"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert add1.returncode == 0

        reg_snap = mgr.backup_registry_key(test_reg_key)
        assert reg_snap["existed"] is True
        subprocess.run(
            ["reg", "add", test_reg_key, "/v", "TestVal", "/t", "REG_DWORD", "/d", "999", "/f"],
            capture_output=True,
            check=False,
        )
        rb_reg = mgr.rollback_last(reg_snap["id"])
        assert rb_reg["ok"] is True, f"Registry rollback failed: {rb_reg}"

        q = subprocess.run(["reg", "query", test_reg_key, "/v", "TestVal"], capture_output=True, text=True, check=False)
        assert "0x7b" in q.stdout.lower(), f"Expected restored 0x7b (123), got: {q.stdout}"
    finally:
        subprocess.run(["reg", "delete", test_reg_key, "/f"], capture_output=True, check=False)
        shutil.rmtree(tmp_dir, ignore_errors=True)
    print("[PASS] File .bak and Registry .reg snapshot/rollback verified.")


async def test_2_authority_matrix_and_os_ops_upgrade():
    print("\n=== TEST 2: AuthorityPolicy Confirmation Queue & OS Ops Governance ===")
    catastrophic = await handle_shell_execute(ShellExecuteSchema(command=r"Remove-Item -Recurse C:\Windows"))
    assert "Blocked" in catastrophic

    authority_policy.revoke_sovereign_session()
    queued_msg = await handle_shell_execute(ShellExecuteSchema(command="whoami"))
    assert "sys_" in queued_msg and "/confirm " in queued_msg, f"Expected Level 3 queue message, got: {queued_msg}"

    import re
    m = re.search(r"(sys_[0-9a-f]{6})", queued_msg)
    assert m is not None
    cid = m.group(1)
    exec_out = await authority_policy.execute_confirmed(cid)
    assert exec_out is not None and "Exit 0" in exec_out, f"Confirmed execution failed: {exec_out}"

    # Verify Sovereign temporary session allows direct execution and revokes cleanly
    authority_policy.grant_sovereign_session(1)
    try:
        direct_out = await handle_shell_execute(ShellExecuteSchema(command="whoami"))
        assert "Exit 0" in direct_out
    finally:
        authority_policy.revoke_sovereign_session()
        assert not authority_policy.is_sovereign_session_active()
    print("[PASS] Catastrophic guard, Level 3 confirmation queue, and /sovereign unlock verified.")


async def test_3_csharp_sidecar_acl_audio_hung_standby():
    print("\n=== TEST 3: C# Sidecar ACL, Per-App Audio, Hung Windows & Process Guard ===")
    started = ensure_sidecar_running(hidden=True, timeout_sec=5.0)
    assert started and sidecar.is_alive(cache_ttl=0.0), "C# Sidecar did not respond on hardened Named Pipe."

    sessions = sidecar.list_audio_sessions()
    assert isinstance(sessions, list), f"Expected list from audio.list_sessions, got: {sessions}"

    hung = sidecar.check_hung_windows()
    assert isinstance(hung, list), f"Expected list from process.check_hung, got: {hung}"

    standby = sidecar.purge_standby_memory()
    assert isinstance(standby, dict) and "ok" in standby, f"Unexpected standby RPC response: {standby}"

    refused = await handle_process_governor(ProcessGovernorSchema(action="terminate", target="lsass.exe"))
    assert "Refused" in refused or "critical" in refused.lower(), f"Critical process must never be killed: {refused}"
    print(f"[PASS] Sidecar ACL IPC live ({len(sessions)} audio session(s), {len(hung)} hung windows), critical guard OK.")


async def test_4_network_and_storage_tools():
    print("\n=== TEST 4: Network Port Owner, DNS Flush & Storage Bloat Scan ===")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    bound_port = sock.getsockname()[1]
    try:
        owner_out = await handle_network_tool(NetworkToolSchema(action="port_owner", port=bound_port))
        assert str(os.getpid()) in owner_out, f"Expected current PID {os.getpid()} holding port {bound_port}, got: {owner_out}"
    finally:
        sock.close()

    dns_out = await handle_network_tool(NetworkToolSchema(action="flush_dns"))
    assert "DNS" in dns_out

    bloat_out = await handle_storage_and_registry(StorageRegistrySchema(action="scan_bloat"))
    assert "Drive C:" in bloat_out
    print("[PASS] Port owner lookup, DNS flush, and cache bloat scan verified.")


async def test_5_game_autopilot_lifecycle():
    print("\n=== TEST 5: AutoRemediationEngine Game Autopilot Lifecycle ===")
    eng = AutoRemediationEngine()
    prior_guid = "381b4222-f694-41f0-9685-ff5bb260df2e"

    def fake_subproc(args, **_kwargs):
        res = MagicMock()
        res.returncode = 0
        res.stderr = ""
        if "/getactivescheme" in args:
            res.stdout = f"Power Scheme GUID: {prior_guid}  (Balanced)"
        else:
            res.stdout = ""
        return res

    mock_http_client = MagicMock()
    mock_http_client.__aenter__ = AsyncMock(return_value=mock_http_client)
    mock_http_client.__aexit__ = AsyncMock(return_value=None)
    mock_http_client.post = AsyncMock(return_value=MagicMock(status_code=200))

    with patch.object(eng, "detect_running_game", return_value="cod.exe"), \
         patch("jarvis.core.remediation_engine.subprocess.run", side_effect=fake_subproc) as run_mock, \
         patch("jarvis.core.remediation_engine.httpx.AsyncClient", return_value=mock_http_client), \
         patch("jarvis.core.remediation_engine.psutil.process_iter", return_value=[]):
        enter_msg = await eng.check_game_autopilot()
        assert enter_msg and "cod.exe" in enter_msg
        assert eng._saved_power_guid == prior_guid
        assert any(HIGH_PERF_POWER_GUID in str(c.args[0]) for c in run_mock.call_args_list)
        mock_http_client.post.assert_awaited_once()

    with patch.object(eng, "detect_running_game", return_value=None), \
         patch("jarvis.core.remediation_engine.subprocess.run", side_effect=fake_subproc) as run_mock:
        exit_msg = await eng.check_game_autopilot()
        assert exit_msg and "Restored" in exit_msg
        assert any(prior_guid in str(c.args[0]) for c in run_mock.call_args_list)
        assert eng._game_active_name is None

    print("[PASS] Game Autopilot enter (High Perf + Ollama keep_alive=0) & exit restoration verified.")


def test_6_tool_registry_token_budget():
    print("\n=== TEST 6: ToolRegistry Dynamic Scoping Budget (<= 14 tools / num_ctx 3072) ===")
    prompts = [
        "",
        "play my spotify playlist",
        "draw the mindmap on LMS chrome page",
        "organize downloads folder and git status",
        "check hung process and kill frozen app or adjust discord volume",
        "scan cache bloat, flush dns, check port 8080 and edit HKCU registry",
    ]
    for p in prompts:
        tools = registry.get_ollama_tools(p)
        names = [t["function"]["name"] for t in tools]
        print(f"  Prompt '{p[:42]}' -> {len(tools)} tools: {names}")
        assert len(tools) <= 14, f"Exceeded 14 tools ({len(tools)}) on prompt '{p}': {names}"
    print("[PASS] All intent scopes strictly within <= 14 tool budget.")


if __name__ == "__main__":
    test_1_snapshots_file_and_registry_rollback()
    asyncio.run(test_2_authority_matrix_and_os_ops_upgrade())
    asyncio.run(test_3_csharp_sidecar_acl_audio_hung_standby())
    asyncio.run(test_4_network_and_storage_tools())
    asyncio.run(test_5_game_autopilot_lifecycle())
    test_6_tool_registry_token_budget()
    print("\nALL SYSTEM SOVEREIGNTY & AUTO-REMEDIATION TESTS PASSED!")
