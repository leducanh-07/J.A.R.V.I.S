"""
J.A.R.V.I.S. 2.0 System & Workstation Control Tool
Handles workstation security (locking), detailed hardware diagnostics, and live telemetry.
"""
import os
import ctypes
import logging
import platform
import subprocess
import psutil
from typing import Dict, Any, List
from jarvis.schemas.system import SystemControlSchema
from jarvis.core.tool_registry import registry

logger = logging.getLogger("jarvis.tools.system")


def _safe_num(val: str, default: float = 0.0) -> float:
    """Safely parses numeric fields from nvidia-smi, handling '[N/A]' gracefully."""
    try:
        return float(val.strip())
    except Exception:
        return default


def _get_gpu_telemetry() -> Dict[str, Any]:
    """Queries live NVIDIA GPU utilization, VRAM, temperature, and power draw."""
    try:
        output = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,utilization.gpu,temperature.gpu,power.draw,enforced.power.limit",
                "--format=csv,noheader,nounits",
            ],
            encoding="utf-8",
            timeout=2,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        ).strip()
        parts = [p.strip() for p in output.split(",")]
        return {
            "name": parts[0] if len(parts) > 0 else "NVIDIA GPU",
            "total_mb": int(_safe_num(parts[1])) if len(parts) > 1 else 0,
            "used_mb": int(_safe_num(parts[2])) if len(parts) > 2 else 0,
            "utilization": int(_safe_num(parts[3])) if len(parts) > 3 else 0,
            "temp_c": round(_safe_num(parts[4]), 1) if len(parts) > 4 else 0.0,
            "power_w": round(_safe_num(parts[5]), 1) if len(parts) > 5 else 0.0,
            "power_cap_w": round(_safe_num(parts[6]), 1) if len(parts) > 6 else 0.0,
        }
    except Exception:
        return {
            "name": "NVIDIA GPU",
            "total_mb": 0,
            "used_mb": 0,
            "utilization": 0,
            "temp_c": 0.0,
            "power_w": 0.0,
            "power_cap_w": 0.0,
        }


def _get_disk_telemetry() -> List[str]:
    """Collects free/total capacity for mounted local drives (e.g. C:, D:)."""
    lines: List[str] = []
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts or not part.fstype:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
            free_gb = round(usage.free / (1024 ** 3), 2)
            total_gb = round(usage.total / (1024 ** 3), 2)
            lines.append(f"{part.device.rstrip(os.sep)} {free_gb} GB free / {total_gb} GB ({usage.percent}% used)")
        except Exception:
            continue
    return lines


def _get_top_processes(limit: int = 3) -> List[str]:
    """Returns the top memory-consuming processes with RSS in MB."""
    procs = []
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            mem = p.info.get("memory_info")
            if mem and mem.rss > 0:
                procs.append((p.info["name"], mem.rss))
        except Exception:
            continue
    procs.sort(key=lambda x: x[1], reverse=True)
    return [f"{name} ({round(rss / (1024 ** 2))} MB)" for name, rss in procs[:limit]]


@registry.register(name="system_control", schema_cls=SystemControlSchema)
async def handle_system_control(params: SystemControlSchema) -> str:
    """Executes workstation security, diagnostics, or power state actions."""
    action = params.action

    if action == "lock":
        logger.info("Locking workstation display.")
        ctypes.windll.user32.LockWorkStation()
        return "Workstation display locked, sir."

    elif action == "specs":
        cpu_name = platform.processor() or "Intel Core"
        cores = psutil.cpu_count(logical=False)
        threads = psutil.cpu_count(logical=True)
        ram_gb = round(psutil.virtual_memory().total / (1024 ** 3), 1)
        gpu = _get_gpu_telemetry()
        gpu_name = gpu.get("name", "NVIDIA RTX")
        vram_gb = round(gpu.get("total_mb", 6144) / 1024, 1)
        disks = _get_disk_telemetry()

        return (
            f"Workstation hardware specifications, sir:\n"
            f"• CPU: {cpu_name} ({cores} physical cores, {threads} logical threads)\n"
            f"• RAM: {ram_gb} GB\n"
            f"• GPU: {gpu_name} ({vram_gb} GB VRAM)\n"
            f"• Storage: {'; '.join(disks) if disks else 'N/A'}\n"
            f"• Operating System: Windows 11 64-bit"
        )

    elif action == "telemetry":
        cpu_pct = psutil.cpu_percent(interval=0.2)
        vmem = psutil.virtual_memory()
        ram_used_gb = round(vmem.used / (1024 ** 3), 2)
        ram_total_gb = round(vmem.total / (1024 ** 3), 2)
        gpu = _get_gpu_telemetry()
        disks = _get_disk_telemetry()
        top_procs = _get_top_processes(limit=3)

        return (
            f"Workstation telemetry report, sir:\n"
            f"• CPU utilization: {cpu_pct}%\n"
            f"• RAM usage: {ram_used_gb} GB / {ram_total_gb} GB ({vmem.percent}%)\n"
            f"• GPU ({gpu['name']}): {gpu['utilization']}% load, {gpu['temp_c']}°C, {gpu['power_w']}W / {gpu['power_cap_w']}W\n"
            f"• VRAM usage: {gpu['used_mb']} MB / {gpu['total_mb']} MB\n"
            f"• Disk space: {'; '.join(disks) if disks else 'N/A'}\n"
            f"• Top RAM processes: {', '.join(top_procs) if top_procs else 'N/A'}"
        )

    elif action == "sleep":
        logger.info("Putting workstation to sleep.")
        subprocess.run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], check=False)
        return "Placing workstation into sleep mode, sir."

    elif action == "hibernate":
        logger.info("Hibernating workstation.")
        subprocess.run(["shutdown", "/h"], check=False)
        return "Hibernating workstation now, sir."

    elif action == "power_high_perf":
        subprocess.run(["powercfg", "/setactive", "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"], check=False)
        return "Switched Windows Power Plan to High Performance, sir."

    elif action == "power_balanced":
        subprocess.run(["powercfg", "/setactive", "381b4222-f694-41f0-9685-ff5bb260df2e"], check=False)
        return "Switched Windows Power Plan to Balanced, sir."

    elif action == "restart":
        from jarvis.core.authority_policy import authority_policy
        def _do_reboot():
            subprocess.run(["shutdown", "/r", "/t", "5"], check=False)
            return "Initiating workstation reboot in 5 seconds, sir."
        if authority_policy.is_sovereign_session_active():
            return _do_reboot()
        return authority_policy.queue_confirmation("system_restart", "workstation", _do_reboot, preview="reboots in 5s")["message"]

    elif action == "shutdown":
        from jarvis.core.authority_policy import authority_policy
        def _do_shutdown():
            subprocess.run(["shutdown", "/s", "/t", "5"], check=False)
            return "Shutting down workstation in 5 seconds, sir. Good night."
        if authority_policy.is_sovereign_session_active():
            return _do_shutdown()
        return authority_policy.queue_confirmation("system_shutdown", "workstation", _do_shutdown, preview="powers off in 5s")["message"]

    else:
        return f"System action '{action}' is unrecognized, sir."
