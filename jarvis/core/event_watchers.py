"""
J.A.R.V.I.S. 3.0 Proactive Background Event Watchers
Lightweight asyncio watchers for newly dropped user files (.xmind, .pdf, .docx, .xlsx)
and workstation health anomalies (GPU thermal / low C: disk space) with debounced alerts.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable, Dict, Iterable, List, Optional, Set

import psutil

logger = logging.getLogger("jarvis.core.watchers")

WATCHED_EXTENSIONS = {".xmind", ".pdf", ".docx", ".xlsx", ".zip"}


class FolderWatcher:
    """Detects newly arrived actionable files inside Downloads / data/uploads."""

    def __init__(self, directories: Optional[Iterable[Path]] = None):
        self.directories: List[Path] = list(
            directories or [Path("data/uploads"), Path.home() / "Downloads"]
        )
        self._seen: Set[str] = set()
        self._primed = False

    def prime(self) -> None:
        self._seen.clear()
        for d in self.directories:
            if d.is_dir():
                for f in d.iterdir():
                    if f.is_file() and f.suffix.lower() in WATCHED_EXTENSIONS:
                        self._seen.add(str(f.resolve()))
        self._primed = True

    def poll_new_files(self) -> List[Path]:
        if not self._primed:
            self.prime()
            return []
        new_files: List[Path] = []
        for d in self.directories:
            if not d.is_dir():
                continue
            for f in d.iterdir():
                if not f.is_file() or f.suffix.lower() not in WATCHED_EXTENSIONS:
                    continue
                resolved = str(f.resolve())
                if resolved not in self._seen:
                    self._seen.add(resolved)
                    new_files.append(f)
        return new_files


class HealthWatchdog:
    """Monitors workstation thermal & C: storage health with per-alert cooldown."""

    def __init__(self, min_disk_gb: float = 8.0, max_gpu_temp_c: float = 86.0, cooldown_sec: float = 1800.0):
        self.min_disk_gb = min_disk_gb
        self.max_gpu_temp_c = max_gpu_temp_c
        self.cooldown_sec = cooldown_sec
        self._last_alert_ts: Dict[str, float] = {}

    def _can_alert(self, key: str) -> bool:
        now = time.monotonic()
        last = self._last_alert_ts.get(key, 0.0)
        if now - last >= self.cooldown_sec:
            self._last_alert_ts[key] = now
            return True
        return False

    def check_once(self) -> List[str]:
        alerts: List[str] = []
        try:
            c_usage = psutil.disk_usage("C:\\")
            free_gb = c_usage.free / (1024 ** 3)
            if free_gb < self.min_disk_gb and self._can_alert("low_c_disk"):
                alerts.append(f"Low disk warning: Drive C: has only {free_gb:.1f} GB free space remaining, sir.")
        except Exception:
            pass

        try:
            from jarvis.tools.system_tool import _get_gpu_telemetry
            gpu = _get_gpu_telemetry()
            temp_c = float(gpu.get("temp_c", 0.0))
            if temp_c >= self.max_gpu_temp_c and self._can_alert("gpu_thermal"):
                alerts.append(f"Thermal notice: RTX 3050 GPU temperature reached {temp_c:.1f}°C, sir.")
        except Exception:
            pass
        return alerts


class ProactiveWatcherDaemon:
    """Runs FolderWatcher and HealthWatchdog periodically off the main interaction loop."""

    def __init__(
        self,
        folder_watcher: Optional[FolderWatcher] = None,
        health_watchdog: Optional[HealthWatchdog] = None,
    ):
        self.folder_watcher = folder_watcher or FolderWatcher()
        self.health_watchdog = health_watchdog or HealthWatchdog()
        self.on_alert: Optional[Callable[[str, Optional[Path]], Awaitable[None]]] = None

    async def start(self, stop_event: asyncio.Event, interval_sec: float = 12.0) -> None:
        self.folder_watcher.prime()
        while not stop_event.is_set():
            try:
                for new_f in self.folder_watcher.poll_new_files():
                    msg = f"Detected new file '{new_f.name}' in {new_f.parent.name}. Ready to parse or apply to Chrome workflow if needed, sir."
                    logger.info(f"👁️ FolderWatcher: {msg}")
                    if self.on_alert:
                        await self.on_alert(msg, new_f)

                for h_msg in self.health_watchdog.check_once():
                    logger.warning(f"🩺 HealthWatchdog: {h_msg}")
                    if self.on_alert:
                        await self.on_alert(h_msg, None)

                from jarvis.core.remediation_engine import remediation_engine
                for r_msg in await remediation_engine.run_cycle():
                    logger.info(f"🛠️ AutoRemediation: {r_msg}")
                    if self.on_alert:
                        await self.on_alert(r_msg, None)
            except Exception as e:
                logger.debug(f"Proactive watcher cycle note: {e}")

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_sec)
            except asyncio.TimeoutError:
                pass


proactive_daemon = ProactiveWatcherDaemon()
