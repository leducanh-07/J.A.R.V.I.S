"""
J.A.R.V.I.S. 3.x Rikkei LMS E-Learning Tool Wrapper
Registers `run_rikkei_elearning` on the global ToolRegistry, dispatches non-blocking
background execution, and sends one concise Telegram summary upon completion/boundary stop.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from typing import Any, Dict, Optional

import httpx

from jarvis.browser.rikkei_lms_runner import RikkeiLMSRunner
from jarvis.browser.universal_lms_agent import UniversalLMSAgent
from jarvis.core.tool_registry import registry
from jarvis.schemas.lms import RikkeiELearningSchema, UniversalLMSSchema

logger = logging.getLogger("jarvis.tools.lms_tools")

_BACKGROUND_TASKS: set[asyncio.Task] = set()


async def _send_telegram_summary(text: str) -> None:
    """Sends a single final Telegram notification if bot credentials are configured."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            await client.post(url, json={"chat_id": chat_id, "text": text})
    except Exception as e:
        logger.debug(f"Telegram summary notification skipped: {e}")


def _format_completion_summary(task_id: str, res: Dict[str, Any]) -> str:
    if res.get("boundary"):
        return (
            f"Rikkei LMS [{task_id}] paused safely at {res['boundary']}. "
            f"Please complete verification in Chrome ({res.get('url', '')})."
        )
    if res.get("awaiting_confirmation"):
        return (
            f"Rikkei LMS [{task_id}] paused before quiz submission "
            f"({res.get('reason', 'confirmation')}, attempts_left={res.get('attempts_left', '?')})."
        )
    if res.get("cancelled"):
        return (
            f"Rikkei LMS [{task_id}] stopped via kill-switch "
            f"after {res.get('lessons_completed', 0)} lesson(s)."
        )
    if res.get("ok"):
        return (
            f"Rikkei LMS [{task_id}] finished {res.get('lessons_completed', 0)} lesson(s) successfully."
        )
    return f"Rikkei LMS [{task_id}] stopped with error: {res.get('error', 'unknown error')}."


async def run_rikkei_elearning_sync(
    params: RikkeiELearningSchema,
    runner: Optional[RikkeiLMSRunner] = None,
) -> Dict[str, Any]:
    """Direct async entrypoint for synchronous/unit testing of RikkeiLMSRunner."""
    active_runner = runner or RikkeiLMSRunner()
    return await active_runner.run(params=params)


@registry.register(name="run_rikkei_elearning", schema_cls=RikkeiELearningSchema)
async def handle_run_rikkei_elearning(params: RikkeiELearningSchema) -> str:
    """
    Launches autonomous Rikkei LMS E-Learning (Video -> Reading -> Quiz) in a non-blocking
    background task and returns the task_id immediately.
    """
    task_id = f"lms_{uuid.uuid4().hex[:8]}"
    runner = RikkeiLMSRunner()

    async def _bg_job() -> None:
        try:
            res = await runner.run(params=params, task_id=task_id)
            summary = _format_completion_summary(task_id, res)
            logger.info(f"Rikkei LMS [{task_id}] completed: {summary}")
        except Exception as exc:
            logger.exception(f"Background Rikkei LMS task {task_id} failed: {exc}")
            summary = f"Rikkei LMS [{task_id}] encountered an unexpected error: {exc}"
        try:
            print(f"\n[J.A.R.V.I.S.]: {summary}\n[Sir] > ", end="", flush=True)
        except Exception:
            pass
        await _send_telegram_summary(summary)

    task = asyncio.create_task(_bg_job(), name=f"rikkei_lms_{task_id}")
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

    target = params.lesson_url or f"{params.course_name} (Buổi {params.session_number or 'auto'})"
    return (
        f"Started Rikkei LMS E-Learning task [{task_id}] in the background for {target} "
        f"(max {params.max_lessons} lessons, speed {params.playback_speed}), sir."
    )


@registry.register(name="run_universal_lms", schema_cls=UniversalLMSSchema)
async def handle_run_universal_lms(params: UniversalLMSSchema) -> str:
    """
    Launches the Universal AXTree Cognitive LMS Agent (Rikkei LMS, PTTC1 Moodle, or any web LMS)
    in a non-blocking background task with live plain-language terminal & Telegram progress.
    """
    task_id = f"ulms_{uuid.uuid4().hex[:8]}"
    agent = UniversalLMSAgent()

    def _on_progress(msg: str) -> None:
        try:
            print(f"\n[J.A.R.V.I.S.]: {msg}\n[Sir] > ", end="", flush=True)
        except Exception:
            pass

    async def _bg_job() -> None:
        try:
            res = await agent.run(params=params, task_id=task_id, on_progress=_on_progress)
            if res.get("boundary"):
                summary = (
                    f"Universal LMS [{task_id}] paused safely at {res['boundary']}. "
                    f"Please complete verification in Chrome ({res.get('url', '')})."
                )
            elif res.get("cancelled"):
                summary = f"Universal LMS [{task_id}] stopped via kill-switch."
            elif res.get("ok"):
                summary = (
                    f"Universal LMS [{task_id}] ({res.get('platform', 'lms')}) completed "
                    f"{res.get('items_completed', 0)} item(s) in {res.get('actions_taken', 0)} actions."
                )
            else:
                summary = f"Universal LMS [{task_id}] stopped with error: {res.get('error', 'unknown error')}."
            logger.info(summary)
        except Exception as exc:
            logger.exception(f"Background Universal LMS task {task_id} failed: {exc}")
            summary = f"Universal LMS [{task_id}] encountered an unexpected error: {exc}"
        try:
            print(f"\n[J.A.R.V.I.S.]: {summary}\n[Sir] > ", end="", flush=True)
        except Exception:
            pass
        await _send_telegram_summary(summary)

    task = asyncio.create_task(_bg_job(), name=f"universal_lms_{task_id}")
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

    return (
        f"Started Universal AXTree LMS Agent [{task_id}] in the background for {params.url} "
        f"(max {params.max_items} items, speed {params.playback_speed}), sir."
    )
