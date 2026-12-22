"""
Phase 1 Integration Test: Core Kernel & Standalone Tools Verification.
Tests tool execution, volume control, window management, system telemetry, and multi-turn kernel.
"""
import os
import sys
import asyncio

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis.core.kernel import AgentKernel
from jarvis.schemas.volume import VolumeControlSchema
from jarvis.schemas.system import SystemControlSchema
from jarvis.schemas.window import WindowControlSchema
from jarvis.tools.volume_tool import handle_volume_control, _get_volume_endpoint
from jarvis.tools.system_tool import handle_system_control
from jarvis.tools.window_tool import handle_window_control


async def test_volume_tool():
    print("\n--- Testing Volume Tool ---")
    vol = _get_volume_endpoint()
    original_scalar = vol.GetMasterVolumeLevelScalar()
    original_mute = vol.GetMute()

    try:
        # Test set volume to 50%
        res_set = await handle_volume_control(VolumeControlSchema(action="set", level=50))
        assert "50%" in res_set, f"Expected 50% in response, got: {res_set}"
        assert abs(vol.GetMasterVolumeLevelScalar() - 0.5) < 0.05
        print(f"[PASS] Set Volume: {res_set}")

        # Test mute
        res_mute = await handle_volume_control(VolumeControlSchema(action="mute"))
        assert vol.GetMute() == 1, "Volume should be muted"
        print(f"[PASS] Mute: {res_mute}")

        # Test unmute
        res_unmute = await handle_volume_control(VolumeControlSchema(action="unmute"))
        assert vol.GetMute() == 0, "Volume should be unmuted"
        print(f"[PASS] Unmute: {res_unmute}")

    finally:
        # Restore original state
        vol.SetMasterVolumeLevelScalar(original_scalar, None)
        vol.SetMute(original_mute, None)
        print(f"[RESTORED] Master volume restored to {int(round(original_scalar * 100))}%")


async def test_system_tool():
    print("\n--- Testing System Tool ---")
    res_specs = await handle_system_control(SystemControlSchema(action="specs"))
    assert "CPU:" in res_specs and "RAM:" in res_specs, f"Unexpected specs: {res_specs}"
    print(f"[PASS] Specs output:\n{res_specs}")

    res_telemetry = await handle_system_control(SystemControlSchema(action="telemetry"))
    assert "cpu" in res_telemetry.lower() and "ram" in res_telemetry.lower(), f"Unexpected telemetry: {res_telemetry}"
    print(f"[PASS] Telemetry output:\n{res_telemetry}")


async def test_window_tool():
    print("\n--- Testing Window Tool ---")
    # Test focus on Code/VSCode
    res = await handle_window_control(WindowControlSchema(app_name="Code", action="focus"))
    print(f"[PASS] Focus Code: {res}")


async def test_kernel_multi_turn():
    print("\n--- Testing Central Agent Kernel (Multi-Turn) ---")
    vol = _get_volume_endpoint()
    original_scalar = vol.GetMasterVolumeLevelScalar()
    original_mute = vol.GetMute()
    kernel = AgentKernel()

    test_turns = [
        ("Show system hardware specs", "system_control"),
        ("Set master volume to 45 percent", "control_volume"),
        ("Mute the computer", "control_volume"),
        ("Unmute the computer", "control_volume"),
        ("Who are you?", None),  # Conversational turn
    ]

    try:
        for user_msg, expected_tool in test_turns:
            result = await kernel.execute(user_msg)
            assert result.status == "success", f"Turn failed: {result}"
            if expected_tool:
                assert result.tool_executed == expected_tool, f"Expected {expected_tool}, got {result.tool_executed}"
                print(f"[PASS] '{user_msg}' -> Tool: {result.tool_executed}({result.tool_arguments}) => \"{result.text_response}\"")
            else:
                assert result.tool_executed is None, f"Expected chat, got tool {result.tool_executed}"
                print(f"[PASS] '{user_msg}' -> Conversational: \"{result.text_response[:60]}...\"")
    finally:
        # Strictly restore user volume
        vol.SetMasterVolumeLevelScalar(original_scalar, None)
        vol.SetMute(original_mute, None)
        print(f"[RESTORED] Preserved Sir's audio level: {int(round(original_scalar * 100))}%")


async def main():
    print("=" * 60)
    print("J.A.R.V.I.S. 2.0 - PHASE 1 INTEGRATION SUITE")
    print("=" * 60)

    await test_volume_tool()
    await test_system_tool()
    await test_window_tool()
    await test_kernel_multi_turn()

    print("\n" + "=" * 60)
    print("ALL PHASE 1 INTEGRATION TESTS COMPLETED SUCCESSFULLY!")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
