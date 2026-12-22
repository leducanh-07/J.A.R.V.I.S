"""
Verification Suite for J.A.R.V.I.S. Cycle 2 — Local Bilingual STT, App Glossary & Push-to-Talk:
1. Whole-Word App Glossary Normalization (Vietnamese-English phonetic mishearings)
2. Dynamic Whisper initial_prompt generation from apps_cache.json
3. BilingualSTTEngine local faster-whisper mock + transparent Google bilingual fallback
4. Live C# .NET 9 Sidecar Push-to-Talk RPC (input.get_ptt_state)
5. /voice ptt | off | on | status transitions across voice_gw, telegram_gw & cli_gw
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.bridge.win_sidecar import ensure_sidecar_running, sidecar  # noqa: E402
from jarvis.gateways.cli_gw import handle_cli_command  # noqa: E402
from jarvis.gateways.telegram_gw import TelegramGateway  # noqa: E402
from jarvis.gateways.voice_gw import get_voice_mode, is_voice_enabled, set_voice_mode  # noqa: E402
from jarvis.perception.stt_engine import (  # noqa: E402
    BilingualSTTEngine,
    build_whisper_initial_prompt,
    normalize_stt_transcript,
)


def test_1_glossary_normalization():
    print("\n=== TEST 1: Whole-Word Vietnamese-English App Glossary Normalization ===")
    assert normalize_stt_transcript("mở sờ pót ti phai giúp tôi") == "mở Spotify giúp tôi"
    assert normalize_stt_transcript("mở en ti gra vi ti") == "mở Antigravity"
    assert normalize_stt_transcript("tắt tiếng đít cót") == "tắt tiếng Discord"
    assert normalize_stt_transcript("chơi gu thơ ring") == "chơi Wuthering Waves"
    assert normalize_stt_transcript("chơi cờ ô đê tối nay") == "chơi COD tối nay"
    assert normalize_stt_transcript("ja vít mở cơ rôm và za lô") == "Jarvis mở Chrome và Zalo"
    assert normalize_stt_transcript("mở vi ét cốt") == "mở VS Code"
    assert normalize_stt_transcript("hdtoday") == "hdtoday"
    print("[PASS] All phonetic app names normalized accurately with strict word boundaries.")


def test_2_dynamic_initial_prompt():
    print("\n=== TEST 2: Dynamic Whisper initial_prompt From apps_cache.json ===")
    prompt = build_whisper_initial_prompt(cache_path=ROOT / "apps_cache.json")
    assert "JARVIS" in prompt and "Spotify" in prompt and "Antigravity" in prompt
    assert len(prompt) < 1000
    print(f"[PASS] Built dynamic initial_prompt ({len(prompt)} chars).")


def test_3_stt_engine_local_and_fallback():
    print("\n=== TEST 3: BilingualSTTEngine Local Whisper & Google Fallback ===")
    eng = BilingualSTTEngine(cache_path=ROOT / "apps_cache.json")

    # 1. Local faster-whisper path (mocked model)
    fake_model = MagicMock()
    fake_model.transcribe.return_value = ([SimpleNamespace(text="mở sờ pót ti phai")], SimpleNamespace(language="vi"))
    eng._whisper_model = fake_model
    out_local = eng.transcribe_wav_bytes(b"RIFF....WAVE")
    assert out_local == "mở Spotify", f"Expected normalized local whisper output, got: {out_local}"

    # 2. Fallback to Google bilingual when local whisper unavailable
    eng._whisper_model = None
    eng._whisper_unavailable = True
    with patch.object(eng, "_transcribe_google_bilingual", return_value="tắt tiếng đít cót"):
        out_fb = eng.transcribe_wav_bytes(b"RIFF....WAVE")
        assert out_fb == "tắt tiếng Discord", f"Expected normalized fallback output, got: {out_fb}"
    print("[PASS] Local faster-whisper and Google bilingual fallback both normalize cleanly.")


def test_4_csharp_sidecar_ptt_rpc():
    print("\n=== TEST 4: Live C# .NET 9 Sidecar Push-to-Talk RPC ===")
    started = ensure_sidecar_running(hidden=True, timeout_sec=5.0)
    assert started and sidecar.is_alive(cache_ttl=0.0), "Sidecar not alive on Named Pipe."
    ptt = sidecar.get_ptt_state("ctrl+space")
    assert isinstance(ptt, dict) and isinstance(ptt.get("pressed"), bool) and ptt.get("hotkey") == "ctrl+space", f"Unexpected PTT RPC: {ptt}"
    ptt_f8 = sidecar.get_ptt_state("f8")
    assert isinstance(ptt_f8, dict) and ptt_f8.get("hotkey") == "f8"
    print(f"[PASS] Sidecar input.get_ptt_state live: {ptt}")


async def test_5_voice_ptt_mode_across_gateways():
    print("\n=== TEST 5: /voice ptt | off | on Across Telegram & PC CLI ===")
    mock_kernel = MagicMock()
    gw = TelegramGateway(mock_kernel)
    gw.token = "TEST"
    gw.api_url = "https://api.telegram.org/botTEST"
    gw.authorized_chat_id = "123"
    gw.send_message = AsyncMock(return_value=True)
    mock_http = MagicMock()

    try:
        await gw._handle_message(mock_http, {"chat": {"id": "123"}, "text": "/voice ptt"})
        assert get_voice_mode() == "ptt" and is_voice_enabled() is True

        r_off = await handle_cli_command(mock_kernel, "/voice off")
        assert r_off["mode"] == "off" and get_voice_mode() == "off" and is_voice_enabled() is False

        r_ptt = await handle_cli_command(mock_kernel, "/voice ptt")
        assert r_ptt["mode"] == "ptt" and get_voice_mode() == "ptt"

        r_on = await handle_cli_command(mock_kernel, "/voice on")
        assert r_on["mode"] == "on" and get_voice_mode() == "on"
    finally:
        set_voice_mode("on")
    print("[PASS] /voice ptt | off | on synchronized cleanly across Telegram and PC CLI.")


if __name__ == "__main__":
    test_1_glossary_normalization()
    test_2_dynamic_initial_prompt()
    test_3_stt_engine_local_and_fallback()
    test_4_csharp_sidecar_ptt_rpc()
    asyncio.run(test_5_voice_ptt_mode_across_gateways())
    print("\nALL CYCLE 2 STT GLOSSARY & PUSH-TO-TALK TESTS PASSED!")
