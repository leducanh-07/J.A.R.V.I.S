r"""
J.A.R.V.I.S. 2.0 Windows C# Sidecar IPC Bridge
Thread-safe JSON-RPC 2.0 client over Windows Named Pipe (\\.\pipe\jarvis_ipc).
Provides instant fallback to pure Python if the C# sidecar is not running.
"""
import os
import json
import time
import uuid
import base64
import logging
import threading
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import win32file
    import win32pipe
    import pywintypes
    HAS_WIN32_PIPE = True
except ImportError:
    HAS_WIN32_PIPE = False

logger = logging.getLogger("jarvis.bridge.sidecar")

PIPE_PATH = r"\\.\pipe\jarvis_ipc"
AGENT_EXE_CANDIDATES = [
    Path("native/Jarvis.WindowsAgent/bin/Release/net9.0-windows/Jarvis.WindowsAgent.exe"),
    Path("native/Jarvis.WindowsAgent/bin/Debug/net9.0-windows/Jarvis.WindowsAgent.exe"),
]


class WindowsSidecarClient:
    """Thread-safe Named Pipe RPC client for Jarvis.WindowsAgent (.NET 9)."""

    def __init__(self, pipe_path: str = PIPE_PATH):
        self.pipe_path = pipe_path
        self._lock = threading.Lock()
        self._handle = None
        self._last_ping_ok = False
        self._last_ping_ts = 0.0

    def _close_handle(self):
        if self._handle is not None:
            try:
                win32file.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None

    def _ensure_connected(self, wait_ms: int = 120) -> bool:
        if not HAS_WIN32_PIPE:
            return False
        if self._handle is not None:
            return True
        try:
            win32pipe.WaitNamedPipe(self.pipe_path, wait_ms)
            self._handle = win32file.CreateFile(
                self.pipe_path,
                win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                0,
                None,
                win32file.OPEN_EXISTING,
                0,
                None,
            )
            return True
        except Exception:
            self._handle = None
            return False

    def call(self, method: str, params: Optional[Dict[str, Any]] = None, auto_start: bool = False) -> Optional[Any]:
        """Executes a synchronous JSON-RPC call against the C# sidecar. Returns None on unavailability."""
        if not HAS_WIN32_PIPE:
            return None

        if auto_start and not self.is_alive():
            ensure_sidecar_running()

        payload = json.dumps(
            {"id": uuid.uuid4().hex[:8], "method": method, "params": params or {}},
            ensure_ascii=False,
        ).encode("utf-8") + b"\n"

        with self._lock:
            for attempt in range(2):
                if not self._ensure_connected():
                    return None
                try:
                    win32file.WriteFile(self._handle, payload)
                    buf = bytearray()
                    while True:
                        _, chunk = win32file.ReadFile(self._handle, 4096)
                        buf.extend(chunk)
                        if b"\n" in buf or len(chunk) == 0:
                            break
                    line = bytes(buf).split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
                    if not line:
                        self._close_handle()
                        continue
                    resp = json.loads(line)
                    if resp.get("ok"):
                        self._last_ping_ok = True
                        self._last_ping_ts = time.monotonic()
                        return resp.get("result")
                    logger.debug(f"Sidecar RPC '{method}' error: {resp.get('error')}")
                    return None
                except Exception as e:
                    logger.debug(f"Sidecar pipe reconnect ({attempt}): {e}")
                    self._close_handle()
            return None

    def is_alive(self, cache_ttl: float = 2.0) -> bool:
        now = time.monotonic()
        if self._last_ping_ok and (now - self._last_ping_ts) < cache_ttl:
            return True
        res = self.call("ping")
        ok = isinstance(res, dict) and bool(res.get("pong"))
        self._last_ping_ok = ok
        self._last_ping_ts = now
        return ok

    # ------------------------------------------------------------------
    # Typed High-Level Bridge Helpers
    # ------------------------------------------------------------------
    def list_windows(self) -> Optional[List[Dict[str, Any]]]:
        res = self.call("window.list")
        return res if isinstance(res, list) else None

    def focus_window(self, app_name: str, maximize: bool = False) -> Optional[bool]:
        res = self.call("window.focus", {"app_name": app_name, "maximize": maximize})
        return bool(res) if res is not None else None

    def snap_window(self, app_name: str, position: str) -> Optional[bool]:
        res = self.call("window.snap", {"app_name": app_name, "position": position})
        return bool(res) if res is not None else None

    def list_spotify_library(self) -> Optional[List[Dict[str, Any]]]:
        res = self.call("uia.list_spotify_library")
        return res if isinstance(res, list) and len(res) > 0 else None

    def find_ui_element(self, query: str, app_name: str = "") -> Optional[Dict[str, Any]]:
        res = self.call("uia.find_element", {"query": query, "app_name": app_name})
        return res if isinstance(res, dict) and "x" in res and "y" in res else None

    def click_ui_element(self, query: str, app_name: str = "", clicks: int = 1) -> Optional[Dict[str, Any]]:
        res = self.call("uia.click_element", {"query": query, "app_name": app_name, "clicks": clicks})
        return res if isinstance(res, dict) and res.get("found") else None

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> bool:
        return bool(self.call("input.click", {"x": int(x), "y": int(y), "button": button, "clicks": int(clicks)}))

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> bool:
        return bool(self.call("input.drag", {"x1": int(x1), "y1": int(y1), "x2": int(x2), "y2": int(y2)}))

    def scroll(self, delta: int = -360) -> bool:
        return bool(self.call("input.scroll", {"delta": int(delta)}))

    def type_text(self, text: str) -> bool:
        return bool(self.call("input.type", {"text": text}))

    def send_hotkey(self, keys: List[str]) -> bool:
        return bool(self.call("input.hotkey", {"keys": keys}))

    def get_ptt_state(self, hotkey: str = "ctrl+space") -> Optional[Dict[str, Any]]:
        res = self.call("input.get_ptt_state", {"hotkey": hotkey})
        return res if isinstance(res, dict) else None

    def update_hud(
        self,
        state: Optional[str] = None,
        text: Optional[str] = None,
        append: bool = False,
        visible: bool = True,
        progress_pct: int = -1,
        tasks_summary: Optional[str] = None,
    ) -> bool:
        if not self.is_alive(cache_ttl=3.0):
            return False
        params: Dict[str, Any] = {"append": append, "visible": visible, "progress_pct": int(progress_pct)}
        if state is not None:
            params["state"] = state
        if text is not None:
            params["text"] = text
        if tasks_summary is not None:
            params["tasks_summary"] = tasks_summary
        return bool(self.call("hud.set_state", params))

    def launch_chrome_cdp(self, profile_dir: str = "data\\chrome_profile", port: int = 9222) -> bool:
        res = self.call("window.launch_chrome_cdp", {"profile_dir": profile_dir, "port": int(port)})
        return bool(res) if res is not None else False

    def select_file_dialog(self, file_path: str) -> bool:
        res = self.call("dialog.select_file", {"file_path": str(Path(file_path).resolve())})
        return bool(res) if res is not None else False

    def play_audio_to_device(self, audio_path: str, device_hint: str = "cable input") -> bool:
        res = self.call("audio.play_device", {"path": str(Path(audio_path).resolve()), "device_hint": device_hint})
        return bool(res) if res is not None else False

    def list_audio_sessions(self) -> Optional[List[Dict[str, Any]]]:
        res = self.call("audio.list_sessions")
        return res if isinstance(res, list) else None

    def set_app_volume(
        self,
        app: str,
        level: Optional[float] = None,
        mute: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        params: Dict[str, Any] = {"app": app}
        if level is not None:
            params["level"] = float(level)
        if mute is not None:
            params["mute"] = bool(mute)
        res = self.call("audio.set_app_volume", params)
        return res if isinstance(res, dict) else None

    def check_hung_windows(self) -> Optional[List[Dict[str, Any]]]:
        res = self.call("process.check_hung")
        return res if isinstance(res, list) else None

    def purge_standby_memory(self) -> Optional[Dict[str, Any]]:
        res = self.call("memory.purge_standby")
        return res if isinstance(res, dict) else None

    def capture_speech_once(
        self,
        loopback: bool = False,
        max_wait_ms: int = 6000,
        max_phrase_ms: int = 10000,
    ) -> Optional[bytes]:
        res = self.call(
            "audio.capture_once",
            {"loopback": loopback, "max_wait_ms": max_wait_ms, "max_phrase_ms": max_phrase_ms},
        )
        if isinstance(res, dict) and res.get("has_speech") and res.get("wav_base64"):
            try:
                return base64.b64decode(res["wav_base64"])
            except Exception:
                return None
        if isinstance(res, dict) and not res.get("has_speech"):
            return b""
        return None


sidecar = WindowsSidecarClient()


def ensure_sidecar_running(hidden: bool = False, timeout_sec: float = 3.5) -> bool:
    """Starts Jarvis.WindowsAgent.exe cleanly if compiled and not already listening."""
    if sidecar.is_alive(cache_ttl=1.0):
        return True

    exe_path = next((p for p in AGENT_EXE_CANDIDATES if p.is_file()), None)
    if not exe_path:
        return False

    try:
        args = [str(exe_path.resolve())]
        if hidden:
            args.append("--hidden")
        env = os.environ.copy()
        local_dotnet = Path(os.getenv("LOCALAPPDATA", "")) / "Microsoft" / "dotnet"
        if local_dotnet.exists():
            env["DOTNET_ROOT"] = str(local_dotnet)
        subprocess.Popen(
            args,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.DETACHED_PROCESS if hasattr(subprocess, "DETACHED_PROCESS") else 0,
        )
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            time.sleep(0.25)
            if sidecar.is_alive(cache_ttl=0.0):
                logger.info("🔌 Connected to C# Windows Sidecar (Jarvis.WindowsAgent).")
                return True
    except Exception as e:
        logger.debug(f"Could not start C# Windows Sidecar: {e}")
    return False
