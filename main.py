"""
J.A.R.V.I.S. 2.0 — Production Entrypoint & Unified Orchestrator
Connects Central Agent Kernel with Telegram Gateway and Voice Gateway.
"""
import os
import sys
import logging
import asyncio
import argparse
from pathlib import Path

# Configure paths and logging
Path("logs").mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("logs/jarvis.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("jarvis.main")

from jarvis.core.kernel import AgentKernel
from jarvis.gateways.cli_gw import run_cli_gateway
from jarvis.gateways.telegram_gw import TelegramGateway
from jarvis.gateways.voice_gw import set_voice_enabled, start_voice_gateway
from jarvis.gateways.tts import speak


async def main(with_cli: bool = False, no_voice: bool = False):
    if no_voice:
        set_voice_enabled(False)

    print("=" * 65)
    print("  J.A.R.V.I.S. 3.x — CHAT-FIRST AUTONOMOUS SYSTEM")
    print("  Primary Task Channels: Telegram + PC CLI | Voice: Secondary Read-Back")
    print("=" * 65)

    stop_event = asyncio.Event()

    # 1. Start C# Windows Sidecar (UI Automation, HUD, Tray, WASAPI) if compiled
    try:
        from jarvis.bridge.win_sidecar import ensure_sidecar_running, sidecar
        if ensure_sidecar_running():
            sidecar.update_hud(state="ONLINE", text="Standing by for your instruction, sir.")
    except Exception:
        pass

    # 2. Initialize Central Agent Kernel
    logger.info("Initializing J.A.R.V.I.S. 2.0 Central Agent Kernel...")
    kernel = AgentKernel(model_name="jarvis:latest")

    # 3. Initialize Telegram Gateway & Proactive Daemon
    telegram_gw = TelegramGateway(kernel)
    try:
        from jarvis.core.scheduler import scheduler_manager
        restored_jobs = scheduler_manager.load_persisted_jobs()
        if restored_jobs:
            logger.info(f"⏰ Restored {restored_jobs} persistent scheduled job(s).")
        from jarvis.core.event_watchers import proactive_daemon
        async def _on_watcher_alert(msg: str, _path):
            if telegram_gw.authorized_chat_id:
                await telegram_gw.send_message(f"👁️ {msg}")
        proactive_daemon.on_alert = _on_watcher_alert
    except Exception as e:
        logger.debug(f"Proactive daemon setup note: {e}")

    # 3b. Spoken Greeting in British Persona
    greeting_text = "Good evening, sir. All core systems are online and fully operational. Standing by for your command."
    print(f"\n[J.A.R.V.I.S.]: {greeting_text}\n")
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, speak, greeting_text)

    # 4. Concurrent execution of Chat-First Gateways, Voice Read-Back & Proactive Watchers
    from jarvis.core.event_watchers import proactive_daemon
    tasks = [
        asyncio.create_task(telegram_gw.start_polling(stop_event)),
        asyncio.create_task(start_voice_gateway(kernel, stop_event, on_plan_created=telegram_gw.send_plan_prompt)),
        asyncio.create_task(proactive_daemon.start(stop_event)),
    ]
    interactive_cli = with_cli or (sys.stdin is not None and sys.stdin.isatty())
    if interactive_cli:
        tasks.append(asyncio.create_task(run_cli_gateway(kernel, stop_event)))

    try:
        await asyncio.gather(*tasks)
    except (asyncio.CancelledError, KeyboardInterrupt):
        logger.info("Shutdown signal received.")
    finally:
        stop_event.set()
        for t in tasks:
            t.cancel()
        farewell = "Powering down systems now, sir. Have a pleasant evening."
        print(f"\n[J.A.R.V.I.S.]: {farewell}")
        await loop.run_in_executor(None, speak, farewell)
        print("=" * 65)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="J.A.R.V.I.S. 3.x Unified Orchestrator")
    parser.add_argument("--with-cli", action="store_true", help="Enable interactive PC CLI chat shell")
    parser.add_argument("--no-voice", "--chat-only", dest="no_voice", action="store_true", help="Pause voice microphone listener (Chat-only mode)")
    cli_args, _ = parser.parse_known_args()
    try:
        asyncio.run(main(with_cli=cli_args.with_cli, no_voice=cli_args.no_voice))
    except KeyboardInterrupt:
        print("\nShutdown complete.")
