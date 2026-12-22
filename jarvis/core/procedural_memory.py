"""
J.A.R.V.I.S. 2.0 Procedural Skill Memory (PostgreSQL 18 + SQLite fallback)
Stores learned UI interaction playbooks (adapters, selectors, commit keys, layout buttons)
so complex multi-step workflows are recalled deterministically on future runs.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("jarvis.core.procedural_memory")


class ProceduralMemoryManager:
    """Persists reusable UI & workflow playbooks keyed by domain/app and framework."""

    def __init__(self, sqlite_path: Path = Path("data/jarvis_memory.db")):
        self.sqlite_path = sqlite_path
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._use_pg = False
        self._pg_cfg = {
            "host": os.getenv("PG_HOST", "localhost"),
            "port": int(os.getenv("PG_PORT", "5432")),
            "dbname": os.getenv("PG_DB", "jarvis_db"),
            "user": os.getenv("PG_USER", "postgres"),
            "password": os.getenv("PG_PASSWORD", ""),
        }
        self._init_storage()

    def _get_pg_conn(self):
        import psycopg2
        return psycopg2.connect(**self._pg_cfg)

    def _init_storage(self) -> None:
        if self._pg_cfg["password"]:
            try:
                with self._get_pg_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute("""
                            CREATE TABLE IF NOT EXISTS procedural_skills (
                                id SERIAL PRIMARY KEY,
                                skill_name TEXT NOT NULL,
                                domain_or_app TEXT NOT NULL,
                                ui_framework TEXT NOT NULL DEFAULT 'standard',
                                playbook_json TEXT NOT NULL,
                                success_count INTEGER NOT NULL DEFAULT 1,
                                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                                UNIQUE(skill_name, domain_or_app)
                            );
                        """)
                    conn.commit()
                self._use_pg = True
            except Exception as e:
                logger.debug(f"Procedural memory PG init fallback to SQLite: {e}")

        if not self._use_pg:
            with sqlite3.connect(self.sqlite_path) as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS procedural_skills (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        skill_name TEXT NOT NULL,
                        domain_or_app TEXT NOT NULL,
                        ui_framework TEXT NOT NULL DEFAULT 'standard',
                        playbook_json TEXT NOT NULL,
                        success_count INTEGER NOT NULL DEFAULT 1,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(skill_name, domain_or_app)
                    )
                """)
                conn.commit()

        self.seed_default_playbooks()

    def seed_default_playbooks(self) -> None:
        """Idempotently seeds built-in verified UI playbooks (e.g. Rikkei LMS E-Learning)."""
        existing = self.find_skill("lms-student.rikkei.edu.vn", skill_name="rikkei_elearning_lesson")
        if existing is not None:
            return
        self.save_skill(
            skill_name="rikkei_elearning_lesson",
            domain_or_app="lms-student.rikkei.edu.vn",
            ui_framework="rikkei_lms_spa",
            playbook={
                "stages": ["Video", "Bài đọc", "Trắc nghiệm"],
                "video": {
                    "iframe_selector": "iframe[src*='youtube']",
                    "preferred_speed": "2x",
                    "poll_interval_sec": 18,
                    "popup_submit_text": "Nộp đáp án",
                    "anti_seek_forbidden": True,
                },
                "reading": {
                    "iframe_selector": "iframe[src*='reading-html']",
                    "scroll_unlock_threshold_pct": 90,
                    "human_scroll_step_sec": 2.4,
                    "min_scroll_steps_live": 10,
                    "simulation_auto_run_text": "Tự động chạy",
                    "expand_example_text": "Xem ví dụ",
                    "qa_heading": "CÂU HỎI KIỂM TRA BÀI ĐỌC",
                    "editor_selector": "[contenteditable='true']",
                    "next_btn_text": "Câu tiếp →",
                    "submit_btn_text": "Nộp bài đọc",
                    "resubmit_btn_text": "Nộp lại để chấm",
                    "pass_marker": "Đã đạt",
                },
                "quiz": {
                    "pass_threshold_pct": 100,
                    "min_attempts_stop_guard": 1,
                    "jump_btn_attr": "aria-label|title|innerText",
                    "next_question_btn_text": "Câu sau",
                    "submit_btn_text": "Nộp đáp án",
                    "result_dialog_selector": "[role='dialog']",
                    "complete_lesson_text": "Hoàn thành bài học",
                    "next_lesson_modal_text": "Qua màn!",
                    "next_lesson_btn_text": "Bài tiếp theo →",
                },
                "stage_advance_btn_text": "Hoàn thành chặng →",
                "excluded_sections_default": ["Mindmap", "Trong buổi học", "Sau buổi học"],
            },
        )

    def save_skill(
        self,
        skill_name: str,
        domain_or_app: str,
        ui_framework: str,
        playbook: Dict[str, Any],
    ) -> None:
        payload = json.dumps(playbook, ensure_ascii=False)
        if self._use_pg:
            try:
                with self._get_pg_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO procedural_skills (skill_name, domain_or_app, ui_framework, playbook_json, success_count, updated_at)
                            VALUES (%s, %s, %s, %s, 1, NOW())
                            ON CONFLICT (skill_name, domain_or_app)
                            DO UPDATE SET
                                ui_framework = EXCLUDED.ui_framework,
                                playbook_json = EXCLUDED.playbook_json,
                                success_count = procedural_skills.success_count + 1,
                                updated_at = NOW();
                            """,
                            (skill_name, domain_or_app.lower(), ui_framework, payload),
                        )
                    conn.commit()
                return
            except Exception as e:
                logger.debug(f"PG save_skill fallback: {e}")

        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute(
                """
                INSERT INTO procedural_skills (skill_name, domain_or_app, ui_framework, playbook_json, success_count, updated_at)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(skill_name, domain_or_app) DO UPDATE SET
                    ui_framework = excluded.ui_framework,
                    playbook_json = excluded.playbook_json,
                    success_count = procedural_skills.success_count + 1,
                    updated_at = excluded.updated_at
                """,
                (skill_name, domain_or_app.lower(), ui_framework, payload, datetime.now().isoformat()),
            )
            conn.commit()

    def find_skill(self, domain_or_app: str, skill_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
        domain_low = (domain_or_app or "").lower().strip()
        if not domain_low:
            return None

        if self._use_pg:
            try:
                with self._get_pg_conn() as conn:
                    with conn.cursor() as cur:
                        if skill_name:
                            cur.execute(
                                """
                                SELECT skill_name, ui_framework, playbook_json, success_count
                                FROM procedural_skills
                                WHERE domain_or_app = %s AND skill_name = %s
                                LIMIT 1
                                """,
                                (domain_low, skill_name),
                            )
                        else:
                            cur.execute(
                                """
                                SELECT skill_name, ui_framework, playbook_json, success_count
                                FROM procedural_skills
                                WHERE domain_or_app = %s
                                ORDER BY success_count DESC, updated_at DESC
                                LIMIT 1
                                """,
                                (domain_low,),
                            )
                        row = cur.fetchone()
                        if row:
                            return {
                                "skill_name": row[0],
                                "ui_framework": row[1],
                                "playbook": json.loads(row[2]),
                                "success_count": row[3],
                            }
            except Exception as e:
                logger.debug(f"PG find_skill note: {e}")

        with sqlite3.connect(self.sqlite_path) as conn:
            if skill_name:
                row = conn.execute(
                    "SELECT skill_name, ui_framework, playbook_json, success_count FROM procedural_skills WHERE domain_or_app = ? AND skill_name = ? LIMIT 1",
                    (domain_low, skill_name),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT skill_name, ui_framework, playbook_json, success_count FROM procedural_skills WHERE domain_or_app = ? ORDER BY success_count DESC, updated_at DESC LIMIT 1",
                    (domain_low,),
                ).fetchone()
            if row:
                return {
                    "skill_name": row[0],
                    "ui_framework": row[1],
                    "playbook": json.loads(row[2]),
                    "success_count": row[3],
                }
        return None


procedural_memory = ProceduralMemoryManager()
