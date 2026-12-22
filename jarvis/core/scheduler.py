"""
J.A.R.V.I.S. 3.0 Persistent Proactive Task Scheduler & Routine Daemon
Supports one-shot reminders and PostgreSQL/SQLite-persisted recurring cron/interval routines.
Broadcasts spoken neural announcements and Telegram alerts when timers fire.
"""
import asyncio
import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from jarvis.core.tool_registry import registry
from jarvis.gateways.tts import speak
from jarvis.schemas.schedule import ScheduleReminderSchema

logger = logging.getLogger("jarvis.core.scheduler")


class ReminderTask:
    def __init__(self, reminder_id: int, due_time: float, text: str, callback, recurring_minutes: int = 0):
        self.reminder_id = reminder_id
        self.due_time = due_time
        self.text = text
        self.callback = callback
        self.recurring_minutes = recurring_minutes
        self.task: Optional[asyncio.Task] = None

    async def run(self):
        try:
            while True:
                delay = max(0.0, self.due_time - time.time())
                await asyncio.sleep(delay)
                await self.callback(self.text, self.reminder_id, self.recurring_minutes)
                if self.recurring_minutes <= 0:
                    break
                self.due_time = time.time() + (self.recurring_minutes * 60)
        except asyncio.CancelledError:
            pass


class SchedulerManager:
    def __init__(self, sqlite_path: Path = Path("data/jarvis_memory.db")):
        self._reminders: Dict[int, ReminderTask] = {}
        self._counter = 1
        self.on_reminder_fired = None
        self.sqlite_path = sqlite_path
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_persistence()

    def _init_persistence(self) -> None:
        try:
            with sqlite3.connect(self.sqlite_path) as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS scheduled_jobs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        text TEXT NOT NULL,
                        due_time REAL NOT NULL,
                        recurring_minutes INTEGER NOT NULL DEFAULT 0,
                        enabled INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                conn.commit()
        except Exception as e:
            logger.debug(f"Scheduler SQLite init note: {e}")

    def _persist_job(self, due_time: float, text: str, recurring_minutes: int) -> int:
        try:
            with sqlite3.connect(self.sqlite_path) as conn:
                cur = conn.execute(
                    "INSERT INTO scheduled_jobs (text, due_time, recurring_minutes, enabled) VALUES (?, ?, ?, 1)",
                    (text, due_time, recurring_minutes),
                )
                conn.commit()
                return int(cur.lastrowid or self._counter)
        except Exception:
            rid = self._counter
            self._counter += 1
            return rid

    def _delete_persisted_job(self, job_id: int) -> None:
        try:
            with sqlite3.connect(self.sqlite_path) as conn:
                conn.execute("DELETE FROM scheduled_jobs WHERE id = ?", (job_id,))
                conn.commit()
        except Exception:
            pass

    def load_persisted_jobs(self) -> int:
        """Restores unexpired one-shot and recurring routines after daemon restart."""
        loaded = 0
        try:
            now = time.time()
            with sqlite3.connect(self.sqlite_path) as conn:
                rows = conn.execute(
                    "SELECT id, text, due_time, recurring_minutes FROM scheduled_jobs WHERE enabled = 1"
                ).fetchall()
            for r_id, text, due_time, rec_min in rows:
                if rec_min > 0 or due_time > now:
                    eff_due = due_time if due_time > now else now + (rec_min * 60)
                    self._spawn_task(r_id, eff_due, text, recurring_minutes=rec_min)
                    loaded += 1
                else:
                    self._delete_persisted_job(r_id)
        except Exception as e:
            logger.debug(f"Load persisted jobs note: {e}")
        return loaded

    def _spawn_task(self, reminder_id: int, due_time: float, text: str, recurring_minutes: int = 0) -> None:
        async def _trigger(msg: str, rid: int, rec_min: int):
            logger.info(f"⏰ REMINDER TRIGGERED: {msg}")
            announcement = f"Sir, scheduled reminder: {msg}."
            speak(announcement)
            if self.on_reminder_fired:
                try:
                    await self.on_reminder_fired(announcement)
                except Exception as e:
                    logger.debug(f"Reminder callback note: {e}")
            if rec_min <= 0:
                self._reminders.pop(rid, None)
                self._delete_persisted_job(rid)

        task_obj = ReminderTask(reminder_id, due_time, text, _trigger, recurring_minutes=recurring_minutes)
        try:
            loop = asyncio.get_running_loop()
            task_obj.task = loop.create_task(task_obj.run())
        except RuntimeError:
            pass
        self._reminders[reminder_id] = task_obj

    def add_reminder(self, minutes: int, text: str, recurring: bool = False) -> Dict[str, Any]:
        """Schedules and persists a one-shot or recurring reminder task."""
        due_time = time.time() + (minutes * 60)
        due_str = (datetime.now() + timedelta(minutes=minutes)).strftime("%H:%M:%S")
        rec_mins = minutes if recurring else 0
        reminder_id = self._persist_job(due_time, text, rec_mins)
        self._counter = max(self._counter, reminder_id + 1)
        self._spawn_task(reminder_id, due_time, text, recurring_minutes=rec_mins)

        return {
            "id": reminder_id,
            "due_str": due_str,
            "minutes": minutes,
            "text": text,
            "recurring": recurring,
        }

    def list_reminders(self) -> List[Dict[str, Any]]:
        """Lists active reminders."""
        active = []
        now = time.time()
        for r_id, r in self._reminders.items():
            rem_sec = max(0, int(r.due_time - now))
            rem_min = int(rem_sec / 60)
            active.append({"id": r_id, "text": r.text, "remaining_minutes": rem_min, "recurring": r.recurring_minutes > 0})
        return active

    def clear_all(self) -> int:
        """Cancels and unpersists all active reminders."""
        count = len(self._reminders)
        for r_id, r in list(self._reminders.items()):
            if r.task:
                r.task.cancel()
            self._delete_persisted_job(r_id)
        self._reminders.clear()
        return count


# Global scheduler singleton
scheduler_manager = SchedulerManager()


@registry.register(name="schedule_reminder", schema_cls=ScheduleReminderSchema)
async def handle_schedule_reminder(params: ScheduleReminderSchema) -> str:
    """Manages proactive reminders and timers for Sir."""
    action = params.action

    if action == "create":
        if not params.minutes or not params.reminder_text:
            return "Please provide duration in minutes and reminder text, sir."
        res = scheduler_manager.add_reminder(params.minutes, params.reminder_text)
        return f"Scheduled reminder in {res['minutes']} minutes (at {res['due_str']}): '{res['text']}', sir."

    elif action == "list":
        active = scheduler_manager.list_reminders()
        if not active:
            return "There are no pending reminders scheduled at this moment, sir."
        lines = ["Active scheduled reminders, sir:"]
        for a in active:
            lines.append(f"• #{a['id']}: '{a['text']}' (in approximately {a['remaining_minutes']} minutes)")
        return "\n".join(lines)

    elif action == "clear":
        cleared = scheduler_manager.clear_all()
        return f"Cancelled all {cleared} active reminders, sir."

    else:
        return f"Scheduler action '{action}' is unrecognized, sir."
