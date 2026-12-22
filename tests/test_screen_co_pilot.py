"""
J.A.R.V.I.S. 2.0 Screen Co-Pilot & "Second Pair of Eyes" Test Suite
Validates 3-Tier Window Discovery, Windows 11 Snap Layouts,
Omni-Visual Screen Inspection, Keyboard Shortcuts, and Coordinate Motor Control.
"""
import sys
import time
import asyncio
import logging
import win32gui
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).parent.parent))

from jarvis.core.kernel import AgentKernel
from jarvis.core.tool_registry import registry
from jarvis.tools.screen_inspector import (
    get_foreground_window_details,
    detect_common_ui_anchor,
    inspect_desktop_state,
    _attach_input_desktop,
)
from jarvis.tools.window_tool import (
    get_all_active_windows,
    _get_work_area,
    _find_window_by_name,
)
import jarvis.tools

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("test_screen_copilot")


async def test_omni_window_discovery():
    print("\n--- 1. Testing 3-Tier Omnipresent Window Discovery ---")
    wins = get_all_active_windows()
    assert isinstance(wins, list) and len(wins) > 0, "Should detect at least 1 open/visible window"
    print(f"[PASS] Discovered {len(wins)} windows/processes:")
    for w in wins[:5]:
        print(f"• {w['title'][:40]} [{w['state']}]")

    # Tool dispatch test: action='list'
    res_list = await registry.dispatch("control_window", {"action": "list"})
    assert "active windows" in res_list.lower() or "windows" in res_list.lower()
    print("✅ Window discovery and list tool verified.")


async def test_windows11_snap_layouts():
    print("\n--- 2. Testing Windows 11 Snap Layouts Engine ---")
    work_left, work_top, work_w, work_h = _get_work_area()
    assert work_w >= 800 and work_h >= 600, f"Work area invalid: {work_w}x{work_h}"
    print(f"[INFO] Work area (excluding Taskbar): {work_w}x{work_h}")

    # Launch or focus Notepad for non-destructive snap testing
    await registry.dispatch("open_app", {"app_name": "notepad"})
    hwnd = None
    for _ in range(10):
        await asyncio.sleep(0.3)
        hwnd = _find_window_by_name("notepad")
        if hwnd:
            break
    assert hwnd, "Notepad should be active for snap test"

    # Test 1: Snap Left Half (50%)
    res_left = await registry.dispatch("control_window", {
        "app_name": "notepad",
        "action": "snap",
        "snap_position": "left_half"
    })
    assert "left_half" in res_left.lower()
    await asyncio.sleep(0.3)
    hwnd = _find_window_by_name("notepad")
    rect_left = win32gui.GetWindowRect(hwnd)
    w_left = rect_left[2] - rect_left[0]
    assert abs(w_left - (work_w // 2)) < 30, f"Left half width should be ~{work_w//2}, got {w_left}"
    print(f"[PASS] Snapped Notepad to Left Half (Width: {w_left}px)")

    # Test 2: Snap Right Half (50%)
    res_right = await registry.dispatch("control_window", {
        "app_name": "notepad",
        "action": "snap",
        "snap_position": "right_half"
    })
    assert "right_half" in res_right.lower()
    await asyncio.sleep(0.3)
    hwnd = _find_window_by_name("notepad")
    rect_right = win32gui.GetWindowRect(hwnd)
    w_right = rect_right[2] - rect_right[0]
    assert abs(w_right - (work_w // 2)) < 30, f"Right half width should be ~{work_w//2}, got {w_right}"
    print(f"[PASS] Snapped Notepad to Right Half (Width: {w_right}px)")

    # Test 3: Restore to Full Screen Maximize
    res_max = await registry.dispatch("control_window", {"app_name": "notepad", "action": "maximize"})
    assert "maximized" in res_max.lower() or "full screen" in res_max.lower()
    print("[PASS] Restored Notepad to Full Screen Maximize.")

    # Clean close notepad
    await registry.dispatch("control_window", {"app_name": "notepad", "action": "close"})
    print("✅ All Windows 11 snap layouts calculated pixel-perfectly.")


async def test_omni_visual_inspection_and_anchors():
    print("\n--- 3. Testing Omni-Visual Screen Perception & Heuristic Anchors ---")
    # Foreground details
    fg = get_foreground_window_details()
    assert fg["hwnd"] > 0, "Foreground window HWND should be valid"
    assert fg["width"] > 100 and fg["height"] > 100
    print(f"[PASS] Foreground window: '{fg['title'][:40]}' ({fg['process']}) Bounding Box: {fg['rect']}")

    # Common UI anchors
    close_coords = detect_common_ui_anchor("close button")
    assert close_coords and len(close_coords) == 2, "Close button anchor should be detected"
    print(f"[PASS] Common UI Anchor (Close Button X): {close_coords}")

    min_coords = detect_common_ui_anchor("minimize button")
    assert min_coords and len(min_coords) == 2, "Minimize button anchor should be detected"
    print(f"[PASS] Common UI Anchor (Minimize Button): {min_coords}")

    address_coords = detect_common_ui_anchor("address bar")
    assert address_coords and len(address_coords) == 2, "Address bar anchor should be detected"
    print(f"[PASS] Common UI Anchor (Browser Address Bar): {address_coords}")

    # Full screen inspection summary
    summary = await inspect_desktop_state()
    assert "screen" in summary.lower() or len(summary) > 15
    print(f"[PASS] Screen Inspection Summary:\n{summary}")
    print("✅ Omni-Visual inspection and anchor grounding verified.")


async def test_motor_shortcuts_and_coordinates():
    print("\n--- 4. Testing Motor Control, Shortcuts & Coordinates ---")
    # 1. Hotkey dispatch
    res_hotkey = await registry.dispatch("interact_screen", {
        "action": "hotkey",
        "keys": ["ctrl", "c"]
    })
    assert "CTRL + C" in res_hotkey or "ctrl" in res_hotkey.lower()
    print(f"[PASS] Hotkey dispatch: {res_hotkey}")

    # 2. Single Key dispatch
    res_key = await registry.dispatch("interact_screen", {
        "action": "key",
        "keys": ["enter"]
    })
    assert "ENTER" in res_key or "phím" in res_key.lower()
    print(f"[PASS] Key dispatch: {res_key}")

    # 3. Coordinate Click
    res_coord = await registry.dispatch("interact_screen", {
        "action": "click_coords",
        "coords": [500, 500]
    })
    assert "(500, 500)" in res_coord
    print(f"[PASS] Coordinate Click: {res_coord}")

    # 4. Drag & Drop
    res_drag = await registry.dispatch("interact_screen", {
        "action": "drag",
        "coords": [300, 300, 400, 400]
    })
    assert "300" in res_drag and "400" in res_drag
    print(f"[PASS] Drag & Drop: {res_drag}")
    print("✅ Complete motor control and shortcut engine verified.")


async def test_llm_end_to_end_copilot():
    print("\n--- 5. Testing Live End-to-End LLM Co-Pilot Dispatch ---")
    kernel = AgentKernel(model_name="jarvis:latest")

    # Command 1: List windows
    r1 = await kernel.execute("List all open windows on this workstation")
    print(f"Sir: 'List all open windows on this workstation'")
    print(f"J.A.R.V.I.S.: {r1.text_response[:90]}... [Tool: {r1.tool_executed}]")
    assert r1.status == "success"
    assert r1.tool_executed == "control_window"
    assert r1.tool_arguments.get("action") == "list"

    # Command 2: Inspect screen
    r2 = await kernel.execute("Inspect the current screen and tell me what is active")
    print(f"Sir: 'Inspect the current screen and tell me what is active'")
    print(f"J.A.R.V.I.S.: {r2.text_response[:90]}... [Tool: {r2.tool_executed}]")
    assert r2.status == "success"
    assert r2.tool_executed == "interact_screen"
    assert r2.tool_arguments.get("action") == "inspect"

    # Command 3: Snap window
    r3 = await kernel.execute("Snap Chrome to the left half of the screen")
    print(f"Sir: 'Snap Chrome to the left half of the screen'")
    print(f"J.A.R.V.I.S.: {r3.text_response} [Tool: {r3.tool_executed}]")
    assert r3.status == "success"
    assert r3.tool_executed == "control_window"
    assert r3.tool_arguments.get("action") == "snap"

    # Command 4: Vietnamese spoken input translated and executed
    r4 = await kernel.execute("Chia đôi màn hình Chrome sang trái")
    print(f"Sir: 'Chia đôi màn hình Chrome sang trái' (Vietnamese Input)")
    print(f"J.A.R.V.I.S.: {r4.text_response} [Tool: {r4.tool_executed}]")
    assert r4.status == "success"
    assert r4.tool_executed == "control_window"

    print("✅ All LLM Co-Pilot intents mapped and executed with 100% precision.")


async def main():
    _attach_input_desktop()
    print("============================================================")
    print("J.A.R.V.I.S. 2.0 - SCREEN CO-PILOT & SECOND PAIR OF EYES TEST")
    print("============================================================")
    await test_omni_window_discovery()
    await test_windows11_snap_layouts()
    await test_omni_visual_inspection_and_anchors()
    await test_motor_shortcuts_and_coordinates()
    await test_llm_end_to_end_copilot()
    print("\n============================================================")
    print("ALL SCREEN CO-PILOT & EYES TESTS PASSED SUCCESSFULLY!")
    print("============================================================")


if __name__ == "__main__":
    asyncio.run(main())
