"""
J.A.R.V.I.S. 2.0 Voice Gateway
Uses native C# NAudio WASAPI + VAD capture when sidecar is online (zero subprocess spawn lag),
with automatic isolated Python STT fallback, concurrent vi-VN/en-US recognition, and pipelined British TTS.
"""
import io
import re
import sys
import time
import json
import asyncio
import logging
import subprocess
import concurrent.futures
from typing import Awaitable, Callable, Optional

from jarvis.core.kernel import AgentKernel, AgentResult
from jarvis.core.plan_gate import PendingPlan, plan_gate
from jarvis.perception.stt_engine import normalize_stt_transcript, stt_engine
from jarvis.gateways.tts import SpeechPipeline, stop_active_speech
from jarvis.bridge.win_sidecar import sidecar

logger = logging.getLogger("jarvis.gateways.voice")

_voice_mode = "on"  # "on" | "off" | "ptt"
_ptt_hotkey = "ctrl+space"


def get_voice_mode() -> str:
    return _voice_mode


def set_voice_mode(mode: str) -> str:
    global _voice_mode
    norm = (mode or "on").strip().lower()
    if norm in {"on", "off", "ptt"}:
        _voice_mode = norm
    return _voice_mode


def get_ptt_hotkey() -> str:
    return _ptt_hotkey


def set_ptt_hotkey(hotkey: str) -> str:
    global _ptt_hotkey
    _ptt_hotkey = (hotkey or "ctrl+space").strip().lower()
    return _ptt_hotkey


def is_voice_enabled() -> bool:
    return _voice_mode != "off"


def set_voice_enabled(enabled: bool) -> bool:
    set_voice_mode("on" if enabled else "off")
    return is_voice_enabled()

VI_PATTERN = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.IGNORECASE)
VI_KEYWORDS = [
    "mở", "bật", "tắt", "đóng", "bài", "hát", "ca sĩ", "thư viện", "danh sách", "playlist", "phát", "nhạc",
    "màn hình", "chơi", "bất kì", "bất kỳ", "của", "trên", "trong", "ở", "hộ", "giúp", "cho", "xem", "coi", "thấy", "nhìn",
    "hieuthuhai", "mono", "sơn tùng", "son tung", "mtp", "m-tp", "đen vâu", "den vau", "vũ", "phan mạnh quỳnh", "jack", "đức phúc"
]

STT_SCRIPT = r"""
import sys, json, re, concurrent.futures
try:
    import speech_recognition as sr
    r = sr.Recognizer()
    r.energy_threshold = 300
    with sr.Microphone() as source:
        r.adjust_for_ambient_noise(source, duration=0.6)
        audio = r.listen(source, timeout=4, phrase_time_limit=10)
        res_vi, res_en = None, None
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f_vi = ex.submit(r.recognize_google, audio, language="vi-VN")
            f_en = ex.submit(r.recognize_google, audio, language="en-US")
            try: res_vi = f_vi.result(timeout=6.0)
            except Exception: pass
            try: res_en = f_en.result(timeout=6.0)
            except Exception: pass
        vi_pattern = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.IGNORECASE)
        vi_keywords = ["mở", "bật", "tắt", "đóng", "bài", "hát", "ca sĩ", "thư viện", "danh sách", "playlist", "phát", "nhạc", "màn hình", "chơi", "bất kì", "bất kỳ", "của", "trên", "hieuthuhai", "mono", "sơn tùng"]
        if res_vi and (vi_pattern.search(res_vi) or any(k in res_vi.lower() for k in vi_keywords)):
            text = res_vi
        elif res_en:
            text = res_en
        else:
            text = res_vi
        print(json.dumps({"success": bool(text), "text": text or "", "error": "unknown_speech"}))
except sr.WaitTimeoutError:
    print(json.dumps({"success": False, "error": "silence"}))
except Exception as e:
    print(json.dumps({"success": False, "error": str(e)}))
sys.exit(0)
"""


def _select_bilingual_transcript(res_vi: Optional[str], res_en: Optional[str]) -> Optional[str]:
    if res_vi and (VI_PATTERN.search(res_vi) or any(k in res_vi.lower() for k in VI_KEYWORDS)):
        return res_vi.strip()
    if res_en:
        return res_en.strip()
    return res_vi.strip() if res_vi else None


def _clean_spoken_command(raw_text: str) -> str:
    """Strips leading wake-words like 'Jarvis', 'Hey Jarvis', 'Okay Jarvis'."""
    lower = raw_text.lower().strip()
    prefixes = ["hey jarvis", "ok jarvis", "okay jarvis", "jarvis please", "jarvis"]
    for p in prefixes:
        if lower.startswith(p):
            cleaned = raw_text[len(p):].strip()
            cleaned = cleaned.lstrip(",:;! ")
            return cleaned if cleaned else raw_text
    return raw_text


def _transcribe_wav_bytes_bilingual(wav_bytes: bytes) -> Optional[str]:
    """Transcribes C# WASAPI WAV bytes via local faster-whisper (if available) or Google fallback + glossary normalization."""
    return stt_engine.transcribe_wav_bytes(wav_bytes)


def _capture_speech_subprocess(timeout: int = 15) -> Optional[str]:
    """Fallback STT in isolated Python subprocess when C# sidecar is unavailable."""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", STT_SCRIPT],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = proc.stdout.strip()
        if not out:
            return None
        data = json.loads(out)
        if data.get("success") and data.get("text"):
            return normalize_stt_transcript(data["text"].strip())
        if not data.get("success") and data.get("error") not in ["unknown_speech", "silence"]:
            logger.debug(f"Voice capture device notice: {data.get('error')}")
            time.sleep(1.0)
    except Exception:
        pass
    return None


def _capture_speech_once() -> Optional[str]:
    """Uses native C# WASAPI capture + VAD if online; falls back cleanly to Python subprocess."""
    if sidecar.is_alive():
        wav_bytes = sidecar.capture_speech_once(loopback=False, max_wait_ms=6000, max_phrase_ms=10000)
        if wav_bytes is not None:
            return _transcribe_wav_bytes_bilingual(wav_bytes) if wav_bytes else None
    return _capture_speech_subprocess(15)


async def process_voice_utterance(
    kernel: AgentKernel,
    text: str,
    on_plan_created: Optional[Callable[[PendingPlan], Awaitable[None]]] = None,
) -> AgentResult:
    """Executes simple voice commands directly; requires Telegram/voice confirmation for complex/long utterances."""
    loop = asyncio.get_running_loop()
    cleaned_cmd = _clean_spoken_command(text)
    cmd_low = cleaned_cmd.lower().strip().rstrip(".!?")

    # Quick voice confirmation/cancellation for a recent voice read-back prompt (within 60s)
    pending_voice = plan_gate.get_latest(channel="voice", max_age_sec=60.0)
    if pending_voice and cmd_low in {"confirm", "yes proceed", "yes", "proceed", "ok confirm", "xác nhận", "duyệt"}:
        plan_gate.pop_plan(pending_voice.plan_id)
        bypass_res = await kernel.execute(pending_voice.effective_input, channel="voice", bypass_plan_gate=True)
        pipeline = SpeechPipeline()
        if bypass_res.text_response:
            pipeline.enqueue(bypass_res.text_response)
            await loop.run_in_executor(None, lambda: pipeline.finish(timeout_sec=15.0))
        return bypass_res

    if pending_voice and cmd_low in {"cancel", "no", "stop", "abort", "hủy", "không"}:
        plan_gate.cancel_plan(pending_voice.plan_id)
        cancel_msg = "Cancelled the pending plan, sir."
        pipeline = SpeechPipeline()
        pipeline.enqueue(cancel_msg)
        await loop.run_in_executor(None, lambda: pipeline.finish(timeout_sec=8.0))
        return AgentResult(text_response=cancel_msg, status="cancelled")

    stop_active_speech()
    sidecar.update_hud(state="THINKING", text=f"Heard: \"{text}\"")
    pipeline = SpeechPipeline()
    spoken_sentences = 0
    hud_started = False

    def _on_status(st: str):
        sidecar.update_hud(state="SEARCHING", text=st)

    def _on_token(tok: str):
        nonlocal hud_started
        if not hud_started:
            hud_started = True
            sidecar.update_hud(state="SPEAKING", text=tok, append=False)
        else:
            sidecar.update_hud(text=tok, append=True)

    def _on_sentence(sentence: str):
        nonlocal spoken_sentences
        spoken_sentences += 1
        pipeline.enqueue(sentence)

    result = await kernel.execute(
        cleaned_cmd,
        channel="voice",
        on_token=_on_token,
        on_sentence=_on_sentence,
        on_status=_on_status,
    )

    if result.status == "awaiting_plan_approval" and result.pending_plan_id:
        plan = plan_gate.get_plan(result.pending_plan_id)
        if plan:
            plan.heard_transcript = text
        if plan and on_plan_created is not None:
            try:
                await on_plan_created(plan)
            except Exception as cb_err:
                logger.warning(f"Could not push voice plan prompt to Telegram: {cb_err}")
        readback_msg = (
            f"I heard: {text}. I have sent the proposed plan to Telegram for your confirmation, sir."
            if on_plan_created is not None
            else f"I heard: {text}. Say 'confirm' or reply on Telegram to execute the plan, sir."
        )
        sidecar.update_hud(state="AWAITING CONFIRM", text=f"Heard: {text}")
        print(f"[J.A.R.V.I.S.]: {readback_msg}\n{result.text_response}\n")
        pipeline.enqueue(readback_msg)
        await loop.run_in_executor(None, lambda: pipeline.finish(timeout_sec=15.0))
        sidecar.update_hud(state="ONLINE")
        return result

    print(f"[J.A.R.V.I.S.]: {result.text_response}\n")
    if not hud_started and result.text_response:
        sidecar.update_hud(state="SPEAKING", text=result.text_response)
    if result.text_response and spoken_sentences == 0:
        pipeline.enqueue(result.text_response)
    await loop.run_in_executor(None, lambda: pipeline.finish(timeout_sec=15.0))
    sidecar.update_hud(state="ONLINE")
    return result


async def start_voice_gateway(
    kernel: AgentKernel,
    stop_event: asyncio.Event,
    on_plan_created: Optional[Callable[[PendingPlan], Awaitable[None]]] = None,
):
    """Continuous async loop listening for spoken commands from Sir."""
    logger.info("🎙️ Voice Gateway active. Ready for instructions from Sir (English or Vietnamese)...")
    print("[J.A.R.V.I.S. is listening for your command, Sir...]")

    loop = asyncio.get_running_loop()
    bg_tasks: set[asyncio.Task] = set()

    while not stop_event.is_set():
        try:
            mode = get_voice_mode()
            if mode == "off":
                await asyncio.sleep(0.4)
                continue

            if mode == "ptt":
                ptt = sidecar.get_ptt_state(get_ptt_hotkey())
                if not ptt or not ptt.get("pressed"):
                    await asyncio.sleep(0.12)
                    continue

            sidecar.update_hud(state="LISTENING", text="Listening for your command, sir...")
            text = await loop.run_in_executor(None, _capture_speech_once)
            if not text:
                await asyncio.sleep(0.05)
                continue

            cleaned_cmd = _clean_spoken_command(text)
            logger.info(f"🎙️ Spoken Input: '{text}' (Parsed: '{cleaned_cmd}')")
            print(f"\n[Sir]: {text}")

            # Stop prior playback immediately (barge-in) and cancel active workflows if ordered
            stop_active_speech()
            if cleaned_cmd.lower().strip() in {"stop", "cancel", "abort", "dừng lại", "hủy", "dừng nhiệm vụ"}:
                from jarvis.core.task_engine import task_engine
                task_engine.cancel_all()
            turn_task = asyncio.create_task(process_voice_utterance(kernel, text, on_plan_created=on_plan_created))
            bg_tasks.add(turn_task)
            turn_task.add_done_callback(bg_tasks.discard)
            # Yield briefly so fast-path replies enqueue cleanly without self-capture echo
            await asyncio.sleep(0.25)

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Voice gateway loop error: {e}")
            await asyncio.sleep(1.0)

    logger.info("Voice Gateway terminated.")
