"""
J.A.R.V.I.S. 2.0 Window Management & Application Launch Tool
Guarantees clean application launching, full-screen maximization (SW_MAXIMIZE),
minimization, focus, and termination of application windows.
"""
import os
import time
import json
import logging
import ctypes
import subprocess
import win32gui
import win32con
import win32service
from ctypes import wintypes
from pathlib import Path
from typing import Optional, List, Tuple, Dict, Any
import psutil

from jarvis.schemas.window import WindowControlSchema, BrowserSearchSchema
from jarvis.schemas.app import AppLaunchSchema
from jarvis.core.tool_registry import registry

logger = logging.getLogger("jarvis.tools.window")

APPS_CACHE_FILE = Path("apps_cache.json")


def _attach_input_desktop():
    """Attaches current thread to active input desktop."""
    try:
        user32 = ctypes.windll.user32
        hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
        if hdesk:
            user32.SetThreadDesktop(hdesk)
    except Exception:
        pass


def _get_work_area() -> Tuple[int, int, int, int]:
    """Retrieves work area (excluding Windows taskbar) as (left, top, width, height)."""
    _attach_input_desktop()
    try:
        user32 = ctypes.windll.user32
        rect = wintypes.RECT()
        user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
        return rect.left, rect.top, max(800, rect.right - rect.left), max(600, rect.bottom - rect.top)
    except Exception:
        return 0, 0, 1920, 1032


def _snap_window_to_layout(hwnd: int, position: str) -> bool:
    """Snaps a window pixel-perfectly into one of the 6 Windows 11 Snap Layouts."""
    _attach_input_desktop()
    if not hwnd or not win32gui.IsWindow(hwnd):
        logger.warning(f"Invalid window handle for snap: {hwnd}")
        return False

    X0, Y0, W, H = _get_work_area()
    pos = (position or "left_half").lower().strip()

    pos_map = {
        # Layout 1: 50 / 50 Split
        "left_half": (X0, Y0, W // 2, H),
        "right_half": (X0 + W // 2, Y0, W - W // 2, H),

        # Layout 2: 2/3 & 1/3 Split
        "left_two_thirds": (X0, Y0, int(W * 0.67), H),
        "right_one_third": (X0 + int(W * 0.67), Y0, W - int(W * 0.67), H),

        # Layout 3: 3 Columns
        "left_third": (X0, Y0, W // 3, H),
        "center_third": (X0 + W // 3, Y0, W // 3, H),
        "right_third": (X0 + 2 * (W // 3), Y0, W - 2 * (W // 3), H),

        # Layout 4: 4 Quadrants
        "top_left": (X0, Y0, W // 2, H // 2),
        "top_right": (X0 + W // 2, Y0, W - W // 2, H // 2),
        "bottom_left": (X0, Y0 + H // 2, W // 2, H - H // 2),
        "bottom_right": (X0 + W // 2, Y0 + H // 2, W - W // 2, H - H // 2),

        # Layout 5: Top / Bottom Split
        "top_half": (X0, Y0, W, H // 2),
        "bottom_half": (X0, Y0 + H // 2, W, H - H // 2),
    }

    target = pos_map.get(pos, pos_map["left_half"])
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.08)
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOP,
            target[0],
            target[1],
            target[2],
            target[3],
            win32con.SWP_SHOWWINDOW,
        )
        _focus_hwnd(hwnd)
        logger.info(f"📐 Snapped HWND {hwnd} to '{pos}': {target}")
        return True
    except Exception as e:
        logger.error(f"Failed to snap window: {e}")
        return False


def get_all_active_windows() -> List[Dict[str, Any]]:
    """Discovers all open, minimized, and background applications across the system."""
    _attach_input_desktop()
    windows: List[Dict[str, Any]] = []

    def _cb(hwnd, _):
        try:
            if win32gui.IsWindow(hwnd):
                title = win32gui.GetWindowText(hwnd).strip()
                if title and win32gui.IsWindowVisible(hwnd):
                    # Filter out system utility noise
                    if title not in ["Settings", "Nahimic", "NVIDIA GeForce Overlay", "Windows Input Experience"]:
                        is_min = bool(win32gui.IsIconic(hwnd))
                        state = "Minimized" if is_min else "Visible"
                        windows.append({"hwnd": hwnd, "title": title, "state": state})
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        try:
            hdesk = win32service.OpenInputDesktop(0, False, win32con.GENERIC_ALL)
            win32gui.EnumDesktopWindows(hdesk, _cb, None)
        except Exception:
            pass

    # Also detect notable tray/background apps
    tray_targets = ["spotify.exe", "discord.exe", "telegram.exe", "zalo.exe"]
    for proc in psutil.process_iter(["name"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            if any(t == pname for t in tray_targets):
                app_label = pname.replace(".exe", "").capitalize()
                if not any(app_label.lower() in w["title"].lower() for w in windows):
                    windows.append({"hwnd": 0, "title": app_label, "state": "Background / System Tray"})
        except Exception:
            continue

    return windows


def _find_window_by_name(app_name: str) -> Optional[int]:
    """Find the top-level visible window HWND matching the application name (by title or process name)."""
    _attach_input_desktop()
    app_lower = app_name.lower().strip()
    aliases = {
        "spotify": ["spotify"],
        "chrome": ["chrome", "google chrome"],
        "code": ["visual studio code", "vscode", "code", "antigravity"],
        "vs code": ["visual studio code", "vscode", "code", "antigravity"],
        "antigravity": ["antigravity", "antigravity ide", "code", "visual studio code"],
        "telegram": ["telegram"],
        "discord": ["discord"],
        "edge": ["msedge", "microsoft edge"],
        "notepad": ["notepad", "untitled", "không có tiêu đề"],
        "calculator": ["calculator", "calc"],
        "settings": ["settings"],
        "cmd": ["cmd", "command prompt"],
        "terminal": ["powershell", "windows terminal", "terminal"],
    }
    match_keywords = aliases.get(app_lower, [app_lower])

    windows: List[Tuple[int, str, str]] = []
    user32 = ctypes.windll.user32

    def _enum_cb(hwnd, _):
        try:
            if win32gui.IsWindow(hwnd) and win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd).strip()
                pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pname = ""
                if pid.value:
                    try:
                        pname = psutil.Process(pid.value).name().lower()
                    except Exception:
                        pass
                if title or pname:
                    windows.append((hwnd, title, pname))
        except Exception:
            pass
        return True

    try:
        hdesk = win32service.OpenInputDesktop(0, False, win32con.GENERIC_ALL)
        win32gui.EnumDesktopWindows(hdesk, _enum_cb, None)
    except Exception:
        try:
            win32gui.EnumWindows(_enum_cb, None)
        except Exception:
            pass

    # 1. First priority: match by window title
    for hwnd, title, pname in windows:
        title_lower = title.lower()
        if any(kw in title_lower for kw in match_keywords):
            rect = win32gui.GetWindowRect(hwnd)
            if (rect[2] - rect[0]) > 100 and (rect[3] - rect[1]) > 100:
                logger.info(f"Matched window by title '{title}' (HWND {hwnd}) for query '{app_name}'")
                return hwnd

    # 2. Second priority: match by process name (essential for Spotify playing songs, etc.)
    for hwnd, title, pname in windows:
        if any(kw in pname for kw in match_keywords):
            rect = win32gui.GetWindowRect(hwnd)
            if (rect[2] - rect[0]) > 200 and (rect[3] - rect[1]) > 200:
                logger.info(f"Matched window by process '{pname}' (title: '{title}', HWND {hwnd}) for query '{app_name}'")
                return hwnd

    return None


def launch_application(app_name: str) -> bool:
    """Launches an application by name via shell protocol or apps_cache.json."""
    clean_name = app_name.lower().strip()
    logger.info(f"Launching application: '{clean_name}'")

    # 1. Check well-known protocols/commands
    direct_cmds = {
        "spotify": "start spotify:",
        "chrome": "start chrome",
        "google chrome": "start chrome",
        "notepad": "start shell:AppsFolder\\Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
        "calc": "start shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
        "calculator": "start shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
        "code": "start code",
        "vscode": "start code",
        "visual studio code": "start code",
        "settings": "start ms-settings:",
        "cmd": "start cmd",
        "terminal": "start powershell",
        "edge": "start msedge",
        "discord": "start discord:",
    }

    if clean_name in direct_cmds:
        try:
            os.system(direct_cmds[clean_name])
            logger.info(f"Launched via direct command: {direct_cmds[clean_name]}")
            return True
        except Exception as e:
            logger.debug(f"Direct command launch failed: {e}")

    # 2. Search in apps_cache.json (191+ installed applications)
    if APPS_CACHE_FILE.exists():
        try:
            with open(APPS_CACHE_FILE, "r", encoding="utf-8") as f:
                apps = json.load(f)

            for name, launch_path in apps.items():
                if clean_name == name.lower() or clean_name in name.lower() or name.lower() in clean_name:
                    logger.info(f"Launching cached app '{name}': {launch_path}")
                    os.startfile(launch_path)
                    return True
        except Exception as e:
            logger.warning(f"Apps cache launch error: {e}")

    # 3. Fallback: try Windows start command
    try:
        os.system(f"start {clean_name}")
        return True
    except Exception:
        return False


def _focus_hwnd(hwnd: int) -> bool:
    """Safely brings window to front without changing its position or size."""
    _attach_input_desktop()
    try:
        user32 = ctypes.windll.user32
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW)
        win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW)
        user32.keybd_event(0x12, 0, 0, 0)
        win32gui.SetForegroundWindow(hwnd)
        user32.keybd_event(0x12, 0, 2, 0)
        return True
    except Exception:
        return False


def _maximize_and_focus_hwnd(hwnd: int) -> bool:
    """Safely brings window to front and maximizes it."""
    _attach_input_desktop()
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        return _focus_hwnd(hwnd)
    except Exception:
        return False


@registry.register(name="open_app", schema_cls=AppLaunchSchema)
async def handle_open_app(params: AppLaunchSchema) -> str:
    """Opens, launches, or brings any desktop application to the foreground."""
    app_name = params.app_name

    # Check if window is already open
    hwnd = _find_window_by_name(app_name)
    if hwnd:
        _maximize_and_focus_hwnd(hwnd)
        return f"Opened and maximized {app_name} for you, sir."

    # Launch application
    launched = launch_application(app_name)
    if not launched:
        return f"I was unable to locate or launch '{app_name}', sir."

    # Wait for window to spawn and maximize
    time.sleep(1.5)
    new_hwnd = _find_window_by_name(app_name)
    if new_hwnd:
        _maximize_and_focus_hwnd(new_hwnd)

    return f"Opened {app_name} for you, sir."


@registry.register(name="control_window", schema_cls=WindowControlSchema)
async def handle_window_control(params: WindowControlSchema) -> str:
    """Executes window management actions."""
    app_name = params.app_name
    action = params.action
    logger.info(f"Executing window action: {action} on '{app_name}'")

    # 0. List all open and background windows
    if action == "list":
        wins = get_all_active_windows()
        if not wins:
            return "No open or active application windows detected, sir."
        lines = ["Active windows and applications on your workstation, sir:"]
        for w in wins:
            lines.append(f"• {w['title']} — [{w['state']}]")
        return "\n".join(lines)

    # Special handling for CLOSE: terminate process directly to guarantee complete closure
    if action == "close":
        app_lower = app_name.lower().strip()
        aliases = {
            "spotify": ["spotify"],
            "chrome": ["chrome"],
            "google chrome": ["chrome"],
            "calculator": ["calculator", "calc"],
            "notepad": ["notepad"],
            "discord": ["discord"],
            "telegram": ["telegram"],
            "code": ["code"],
            "vscode": ["code"],
        }
        targets = aliases.get(app_lower, [app_lower])

        # 1. Close top-level window if visible
        hwnd = _find_window_by_name(app_name)
        if hwnd:
            try:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass

        # 2. Terminate matching processes using psutil
        killed_any = False
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if any(t in pname for t in targets):
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.0)
                    except psutil.TimeoutExpired:
                        proc.kill()
                    killed_any = True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if killed_any or hwnd:
            logger.info(f"Closed application: {app_name}")
            return f"Closed application {app_name}, sir."
        else:
            return f"Could not locate an active process for '{app_name}' to close, sir."

    # Handling for MAXIMIZE / FOCUS / MINIMIZE
    hwnd = _find_window_by_name(app_name)

    # If user wants to maximize/focus/snap/restore but window is not open, launch it automatically!
    if not hwnd and action in ["maximize", "focus", "snap", "restore"]:
        logger.info(f"Window '{app_name}' not active, launching application...")
        launch_application(app_name)
        time.sleep(1.5)
        hwnd = _find_window_by_name(app_name)

    if not hwnd:
        return f"Unable to locate window for '{app_name}', sir."

    try:
        user32 = ctypes.windll.user32
        if action == "snap":
            snap_pos = params.snap_position or "left_half"
            from jarvis.bridge.win_sidecar import sidecar
            snapped = sidecar.snap_window(app_name, snap_pos) if sidecar.is_alive() else None
            if not snapped:
                snapped = _snap_window_to_layout(hwnd, snap_pos)
            if snapped:
                return f"Snapped {app_name} into the {snap_pos} layout, sir."
            else:
                return f"Unable to snap window for {app_name}, sir."

        elif action == "restore":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            _maximize_and_focus_hwnd(hwnd)
            return f"Restored {app_name} to the active screen, sir."

        elif action == "maximize":
            _maximize_and_focus_hwnd(hwnd)
            return f"Maximized {app_name} to full screen, sir."

        elif action == "minimize":
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
            return f"Minimized {app_name}, sir."

        elif action == "focus":
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            try:
                user32.keybd_event(0x12, 0, 0, 0)
                win32gui.SetForegroundWindow(hwnd)
                user32.keybd_event(0x12, 0, 2, 0)
            except Exception:
                pass
            return f"Brought {app_name} to the foreground, sir."

        else:
            return f"Window action '{action}' is unrecognized for {app_name}, sir."

    except Exception as e:
        logger.error(f"Failed to control window {app_name}: {e}")
        return f"Encountered an issue controlling {app_name}: {str(e)}"


@registry.register(name="browser_search", schema_cls=BrowserSearchSchema)
async def handle_browser_search(params: BrowserSearchSchema) -> str:
    """Directly focuses/launches the desktop browser, targets its address/search bar (Ctrl+L), and types/submits."""
    query = (params.query or "").strip()
    browser = (params.browser or "chrome").strip()
    if not query:
        return "No query or address was provided for the browser, sir."

    hwnd = _find_window_by_name(browser)
    if not hwnd:
        logger.info(f"Browser '{browser}' not open, launching it now...")
        launch_application(browser)
        for _ in range(15):
            time.sleep(0.15)
            hwnd = _find_window_by_name(browser)
            if hwnd:
                break

    if not hwnd:
        return f"Unable to locate or launch {browser}, sir."

    _maximize_and_focus_hwnd(hwnd)
    time.sleep(0.08)

    import pyautogui
    import pyperclip
    from jarvis.bridge.win_sidecar import sidecar

    # Focus Chrome/Edge Omnibox (Ctrl+L) cleanly
    if not (sidecar.is_alive() and sidecar.send_hotkey(["ctrl", "l"])):
        pyautogui.hotkey("ctrl", "l")
    time.sleep(0.06)

    if not (sidecar.is_alive() and sidecar.type_text(query)):
        pyperclip.copy(query)
        time.sleep(0.04)
        pyautogui.hotkey("ctrl", "v")

    if params.submit:
        time.sleep(0.05)
        if not (sidecar.is_alive() and sidecar.send_hotkey(["enter"])):
            pyautogui.press("enter")
        return f"Opened {browser.title()} and searched for '{query}', sir."

    return f"Typed '{query}' into the {browser.title()} search bar, sir."
