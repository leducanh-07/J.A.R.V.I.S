"""
Phase 2 Verification Suite: Gateways & Persona Synthesis.
Tests British TTS generation, Telegram gateway screenshot capture, and multi-gateway convergence.
"""
import os
import sys
import asyncio
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis.core.kernel import AgentKernel
from jarvis.gateways.tts import synthesize_speech_file, clean_text_for_speech
from jarvis.gateways.telegram_gw import TelegramGateway, _capture_desktop_jpeg


async def test_tts_synthesis():
    print("\n--- Testing British Neural TTS (en-GB-RyanNeural) ---")
    test_text = "All systems operational, sir. Standing by."
    cleaned = clean_text_for_speech(test_text)
    assert cleaned == test_text

    out_file = Path("temp/test_speech.mp3")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    if out_file.exists():
        out_file.unlink()

    success = await synthesize_speech_file(test_text, str(out_file))
    assert success, "TTS synthesis failed"
    assert out_file.exists() and out_file.stat().st_size > 5000, "Generated audio file invalid or too small"
    print(f"[PASS] TTS generated {out_file.stat().st_size} bytes audio: {out_file.name}")
    out_file.unlink()


async def test_telegram_gateway_components():
    print("\n--- Testing Telegram Gateway Components ---")
    kernel = AgentKernel()
    gw = TelegramGateway(kernel)

    # Test screenshot capture
    jpeg = _capture_desktop_jpeg()
    assert len(jpeg) > 10000, "Screenshot capture too small or invalid"
    assert jpeg[:2] == b"\xff\xd8", "Header is not valid JPEG"
    print(f"[PASS] Screen Capture: {len(jpeg)} bytes JPEG verified.")

    # Test token loading
    print(f"[INFO] Telegram Gateway Token configured: {bool(gw.token)}")


async def test_gateway_convergence():
    print("\n--- Testing Gateway Convergence to Core Kernel ---")
    from jarvis.tools.volume_tool import _get_volume_endpoint
    vol = _get_volume_endpoint()
    original_scalar = vol.GetMasterVolumeLevelScalar()
    original_mute = vol.GetMute()

    kernel = AgentKernel()

    test_commands = [
        "Show system hardware specs",
        "Set master volume to 50 percent",
    ]

    try:
        for cmd in test_commands:
            res = await kernel.execute(cmd)
            assert res.status == "success", f"Failed on command: {cmd}"
            assert res.tool_executed is not None, f"Expected tool call on {cmd}"
            print(f"[PASS] Convergence on '{cmd}': Tool '{res.tool_executed}' => \"{res.text_response[:60]}...\"")
    finally:
        vol.SetMasterVolumeLevelScalar(original_scalar, None)
        vol.SetMute(original_mute, None)
        print(f"[RESTORED] Preserved Sir's audio level: {int(round(original_scalar * 100))}%")


async def main():
    print("=" * 60)
    print("J.A.R.V.I.S. 2.0 - PHASE 2 GATEWAY VERIFICATION")
    print("=" * 60)

    await test_tts_synthesis()
    await test_telegram_gateway_components()
    await test_gateway_convergence()

    print("\n" + "=" * 60)
    print("ALL PHASE 2 GATEWAY TESTS PASSED SUCCESSFULLY!")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
