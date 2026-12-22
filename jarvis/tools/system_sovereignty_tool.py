"""
J.A.R.V.I.S. System Sovereignty Control Plane Tools
Implements deep Windows governance:
- Process Governor (hung detection, CPU priority, safe terminate, Standby RAM purge, Per-App Audio Mixer)
- Service, Startup & Winget Package Controller
- Network & Port Diagnostics / Auto-Remediation
- Storage Cache Cleaner & Snapshot-Protected Registry Editor
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil

from jarvis.bridge.win_sidecar import ensure_sidecar_running, sidecar
from jarvis.core.authority_policy import authority_policy, is_admin, snapshot_manager
from jarvis.core.tool_registry import registry
from jarvis.schemas.system_sovereignty import (
    NetworkToolSchema,
    ProcessGovernorSchema,
    ServiceStartupSchema,
    StorageRegistrySchema,
)

logger = logging.getLogger("jarvis.tools.sovereignty")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_CRITICAL_PROCESSES = {
    "system",
    "idle",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "lsm.exe",
    "svchost.exe",
    "dwm.exe",
    "winlogon.exe",
    "fontdrvhost.exe",
    "memory compression",
}

_PRIORITY_MAP = {
    "low": psutil.IDLE_PRIORITY_CLASS,
    "below_normal": psutil.BELOW_NORMAL_PRIORITY_CLASS,
    "normal": psutil.NORMAL_PRIORITY_CLASS,
    "above_normal": psutil.ABOVE_NORMAL_PRIORITY_CLASS,
    "high": psutil.HIGH_PRIORITY_CLASS,
}


def _find_matching_processes(target: str) -> List[psutil.Process]:
    q = (target or "").strip().lower()
    if not q:
        return []
    matches: List[psutil.Process] = []
    if q.isdigit():
        try:
            matches.append(psutil.Process(int(q)))
            return matches
        except Exception:
            return []

    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name == q or name == f"{q}.exe" or q in name:
                matches.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return matches


def _is_critical_process(proc: psutil.Process) -> bool:
    try:
        name = proc.name().lower()
        return name in _CRITICAL_PROCESSES or proc.pid in (0, 4)
    except Exception:
        return True


def _cache_targets() -> List[Tuple[str, Path]]:
    local_app = Path(os.getenv("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
    targets = [
        ("User Temp", Path(os.getenv("TEMP", str(local_app / "Temp")))),
        ("NVIDIA DXCache", local_app / "NVIDIA" / "DXCache"),
        ("DirectX Shader Cache", local_app / "D3DSCache"),
        ("CrashDumps", local_app / "CrashDumps"),
    ]
    return [(label, p) for label, p in targets if p.exists()]


def clean_unlocked_caches() -> Dict[str, Any]:
    """Safely removes unlocked temp and GPU shader cache files without disrupting running apps."""
    freed_bytes = 0
    removed_files = 0
    skipped_locked = 0
    details: List[str] = []

    for label, folder in _cache_targets():
        folder_freed = 0
        for root, dirs, files in os.walk(folder, topdown=False):
            for fname in files:
                fp = Path(root) / fname
                try:
                    sz = fp.stat().st_size
                    fp.unlink()
                    freed_bytes += sz
                    folder_freed += sz
                    removed_files += 1
                except (PermissionError, OSError):
                    skipped_locked += 1
            for dname in dirs:
                dp = Path(root) / dname
                try:
                    dp.rmdir()
                except OSError:
                    pass
        if folder_freed > 0:
            details.append(f"{label}: {folder_freed / (1024 * 1024):.1f} MB")

    return {
        "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        "removed_files": removed_files,
        "skipped_locked": skipped_locked,
        "details": details,
    }


def _folder_size_mb(folder: Path) -> float:
    total = 0
    try:
        for root, _, files in os.walk(folder):
            for fname in files:
                try:
                    total += (Path(root) / fname).stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return round(total / (1024 * 1024), 1)


@registry.register(name="process_governor", schema_cls=ProcessGovernorSchema)
async def handle_process_governor(params: ProcessGovernorSchema) -> str:
    """Manages Windows processes, hung windows, CPU priority, Standby RAM, and per-app audio."""
    act = params.action

    if act == "list_heavy":
        procs = []
        for p in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                mi = p.info.get("memory_info")
                if mi and mi.rss > 0:
                    procs.append((p.info["pid"], p.info["name"], mi.rss / (1024 * 1024)))
            except Exception:
                continue
        procs.sort(key=lambda x: x[2], reverse=True)
        snapshot_manager.log_audit(1, "process_list_heavy", "system", "ok")
        lines = ["Top memory-consuming processes, sir:"]
        for pid, name, mb in procs[:12]:
            lines.append(f"• {name} (PID {pid}) — {mb:.0f} MB")
        return "\n".join(lines)

    if act == "check_hung":
        ensure_sidecar_running(hidden=True)
        hung = sidecar.check_hung_windows()
        if hung is None:
            return "Could not query C# sidecar for hung windows right now, sir."
        if not hung:
            return "All visible desktop windows are responsive; no frozen applications detected, sir."
        lines = ["Detected unresponsive (hung) windows, sir:"]
        for w in hung:
            lines.append(f"• {w.get('process')} (PID {w.get('pid')}): {w.get('title')}")
        return "\n".join(lines)

    if act == "list_app_audio":
        ensure_sidecar_running(hidden=True)
        sessions = sidecar.list_audio_sessions()
        if not sessions:
            return "No active per-app audio mixer sessions were detected right now, sir."
        lines = ["Active Windows Audio Mixer sessions, sir:"]
        for s in sessions[:15]:
            name = s.get("process") or s.get("display_name") or f"PID {s.get('pid')}"
            muted_tag = " [MUTED]" if s.get("muted") else ""
            lines.append(f"• {name}: {s.get('volume')}%{muted_tag}")
        return "\n".join(lines)

    if act == "app_volume":
        if not params.target:
            return "Please specify which application audio session to adjust, sir."
        ensure_sidecar_running(hidden=True)
        res = sidecar.set_app_volume(params.target, level=params.volume_level, mute=params.mute)
        if not res or not res.get("ok"):
            return f"No active audio session matched '{params.target}', sir."
        snapshot_manager.log_audit(1, "app_volume", params.target, "ok", str(res))
        mute_note = " (muted)" if res.get("muted") else ""
        return f"Adjusted {res.get('app') or params.target} volume to {res.get('volume')}%{mute_note}, sir."

    if act == "purge_standby_ram":
        ensure_sidecar_running(hidden=True)
        res = sidecar.purge_standby_memory() or {}
        if res.get("ok"):
            snapshot_manager.log_audit(1, "purge_standby_ram", "memory", "ok")
            return "Purged Windows Standby RAM list cleanly, sir."
        if res.get("reason") == "requires_admin":
            return "Standby RAM list purge requires Administrator privileges (start JARVIS via 'jarvis_ctl.py elevate' or Admin PowerShell), sir."
        return f"Could not purge Standby RAM ({res}), sir."

    if act == "set_priority":
        if not params.target or not params.priority:
            return "Both target process and priority level are required, sir."
        matches = _find_matching_processes(params.target)
        if not matches:
            return f"No running process matched '{params.target}', sir."
        cls = _PRIORITY_MAP[params.priority]
        changed = 0
        for p in matches:
            try:
                p.nice(cls)
                changed += 1
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                continue
        if changed == 0:
            return f"Permission denied updating priority for '{params.target}', sir."
        snapshot_manager.log_audit(2, "set_priority", params.target, "ok", f"priority={params.priority}, count={changed}")
        return f"Set CPU priority to '{params.priority}' on {changed} instance(s) of {matches[0].name()}, sir."

    if act == "terminate":
        if not params.target:
            return "Please specify the target process name or PID to terminate, sir."
        matches = _find_matching_processes(params.target)
        if not matches:
            return f"No running process matched '{params.target}', sir."
        for p in matches:
            if _is_critical_process(p):
                snapshot_manager.log_audit(3, "terminate_process", p.name(), "refused_critical")
                return f"Refused: '{p.name()}' is a critical Windows OS process, sir."

        def _do_kill() -> str:
            killed = 0
            for proc in matches:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                    killed += 1
                except psutil.TimeoutExpired:
                    proc.kill()
                    killed += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            snapshot_manager.log_audit(2, "terminate_process", params.target or "", "ok", f"killed={killed}")
            return f"Terminated {killed} process(es) matching '{params.target}', sir." if killed else f"Access denied terminating '{params.target}', sir."

        # Heavy multi-process / Level 3 guard if >2 matches and not sovereign
        if len(matches) > 2 and not authority_policy.is_sovereign_session_active():
            return authority_policy.queue_confirmation(
                "terminate_processes",
                params.target,
                _do_kill,
                preview=f"{len(matches)} processes matched",
            )["message"]
        return _do_kill()

    return f"Unknown process_governor action '{act}', sir."


@registry.register(name="service_and_startup", schema_cls=ServiceStartupSchema)
async def handle_service_and_startup(params: ServiceStartupSchema) -> str:
    """Inspects/restarts Windows Services, lists startup apps, and manages winget packages."""
    act = params.action
    q = (params.target or "").strip()

    if act == "list_services":
        q_low = q.lower()
        found: List[str] = []
        for svc in psutil.win_service_iter():
            try:
                name = svc.name()
                disp = svc.display_name()
                if q_low and q_low not in name.lower() and q_low not in disp.lower():
                    continue
                found.append(f"• {name} ({disp}) — {svc.status()}")
                if len(found) >= 25:
                    break
            except Exception:
                continue
        return ("Windows Services:\n" + "\n".join(found)) if found else f"No services matching '{q}', sir."

    if act in {"start_service", "stop_service", "restart_service"}:
        if not q:
            return "Please provide the exact Windows Service name, sir."
        if not is_admin():
            return f"Service '{q}' control requires Administrator privileges (launch JARVIS elevated via 'jarvis_ctl.py elevate'), sir."
        ps_cmd = {"start_service": "Start-Service", "stop_service": "Stop-Service", "restart_service": "Restart-Service"}[act]

        def _svc_exec() -> str:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", f"{ps_cmd} -Name '{q}' -ErrorAction Stop"],
                capture_output=True,
                text=True,
                timeout=20,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
            snapshot_manager.log_audit(2, act, q, "ok" if res.returncode == 0 else "error", res.stderr.strip())
            if res.returncode == 0:
                return f"Executed {ps_cmd} on '{q}' cleanly, sir."
            return f"{ps_cmd} failed on '{q}': {res.stderr.strip()}"

        if act == "stop_service" and not authority_policy.is_sovereign_session_active():
            return authority_policy.queue_confirmation(act, q, _svc_exec)["message"]
        return _svc_exec()

    if act == "list_startup":
        import winreg
        items: List[str] = []
        run_paths = [
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", "HKCU"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run", "HKLM"),
        ]
        for hive, subkey, label in run_paths:
            try:
                with winreg.OpenKey(hive, subkey) as k:
                    idx = 0
                    while True:
                        name, val, _ = winreg.EnumValue(k, idx)
                        items.append(f"• [{label}] {name}: {str(val)[:90]}")
                        idx += 1
            except OSError:
                continue
        return ("Startup applications:\n" + "\n".join(items[:25])) if items else "No startup entries found, sir."

    if act == "winget_search":
        if not q:
            return "Please specify an application name or package ID to search via winget, sir."
        res = subprocess.run(
            ["winget", "search", q, "--accept-source-agreements"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        out = (res.stdout or res.stderr or "").strip()
        return f"Winget results for '{q}':\n{out[:2500]}"

    if act in {"winget_install", "winget_upgrade"}:
        if not q:
            return "Please provide a package ID for winget, sir."
        verb = "install" if act == "winget_install" else "upgrade"

        def _winget_exec() -> str:
            res = subprocess.run(
                ["winget", verb, "--id", q, "-e", "--accept-package-agreements", "--accept-source-agreements"],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
            snapshot_manager.log_audit(3, act, q, "ok" if res.returncode == 0 else "error", res.stdout[-240:])
            return f"Winget {verb} '{q}' exited with {res.returncode}:\n{(res.stdout or res.stderr)[-1200:]}"

        if not authority_policy.is_sovereign_session_active():
            return authority_policy.queue_confirmation(act, q, _winget_exec)["message"]
        return _winget_exec()

    return f"Unknown service_and_startup action '{act}', sir."


@registry.register(name="network_diagnose_and_fix", schema_cls=NetworkToolSchema)
async def handle_network_tool(params: NetworkToolSchema) -> str:
    """Inspects/frees ports, measures local vs DNS vs WAN ping latency, flushes DNS, or resets adapters."""
    act = params.action

    if act == "port_owner":
        if not params.port:
            return "Please provide a TCP/UDP port number, sir."
        owners = []
        seen_pids = set()
        for c in psutil.net_connections(kind="inet"):
            if c.laddr and c.laddr.port == params.port and c.pid and c.pid not in seen_pids:
                seen_pids.add(c.pid)
                try:
                    p = psutil.Process(c.pid)
                    owners.append(f"• Port {params.port} -> {p.name()} (PID {c.pid}, status={c.status})")
                except Exception:
                    owners.append(f"• Port {params.port} -> PID {c.pid} ({c.status})")
        snapshot_manager.log_audit(1, "port_owner", str(params.port), "ok")
        return "\n".join(owners) if owners else f"Port {params.port} is currently free with no listening owner, sir."

    if act == "free_port":
        if not params.port:
            return "Please provide a port number to free, sir."
        pids = {c.pid for c in psutil.net_connections(kind="inet") if c.laddr and c.laddr.port == params.port and c.pid}
        if not pids:
            return f"Port {params.port} is already free, sir."
        procs: List[psutil.Process] = []
        for pid in pids:
            if pid < 100:
                return f"Refused: PID {pid} holding port {params.port} is an OS system process, sir."
            try:
                p = psutil.Process(pid)
                if _is_critical_process(p):
                    return f"Refused: '{p.name()}' holding port {params.port} is a critical OS process, sir."
                procs.append(p)
            except Exception:
                continue

        def _free() -> str:
            freed = 0
            for p in procs:
                try:
                    p.terminate()
                    p.wait(timeout=2.0)
                    freed += 1
                except Exception:
                    try:
                        p.kill()
                        freed += 1
                    except Exception:
                        pass
            snapshot_manager.log_audit(2, "free_port", str(params.port), "ok", f"terminated={freed}")
            return f"Freed port {params.port} by stopping {freed} process(es), sir."

        return _free()

    if act == "ping_diagnostics":
        ip_out = subprocess.check_output(["ipconfig"], encoding="utf-8", errors="ignore", timeout=4, creationflags=_CREATE_NO_WINDOW)
        gw_match = re.search(r"Default Gateway[\.\s]*:\s*([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)", ip_out)
        targets = []
        if gw_match:
            targets.append(("Router/Gateway", gw_match.group(1)))
        targets.extend([("Cloudflare DNS", "1.1.1.1"), ("Domain/DNS", params.target or "google.com")])

        lines = ["Network latency diagnostics, sir:"]
        for label, host in targets:
            res = subprocess.run(["ping", "-n", "2", "-w", "1200", host], capture_output=True, text=True, creationflags=_CREATE_NO_WINDOW, check=False)
            m_avg = re.search(r"Average\s*=\s*(\d+ms)", res.stdout or "")
            summary = m_avg.group(1) if m_avg else ("OK" if res.returncode == 0 else "TIMEOUT/UNREACHABLE")
            lines.append(f"• {label} ({host}): {summary}")
        snapshot_manager.log_audit(1, "ping_diagnostics", "network", "ok")
        return "\n".join(lines)

    if act == "flush_dns":
        res = subprocess.run(["ipconfig", "/flushdns"], capture_output=True, text=True, creationflags=_CREATE_NO_WINDOW, check=False)
        snapshot_manager.log_audit(1, "flush_dns", "dns", "ok" if res.returncode == 0 else "error")
        return "Flushed the Windows DNS resolver cache cleanly, sir." if res.returncode == 0 else f"DNS flush returned error: {res.stderr.strip()}"

    if act == "reset_adapter":
        adapter = (params.target or "Wi-Fi").strip()

        def _reset() -> str:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", f"Restart-NetAdapter -Name '{adapter}' -Confirm:$false"],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
            snapshot_manager.log_audit(3, "reset_adapter", adapter, "ok" if res.returncode == 0 else "error")
            return f"Restarted network adapter '{adapter}', sir." if res.returncode == 0 else f"Adapter reset failed: {res.stderr.strip()}"

        if not authority_policy.is_sovereign_session_active():
            return authority_policy.queue_confirmation("reset_adapter", adapter, _reset)["message"]
        return _reset()

    return f"Unknown network tool action '{act}', sir."


@registry.register(name="storage_and_registry", schema_cls=StorageRegistrySchema)
async def handle_storage_and_registry(params: StorageRegistrySchema) -> str:
    """Audits bloat, cleans unlocked caches, reads/writes Registry with snapshots, and rolls back."""
    act = params.action

    if act == "scan_bloat":
        c_usage = psutil.disk_usage("C:\\")
        lines = [f"Drive C: has {c_usage.free / (1024 ** 3):.2f} GB free / {c_usage.total / (1024 ** 3):.1f} GB total, sir:"]
        for label, folder in _cache_targets():
            lines.append(f"• {label} ({folder}): {_folder_size_mb(folder):.1f} MB")
        snapshot_manager.log_audit(1, "scan_bloat", "storage", "ok")
        return "\n".join(lines)

    if act == "clean_caches":
        stats = clean_unlocked_caches()
        snapshot_manager.log_audit(1, "clean_caches", "caches", "ok", str(stats))
        c_free_gb = psutil.disk_usage("C:\\").free / (1024 ** 3)
        breakdown = "; ".join(stats["details"]) if stats["details"] else "only locked/active cache files present"
        return (
            f"Cleaned {stats['removed_files']} unlocked cache file(s), reclaiming {stats['freed_mb']} MB ({breakdown}). "
            f"Drive C: now has {c_free_gb:.2f} GB free, sir."
        )

    if act == "reg_read":
        if not params.reg_path:
            return "Please provide a Registry key path for reg_read, sir."
        cmd = ["reg", "query", params.reg_path]
        if params.value_name:
            cmd.extend(["/v", params.value_name])
        res = subprocess.run(cmd, capture_output=True, text=True, creationflags=_CREATE_NO_WINDOW, check=False)
        snapshot_manager.log_audit(1, "reg_read", params.reg_path, "ok" if res.returncode == 0 else "missing")
        if res.returncode != 0:
            return f"Registry key/value not found: {params.reg_path}, sir."
        return f"Registry query result:\n{res.stdout.strip()[:2500]}"

    if act == "reg_write":
        if not params.reg_path or not params.value_name or params.value_data is None:
            return "reg_path, value_name, and value_data are required for reg_write, sir."

        def _do_reg_write() -> str:
            snap = snapshot_manager.backup_registry_key(params.reg_path or "")
            res = subprocess.run(
                [
                    "reg", "add", params.reg_path or "",
                    "/v", params.value_name or "",
                    "/t", params.value_type,
                    "/d", str(params.value_data),
                    "/f",
                ],
                capture_output=True,
                text=True,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
            snapshot_manager.log_audit(2, "reg_write", f"{params.reg_path}\\{params.value_name}", "ok" if res.returncode == 0 else "error")
            if res.returncode != 0:
                return f"Registry write failed: {(res.stderr or res.stdout).strip()}"
            return f"Updated Registry '{params.reg_path}\\{params.value_name}' (snapshot {snap['id']} saved for '/rollback'), sir."

        upper_key = params.reg_path.strip().upper()
        if (upper_key.startswith("HKLM") or upper_key.startswith("HKEY_LOCAL_MACHINE")) and not authority_policy.is_sovereign_session_active():
            return authority_policy.queue_confirmation(
                "reg_write",
                f"{params.reg_path}\\{params.value_name}",
                _do_reg_write,
                preview=f"{params.value_type}={params.value_data}",
            )["message"]
        return _do_reg_write()

    if act == "rollback_snapshot":
        res = snapshot_manager.rollback_last(snapshot_id=params.snapshot_id)
        return res["summary"]

    return f"Unknown storage_and_registry action '{act}', sir."
