"""
J.A.R.V.I.S. Proactive Auto-Remediation Engine (Phase 3)
Continuously monitors workstation state to:
1. Game / Heavy-Load Autopilot: detects heavy fullscreen games, switches to High Performance power plan,
   evicts Ollama models from VRAM (keep_alive=0), suspends configured GPU hogs (e.g., Wallpaper Engine),
   purges Standby RAM when elevated, and cleanly restores prior state when the game exits.
2. Storage Auto-Cleaner: reclaims unlocked Temp & NVIDIA DXCache space automatically when C: < threshold.
3. Event Log Crash Doctor: catches GPU TDR (4101/nvlddmkm) & AppCrash/AppHang (1000/1002) events for diagnosis.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from typing import List, Optional, Set

import httpx
import psutil

from jarvis.bridge.win_sidecar import sidecar
from jarvis.core.authority_policy import is_admin, snapshot_manager
from jarvis.tools.system_sovereignty_tool import clean_unlocked_caches

logger = logging.getLogger("jarvis.core.remediation")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0)

HIGH_PERF_POWER_GUID = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"

GAME_PROCESS_NAMES = {
    "cod.exe",
    "sp24-cod.exe",
    "client-win64-shipping.exe",
    "wuthering waves.exe",
    "valorant-win64-shipping.exe",
    "cs2.exe",
    "eldenring.exe",
    "cyberpunk2077.exe",
    "genshinimpact.exe",
    "starrail.exe",
}

PAUSEABLE_GPU_HOGS = {"wallpaper64.exe", "wallpaper32.exe"}


class AutoRemediationEngine:
    """Autonomous workstation health & game-mode remediator."""

    def __init__(self, min_free_c_gb: float = 15.0):
        self.min_free_c_gb = min_free_c_gb
        self._game_active_name: Optional[str] = None
        self._saved_power_guid: Optional[str] = None
        self._paused_apps: List[str] = []
        self._last_disk_clean_ts: float = 0.0
        self._last_evt_check_ts: float = 0.0
        self._seen_event_records: Set[int] = set()

    def detect_running_game(self) -> Optional[str]:
        """Returns the executable name of an active known heavy game, or None."""
        for p in psutil.process_iter(["name"]):
            try:
                name = (p.info.get("name") or "").strip()
                if name.lower() in GAME_PROCESS_NAMES:
                    return name
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return None

    async def check_game_autopilot(self) -> Optional[str]:
        """Transitions workstation into or out of Game Autopilot mode automatically."""
        running_game = self.detect_running_game()

        if running_game and self._game_active_name is None:
            self._game_active_name = running_game
            # 1. Save active Power Scheme GUID
            try:
                res = subprocess.run(
                    ["powercfg", "/getactivescheme"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    creationflags=_CREATE_NO_WINDOW,
                    check=False,
                )
                m_guid = re.search(r"([0-9a-fA-F]{8}-[0-9a-fA-F-]{27})", res.stdout or "")
                if m_guid:
                    self._saved_power_guid = m_guid.group(1)
            except Exception:
                self._saved_power_guid = None

            # 2. Switch to High Performance
            try:
                subprocess.run(
                    ["powercfg", "/setactive", HIGH_PERF_POWER_GUID],
                    capture_output=True,
                    timeout=3,
                    creationflags=_CREATE_NO_WINDOW,
                    check=False,
                )
            except Exception:
                pass

            # 3. Unload jarvis:latest from VRAM immediately so GPU is 100% dedicated to the game
            try:
                async with httpx.AsyncClient(timeout=2.5) as client:
                    await client.post(
                        "http://127.0.0.1:11434/api/generate",
                        json={"model": "jarvis:latest", "keep_alive": 0},
                    )
            except Exception:
                pass

            # 4. Pause known GPU background hogs & save executable paths for restoration
            self._paused_apps.clear()
            for proc in psutil.process_iter(["name"]):
                try:
                    pname = (proc.info.get("name") or "").lower()
                    if pname in PAUSEABLE_GPU_HOGS:
                        exe = proc.exe()
                        if exe:
                            self._paused_apps.append(exe)
                        proc.terminate()
                except Exception:
                    continue

            # 5. Purge Standby RAM list if Administrator
            if is_admin() and sidecar.is_alive(cache_ttl=2.0):
                sidecar.purge_standby_memory()

            if sidecar.is_alive(cache_ttl=2.0):
                sidecar.update_hud(state="GAME_MODE", text=f"Game Autopilot active for {running_game}. VRAM freed.")

            snapshot_manager.log_audit(1, "game_autopilot_enter", running_game, "ok", f"saved_guid={self._saved_power_guid}")
            return f"Game Autopilot engaged for '{running_game}': switched to High Performance and evicted LLM from VRAM, sir."

        if not running_game and self._game_active_name is not None:
            ended_game = self._game_active_name
            self._game_active_name = None

            if self._saved_power_guid and self._saved_power_guid.lower() != HIGH_PERF_POWER_GUID:
                try:
                    subprocess.run(
                        ["powercfg", "/setactive", self._saved_power_guid],
                        capture_output=True,
                        timeout=3,
                        creationflags=_CREATE_NO_WINDOW,
                        check=False,
                    )
                except Exception:
                    pass
            self._saved_power_guid = None

            relaunched = 0
            for exe in self._paused_apps:
                try:
                    subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=_DETACHED_PROCESS)
                    relaunched += 1
                except Exception:
                    continue
            self._paused_apps.clear()

            if sidecar.is_alive(cache_ttl=2.0):
                sidecar.update_hud(state="ONLINE", text="Game session ended. Normal workstation profile restored.")

            snapshot_manager.log_audit(1, "game_autopilot_exit", ended_game, "ok", f"relaunched={relaunched}")
            return f"'{ended_game}' exited. Restored previous workstation Power Plan cleanly, sir."

        return None

    def check_low_disk_auto_clean(self) -> Optional[str]:
        """Automatically clears unlocked temp/shader bloat if C: drops below threshold."""
        now = time.monotonic()
        if (now - self._last_disk_clean_ts) < 3600.0:
            return None
        try:
            free_gb = psutil.disk_usage("C:\\").free / (1024 ** 3)
            if free_gb >= self.min_free_c_gb:
                return None
            self._last_disk_clean_ts = now
            stats = clean_unlocked_caches()
            if stats["freed_mb"] > 0:
                new_free = psutil.disk_usage("C:\\").free / (1024 ** 3)
                snapshot_manager.log_audit(1, "auto_clean_caches", "C:\\", "ok", str(stats))
                return (
                    f"Auto-Remediation: Drive C: dropped to {free_gb:.1f} GB; cleaned {stats['freed_mb']} MB "
                    f"of unlocked caches (now {new_free:.1f} GB free), sir."
                )
        except Exception as e:
            logger.debug(f"Low disk auto-clean note: {e}")
        return None

    def check_windows_event_errors(self) -> List[str]:
        """Polls recent critical/error Windows Event Log records for GPU TDR or application hangs."""
        now = time.monotonic()
        if (now - self._last_evt_check_ts) < 120.0:
            return []
        self._last_evt_check_ts = now

        ps_cmd = (
            "Get-WinEvent -FilterHashtable @{LogName='System','Application'; Level=1,2; "
            "StartTime=(Get-Date).AddMinutes(-3)} -MaxEvents 6 -ErrorAction SilentlyContinue | "
            "Select-Object Id,ProviderName,RecordId,Message | ConvertTo-Json -Compress"
        )
        alerts: List[str] = []
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
            raw = (res.stdout or "").strip()
            if not raw:
                return []
            parsed = json.loads(raw)
            events = parsed if isinstance(parsed, list) else [parsed]
            for ev in events:
                rec_id = int(ev.get("RecordId", 0))
                if not rec_id or rec_id in self._seen_event_records:
                    continue
                self._seen_event_records.add(rec_id)
                ev_id = int(ev.get("Id", 0))
                provider = str(ev.get("ProviderName") or "")
                msg = str(ev.get("Message") or "")

                if ev_id == 4101 or "nvlddmkm" in provider.lower() or "nvlddmkm" in msg.lower():
                    alerts.append(
                        "Crash Doctor: Detected NVIDIA Display Driver TDR reset (Event 4101 / nvlddmkm). "
                        "Consider reducing shader load or running cache cleanup, sir."
                    )
                elif ev_id in (1000, 1002):
                    first_line = msg.splitlines()[0][:100] if msg else provider
                    alerts.append(f"Crash Doctor: Application {'crash' if ev_id == 1000 else 'hang'} ({ev_id}): {first_line}")
        except Exception as e:
            logger.debug(f"Event log check note: {e}")
        return alerts

    async def run_cycle(self) -> List[str]:
        notices: List[str] = []
        gp_msg = await self.check_game_autopilot()
        if gp_msg:
            notices.append(gp_msg)
        disk_msg = self.check_low_disk_auto_clean()
        if disk_msg:
            notices.append(disk_msg)
        notices.extend(self.check_windows_event_errors())
        return notices


remediation_engine = AutoRemediationEngine()
