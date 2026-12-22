"""
J.A.R.V.I.S. 3.0 Priority Compute & LLM Resource Arbiter
Prevents background extraction, coding, or automation tasks (P2/P3) from stalling
interactive user conversations (P1) on single-GPU 6 GB VRAM workstations.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from queue import PriorityQueue
from typing import Any, Callable, Optional

import httpx
import ollama

logger = logging.getLogger("jarvis.core.compute_scheduler")

PRIORITY_INTERACTIVE = 1
PRIORITY_TASK_STEP = 2
PRIORITY_BACKGROUND = 3


@dataclass(order=True)
class _ScheduledLlmCall:
    priority: int
    seq: int
    fn: Callable[[], Any] = field(compare=False)
    future: Any = field(compare=False)


class PriorityLLMExecutor:
    """
    Serializes Ollama GPU calls through a strict min-heap priority worker so interactive
    P1 requests jump ahead of queued P2 task-planning and P3 memory/watcher background jobs.
    """

    def __init__(self):
        self._queue: PriorityQueue[Optional[_ScheduledLlmCall]] = PriorityQueue()
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._worker: Optional[threading.Thread] = None
        self._started = False
        self._start_lock = threading.Lock()
        self._active_priority: Optional[int] = None

    def _ensure_worker(self) -> None:
        with self._start_lock:
            if self._started and self._worker and self._worker.is_alive():
                return
            self._started = True
            self._worker = threading.Thread(target=self._run_loop, name="jarvis_llm_arbiter", daemon=True)
            self._worker.start()

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break
            self._active_priority = item.priority
            try:
                res = item.fn()
                if not item.future.done():
                    item.future.set_result(res)
            except BaseException as exc:
                if not item.future.done():
                    item.future.set_exception(exc)
            finally:
                self._active_priority = None
                self._queue.task_done()

    def submit_sync(self, fn: Callable[[], Any], priority: int = PRIORITY_INTERACTIVE) -> Future:
        self._ensure_worker()
        fut: Future = Future()
        with self._seq_lock:
            self._seq += 1
            seq = self._seq
        self._queue.put(_ScheduledLlmCall(priority=priority, seq=seq, fn=fn, future=fut))
        return fut

    def run_sync(self, fn: Callable[[], Any], priority: int = PRIORITY_INTERACTIVE, timeout: float = 30.0) -> Any:
        return self.submit_sync(fn, priority=priority).result(timeout=timeout)

    async def run_async(self, fn: Callable[[], Any], priority: int = PRIORITY_INTERACTIVE) -> Any:
        loop = asyncio.get_running_loop()
        fut = self.submit_sync(fn, priority=priority)
        return await asyncio.wrap_future(fut, loop=loop)

    def stats(self) -> dict[str, Any]:
        return {
            "queued_calls": self._queue.qsize(),
            "active_priority": self._active_priority,
            "worker_alive": bool(self._worker and self._worker.is_alive()),
        }


llm_arbiter = PriorityLLMExecutor()
