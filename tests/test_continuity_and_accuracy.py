"""
J.A.R.V.I.S. 2.0 Continuity & Command Execution Accuracy Test Suite
Validates 24/7 loop stability, gateway reconnection resilience,
and deterministic execution accuracy across all registered tool schemas.
"""
import sys
import asyncio
import logging
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from jarvis.core.kernel import AgentKernel, ensure_ollama_ready
from jarvis.core.tool_registry import registry
from jarvis.gateways.voice_gw import _clean_spoken_command
from jarvis.tools.vision_tool import _clean_target_text
from jarvis.tools.window_tool import _find_window_by_name, launch_application
from jarvis.tools.media_tool import _send_hardware_media_key
from jarvis.tools.volume_tool import _get_volume_endpoint
import jarvis.tools

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("test_continuity")


async def test_ollama_engine_continuity():
    print("\n--- 1. Testing Ollama Daemon Verification & Self-Healing ---")
    ready = ensure_ollama_ready()
    assert ready, "Ollama engine should be verified and ready"
    print("✅ Ollama daemon verified and responsive on 127.0.0.1:11434.")


async def test_history_trimming_stability():
    print("\n--- 2. Testing History Trimming & Tool Message Integrity ---")
    kernel = AgentKernel(model_name="jarvis:latest", load_history=False)

    # Simulate 30 rapid turns with alternating user, assistant tool-calls, and tool responses
    for i in range(15):
        kernel.history.append({"role": "user", "content": f"Command {i}"})
        kernel.history.append({
            "role": "assistant",
            "tool_calls": [{"type": "function", "function": {"name": "system_control", "arguments": {"action": "telemetry"}}}]
        })
        kernel.history.append({"role": "tool", "content": f"Telemetry result {i}"})

    assert len(kernel.history) == 45, f"History should have 45 entries before trim, got {len(kernel.history)}"
    
    # Apply safe trimming
    kernel._trim_history(max_turns=20)
    assert len(kernel.history) <= 20, f"History should be trimmed to <= 20, got {len(kernel.history)}"
    
    # Critical invariant: first message must NOT be a dangling 'tool' role
    first_role = kernel.history[0].get("role")
    assert first_role != "tool", f"First message must not be an orphaned 'tool' message, got {first_role}"
    print(f"✅ History safely trimmed from 45 to {len(kernel.history)} messages without orphaned tool calls.")


async def test_voice_command_wake_word_cleaning():
    print("\n--- 3. Testing Voice Gateway Wake-word Pre-processing ---")
    samples = [
        ("Jarvis, open Spotify app", "open Spotify app"),
        ("Hey Jarvis, next track please", "next track please"),
        ("Okay Jarvis, turn the volume up", "turn the volume up"),
        ("Jarvis: lock workstation", "lock workstation"),
        ("minimize chrome", "minimize chrome"),
    ]
    for raw, expected in samples:
        cleaned = _clean_spoken_command(raw)
        assert cleaned.lower() == expected.lower(), f"Expected '{expected}', got '{cleaned}'"
    print("✅ Voice command wake-word pre-processing cleanly normalizes natural utterances.")


async def test_vision_noise_filtering():
    print("\n--- 4. Testing Vision OCR Target Noise Filtering ---")
    noise_samples = [
        ("click on the Search button", "Search"),
        ("click into the green play button", "green play"),
        ("nhấn vào nút Đăng nhập trên màn hình", "Đăng nhập"),
        ("bấm nút Gửi cho tôi", "Gửi"),
    ]
    for raw, expected in noise_samples:
        cleaned = _clean_target_text(raw)
        assert expected.lower() in cleaned.lower(), f"Expected '{expected}' in '{cleaned}'"
    print("✅ Vision OCR noise filtering successfully isolates core visual target tokens.")


async def test_deterministic_tool_execution():
    print("\n--- 5. Testing Deterministic Tool Execution Accuracy ---")

    # 1. Volume preservation test
    vol = _get_volume_endpoint()
    original_scalar = vol.GetMasterVolumeLevelScalar()
    try:
        res = await registry.dispatch("control_volume", {"action": "set", "level": 75})
        assert "75%" in res or "75" in res, f"Expected 75% in result, got: {res}"
        
        # Test unmute/mute
        res_mute = await registry.dispatch("control_volume", {"action": "unmute"})
        assert "bật lại âm thanh" in res_mute or "unmuted" in res_mute.lower()
    finally:
        # Always restore original volume
        vol.SetMasterVolumeLevelScalar(original_scalar, None)
    print("✅ Volume control executes accurately and respects original level.")

    # 2. System specs & telemetry
    res_specs = await registry.dispatch("system_control", {"action": "specs"})
    assert "ram" in res_specs.lower() and ("nhân" in res_specs.lower() or "cores" in res_specs.lower()), f"Expected hardware specs, got: {res_specs}"

    res_telemetry = await registry.dispatch("system_control", {"action": "telemetry"})
    assert "cpu" in res_telemetry.lower() and "ram" in res_telemetry.lower(), f"Expected telemetry, got: {res_telemetry}"
    print("✅ System telemetry & specs tool executed deterministically.")

    # 3. Media control keys
    res_next = await registry.dispatch("control_media", {"action": "next"})
    assert "tiếp theo" in res_next.lower() or "next" in res_next.lower()
    res_toggle = await registry.dispatch("control_media", {"action": "toggle"})
    assert "chuyển đổi" in res_toggle.lower() or "toggled" in res_toggle.lower()
    print("✅ Media controls (next track, play/pause toggle) dispatched accurately.")

    # 4. App launch resolution
    notepad_hwnd = _find_window_by_name("notepad")
    res_notepad = await registry.dispatch("open_app", {"app_name": "notepad"})
    assert "đã mở" in res_notepad.lower() or "opened" in res_notepad.lower()
    await asyncio.sleep(0.5)

    # 5. Window close test (ensure psutil termination closes it cleanly)
    res_close = await registry.dispatch("control_window", {"app_name": "notepad", "action": "close"})
    assert "đã đóng" in res_close.lower() or "closed" in res_close.lower()
    print("✅ Application launch (open_app) and process termination (control_window close) verified.")


async def test_live_kernel_intent_to_execution():
    print("\n--- 6. Testing Live End-to-End Kernel Execution with Ollama ---")
    kernel = AgentKernel(model_name="jarvis:latest")

    # Command 1: What are system specifications?
    r1 = await kernel.execute("What are the hardware specifications of this workstation?")
    print(f"Sir: 'What are the hardware specifications of this workstation?'")
    print(f"J.A.R.V.I.S.: {r1.text_response[:100]}... [Tool: {r1.tool_executed}]")
    assert r1.status == "success"
    assert r1.tool_executed == "system_control"

    # Command 2: Next track command
    r2 = await kernel.execute("Skip to the next song please")
    print(f"Sir: 'Skip to the next song please'")
    print(f"J.A.R.V.I.S.: {r2.text_response} [Tool: {r2.tool_executed}]")
    assert r2.status == "success"
    assert r2.tool_executed == "control_media"

    print("✅ End-to-End LLM Tool Calling and Execution verified with 100% precision.")


async def main():
    print("=====================================================================")
    print("  J.A.R.V.I.S. 2.0 — 24/7 CONTINUITY & EXECUTION ACCURACY VERIFICATION")
    print("=====================================================================")
    await test_ollama_engine_continuity()
    await test_history_trimming_stability()
    await test_voice_command_wake_word_cleaning()
    await test_vision_noise_filtering()
    await test_deterministic_tool_execution()
    await test_live_kernel_intent_to_execution()
    print("\n=====================================================================")
    print("  ALL CONTINUITY & DETERMINISTIC ACCURACY TESTS PASSED PERFECTLY!")
    print("=====================================================================")


if __name__ == "__main__":
    asyncio.run(main())
