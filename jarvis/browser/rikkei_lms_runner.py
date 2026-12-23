"""
J.A.R.V.I.S. 3.x Rikkei LMS Deterministic E-Learning Runner
Executes Video -> Reading -> Quiz stages on lms-student.rikkei.edu.vn via Playwright CDP
with strict Login/CAPTCHA boundary guards, anti-seek compliance, pause/resume/kill-switch
responsiveness, TeamMemory persistence, and WeeklyReviewer telemetry.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from jarvis.browser.cdp_bridge import browser_bridge
from jarvis.core.task_engine import TaskRun, task_engine
from jarvis.schemas.lms import RikkeiELearningSchema

try:
    from jarvis.modules.lms_question_solver import LMSQuestionSolver
except ImportError:  # pragma: no cover - allows isolated import before solver module exists
    LMSQuestionSolver = None  # type: ignore[assignment]

logger = logging.getLogger("jarvis.browser.rikkei_lms_runner")

_AUTH_BOUNDARY_JS = r"""
() => {
    const isVisibleEl = (el, minSize = 1) => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        if (r.width < minSize || r.height < minSize || r.bottom <= 0 || r.right <= 0) return false;
        let cur = el;
        while (cur && cur !== document.body) {
            const st = window.getComputedStyle(cur);
            if (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity) === 0) {
                return false;
            }
            cur = cur.parentElement;
        }
        return true;
    };

    const bodyText = (document.body?.innerText || "").toLowerCase();
    const urlLow = location.href.toLowerCase();
    const captchaEls = Array.from(
        document.querySelectorAll('iframe[src*="recaptcha"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], .cf-turnstile')
    );
    const hasCaptcha = Boolean(
        captchaEls.some(el => isVisibleEl(el, 30))
        || bodyText.includes("verify you are human")
    );
    const pwEls = Array.from(document.querySelectorAll('input[type="password"]:not([disabled])'));
    const hasPasswordInput = pwEls.some(el => isVisibleEl(el, 4));
    if (hasCaptcha) return "captcha_blocked";
    if (hasPasswordInput || urlLow.includes("/login") || urlLow.includes("/signin")) return "login_required";
    return "authenticated";
}
"""

_EXTRACT_VIDEO_POPUP_JS = r"""
() => {
    const navLabels = new Set(["video", "bài đọc", "trắc nghiệm", "đóng mục lục môn học", "mở mục lục môn học", "nộp đáp án"]);
    const allButtons = Array.from(document.querySelectorAll("button, [role='button']"));
    const submitBtn = allButtons.find(b => {
        const t = (b.innerText || b.textContent || "").trim();
        const r = b.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && t.includes("Nộp đáp án");
    });
    if (!submitBtn) return { visible: false, question: "", options: [] };

    let container = submitBtn.parentElement;
    for (let depth = 0; depth < 6 && container; depth++) {
        const btns = Array.from(container.querySelectorAll("button, [role='button']")).filter(b => {
            const r = b.getBoundingClientRect();
            const t = (b.innerText || b.textContent || "").replace(/\s+/g, " ").trim();
            return r.width > 0 && r.height > 0 && t && !navLabels.has(t.toLowerCase()) && !t.includes("Hoàn thành");
        });
        if (btns.length >= 2) break;
        container = container.parentElement;
    }
    container = container || submitBtn.parentElement || document.body;

    const optionButtons = Array.from(container.querySelectorAll("button, [role='button']")).filter(b => {
        if (b === submitBtn) return false;
        const r = b.getBoundingClientRect();
        const t = (b.innerText || b.textContent || "").replace(/\s+/g, " ").trim();
        if (r.width <= 0 || r.height <= 0 || !t) return false;
        const low = t.toLowerCase();
        if (navLabels.has(low) || t.includes("Hoàn thành") || t.includes("Nộp đáp án")) return false;
        return true;
    });

    const options = optionButtons.map((b, i) => {
        b.setAttribute("data-jarvis-popup-opt", String(i));
        return (b.innerText || b.textContent || "").replace(/\s+/g, " ").trim();
    });

    const optSet = new Set(options);
    const textNodes = Array.from(container.querySelectorAll("h1, h2, h3, h4, p, div, span, label"))
        .filter(el => !el.closest("button") && !el.querySelector("button"))
        .map(el => (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim())
        .filter(t => t && !optSet.has(t) && !t.includes("Nộp đáp án"));

    const uniqueLines = [];
    for (const line of textNodes) {
        if (!uniqueLines.some(u => u.includes(line))) {
            uniqueLines.push(line);
        }
    }
    const question = uniqueLines.join(" ").trim() || (container.innerText || "").slice(0, 400);
    return { visible: true, question, options };
}
"""

_EXTRACT_READING_TEXT_JS = r"""
() => {
    const clone = document.body.cloneNode(true);
    clone.querySelectorAll("script, style, nav, iframe").forEach(el => el.remove());
    const text = (clone.innerText || clone.textContent || "").replace(/\n{3,}/g, "\n\n").trim();
    return text;
}
"""

_SCROLL_STEP_JS = r"""
(targetFraction) => {
    const scrollEl = (el) => {
        const maxScroll = Math.max(0, el.scrollHeight - el.clientHeight);
        if (maxScroll <= 0) return 100;
        const nextTop = Math.min(maxScroll, Math.round(maxScroll * targetFraction));
        el.scrollTop = nextTop;
        el.dispatchEvent(new Event("scroll", { bubbles: true }));
        return Math.round((el.scrollTop / maxScroll) * 100);
    };

    const docEl = document.scrollingElement || document.documentElement;
    let bestPct = scrollEl(docEl);
    window.scrollTo(0, Math.round(Math.max(0, docEl.scrollHeight - window.innerHeight) * targetFraction));
    window.dispatchEvent(new Event("scroll"));

    const candidates = Array.from(document.querySelectorAll("main, article, section, div")).filter(el => {
        const style = window.getComputedStyle(el);
        return (style.overflowY === "auto" || style.overflowY === "scroll") && (el.scrollHeight - el.clientHeight > 80);
    });
    for (const c of candidates) {
        const pct = scrollEl(c);
        if (pct > bestPct) bestPct = pct;
    }
    return bestPct;
}
"""

_EXTRACT_QUIZ_CURRENT_JS = r"""
() => {
    const EXCLUDE_RE = /^(?:Video|Bài đọc|Trắc nghiệm|Câu trước|Câu sau|Câu tiếp(?:\s*→)?|Nộp đáp án|Hoàn thành.*|Đóng.*|Mở.*|Hướng dẫn.*|Về bản đồ|Bài tiếp theo.*|Làm lại|Thử lại)$/i;
    const rawButtons = Array.from(document.querySelectorAll("button, [role='button'], [role='radio']"));
    const optionButtons = [];

    for (const b of rawButtons) {
        const r = b.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        if (b.closest("header, nav, footer, [role='contentinfo'], complementary, aside")) continue;
        const rawTxt = (b.innerText || b.textContent || "").replace(/\r/g, "").trim();
        const flatTxt = rawTxt.replace(/\s+/g, " ").trim();
        if (!flatTxt || EXCLUDE_RE.test(flatTxt) || /^Câu\s+\d+$/i.test(flatTxt)) continue;

        let letter = "";
        let rest = "";
        const mDirect = rawTxt.match(/^([A-D])(?:[\.\:\)\s\n]|(?=["'\(\[\`]))\s*([\s\S]*)$/);
        if (mDirect) {
            letter = mDirect[1].toUpperCase();
            rest = (mDirect[2] || "").replace(/\s+/g, " ").trim();
        } else if (/^[A-D]$/.test(flatTxt)) {
            letter = flatTxt.toUpperCase();
            rest = "";
        } else {
            const badge = Array.from(b.querySelectorAll("span, div, strong, b"))
                .find(el => /^[A-D]$/.test((el.innerText || el.textContent || "").trim()));
            if (badge) {
                letter = (badge.innerText || badge.textContent || "").trim().toUpperCase();
                const cloneBtn = b.cloneNode(true);
                Array.from(cloneBtn.querySelectorAll("span, div, strong, b"))
                    .filter(el => (el.innerText || el.textContent || "").trim() === letter)
                    .slice(0, 1)
                    .forEach(el => el.remove());
                rest = (cloneBtn.innerText || cloneBtn.textContent || "").replace(/\s+/g, " ").trim();
            }
        }
        if (letter) {
            optionButtons.push({ el: b, letter, text: rest ? `${letter} ${rest}` : letter });
        }
    }

    const options = optionButtons.map((item, i) => {
        item.el.setAttribute("data-jarvis-quiz-opt", String(i));
        item.el.setAttribute("data-jarvis-quiz-letter", item.letter);
        return item.text;
    });

    let qText = "";
    if (optionButtons.length > 0) {
        let cur = optionButtons[0].el.parentElement;
        for (let depth = 0; depth < 7 && cur && cur !== document.body; depth++) {
            const clone = cur.cloneNode(true);
            clone.querySelectorAll("[data-jarvis-quiz-opt], [data-jarvis-qnav], button, [role='button'], svg").forEach(n => n.remove());
            let txt = (clone.innerText || clone.textContent || "")
                .replace(/\r/g, "")
                .replace(/[ \t]+\n/g, "\n")
                .replace(/\n{3,}/g, "\n\n")
                .trim();
            txt = txt
                .split("\n")
                .map(line => line.trimEnd())
                .filter(line => {
                    const s = line.trim();
                    if (!s) return true;
                    if (/^Trắc nghiệm\s*:/i.test(s)) return false;
                    if (/^Số lượt còn lại\s*:/i.test(s)) return false;
                    if (/^\d{1,2}:\d{2}$/.test(s)) return false;
                    if (/^Câu\s+\d+\s*\/\s*\d+/i.test(s)) return false;
                    if (/^Đã trả lời\s+\d+\s*\/\s*\d+/i.test(s)) return false;
                    if (/^Cần đạt tối thiểu/i.test(s)) return false;
                    if (/^Đã đạt\s*[—\-]/i.test(s)) return false;
                    return true;
                })
                .join("\n")
                .replace(/\n{3,}/g, "\n\n")
                .trim();
            if (txt.length >= 10) {
                qText = txt.slice(0, 1800);
                break;
            }
            cur = cur.parentElement;
        }
    }
    if (!qText) {
        const qNode = document.querySelector(".question-text, [data-question]");
        qText = ((qNode ? qNode.innerText : document.body?.innerText) || "").trim().slice(0, 900);
    }

    const bodyText = document.body?.innerText || "";
    const cMatch = bodyText.match(/Câu\s+(\d+)\s*\/\s*(\d+)/i);
    const ansMatch = bodyText.match(/Đã trả lời\s+(\d+)\s*\/\s*(\d+)/i);
    return {
        question: qText,
        options,
        current_num: cMatch ? parseInt(cMatch[1], 10) : null,
        total_num: cMatch ? parseInt(cMatch[2], 10) : null,
        answered_num: ansMatch ? parseInt(ansMatch[1], 10) : null,
    };
}
"""


class TeamMemory:
    """Persistent markdown memory read before every run and appended with concise lessons."""

    def __init__(self, path: Path = Path("data/rikkei_team_memory.md")):
        self.path = Path(path)

    def read(self) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            return ""
        return self.path.read_text(encoding="utf-8")

    def append_note(self, lesson_title: str, note: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("# Rikkei LMS Team Memory\n\n", encoding="utf-8")
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        clean_title = (lesson_title or "Lesson").strip()
        clean_note = " ".join((note or "").split()).strip()
        line = f"- [{stamp}] **{clean_title}**: {clean_note}\n"
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line)

    def record_run_summary(self, summary: Dict[str, Any]) -> None:
        lessons = summary.get("lessons") or []
        completed = summary.get("lessons_completed", 0)
        boundary = summary.get("boundary")
        if boundary:
            self.append_note("Run Boundary", f"Stopped cleanly at {boundary} ({summary.get('url', '')}).")
            return
        if not lessons:
            self.append_note("Run Summary", f"Completed {completed} lessons (status={summary.get('status', 'done')}).")
            return
        parts = []
        for item in lessons:
            title = item.get("title") or f"Lesson {item.get('index', 1)}"
            fp = "first-pass" if item.get("first_pass") else "retried"
            parts.append(
                f"{title} ({fp}, v_retry={item.get('video_retries', 0)}, "
                f"r_rounds={item.get('reading_rounds', 1)}, q_att={item.get('quiz_attempts', 1)})"
            )
        self.append_note(f"Run ({completed} lessons)", "; ".join(parts))


class WeeklyReviewer:
    """
    Analyzes logs/rikkei_lms_team_runs.jsonl to compute first_pass_lesson_rate,
    identify the weakest agent, and return ONE proposed prompt change requiring approval.
    NEVER mutates any prompt or source file automatically.
    """

    _AGENTS = ("Navigator", "Researcher", "Solver", "Checker")

    _PROPOSALS = {
        "Navigator": (
            "Add explicit DOM readiness wait before stage transitions and verify scroll >= 90% "
            "before attempting to unlock CÂU HỎI KIỂM TRA BÀI ĐỌC."
        ),
        "Researcher": (
            "Increase priority weight for tables, numeric benchmarks, and Section 2.4 simulation "
            "outputs when packing reading context under 1800 tokens."
        ),
        "Solver": (
            "Require explicit citation of reading tables/code snippets in Vietnamese open-ended "
            "answers and cross-check distractors on first MCQ attempt."
        ),
        "Checker": (
            "Tighten Done-Well audit rubric to trigger web verification whenever two MCQ options "
            "share high semantic overlap before final submission."
        ),
    }

    def __init__(self, log_path: Path = Path("logs/rikkei_lms_team_runs.jsonl")):
        self.log_path = Path(log_path)

    def review(self) -> Dict[str, Any]:
        records: List[Dict[str, Any]] = []
        if self.log_path.exists():
            for raw_line in self.log_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

        total_lessons = 0
        first_pass_lessons = 0
        agent_penalties: Dict[str, float] = {a: 0.0 for a in self._AGENTS}

        for rec in records:
            # Support explicit agent_errors map if logged
            explicit_errors = rec.get("agent_errors") or {}
            for ag in self._AGENTS:
                if ag in explicit_errors:
                    agent_penalties[ag] += float(explicit_errors[ag])

            if rec.get("boundary") or rec.get("navigation_error"):
                agent_penalties["Navigator"] += 1.0

            lessons = rec.get("lessons")
            if isinstance(lessons, list) and lessons:
                for les in lessons:
                    total_lessons += 1
                    v_ret = int(les.get("video_retries", 0) or 0)
                    r_rnd = int(les.get("reading_rounds", 1) or 1)
                    q_att = int(les.get("quiz_attempts", 1) or 1)
                    completed = bool(les.get("completed", True))
                    is_fp = bool(les["first_pass"]) if "first_pass" in les else (
                        completed and v_ret == 0 and r_rnd <= 1 and q_att <= 1
                    )
                    if is_fp:
                        first_pass_lessons += 1
                    if not completed:
                        agent_penalties["Navigator"] += 1.0
                    if v_ret > 0:
                        agent_penalties["Solver"] += float(v_ret)
                    if r_rnd > 1:
                        agent_penalties["Researcher"] += 0.5 * (r_rnd - 1)
                        agent_penalties["Solver"] += 1.0 * (r_rnd - 1)
                    if q_att > 1:
                        agent_penalties["Checker"] += 1.0 * (q_att - 1)
                        agent_penalties["Solver"] += 0.5 * (q_att - 1)
            elif "first_pass" in rec or "completed" in rec:
                total_lessons += 1
                if rec.get("first_pass"):
                    first_pass_lessons += 1
                else:
                    agent_penalties["Solver"] += 1.0

        rate = round(first_pass_lessons / total_lessons, 4) if total_lessons > 0 else 0.0
        weakest_agent = max(self._AGENTS, key=lambda a: agent_penalties[a])
        if agent_penalties[weakest_agent] == 0.0:
            weakest_agent = "Solver"

        return {
            "metric": {
                "name": "first_pass_lesson_rate",
                "value": rate,
                "first_pass_lessons": first_pass_lessons,
                "total_lessons": total_lessons,
            },
            "first_pass_lesson_rate": rate,
            "weakest_agent": weakest_agent,
            "proposed_change": self._PROPOSALS[weakest_agent],
            "requires_approval": True,
        }


class RikkeiLMSRunner:
    """Deterministic Playwright state machine for Rikkei LMS E-Learning lessons."""

    def __init__(
        self,
        solver: Any = None,
        bridge: Any = None,
        engine: Any = None,
        memory_path: Path = Path("data/rikkei_team_memory.md"),
        log_path: Path = Path("logs/rikkei_lms_team_runs.jsonl"),
        poll_interval_sec: float = 18.0,
        base_url: str = "https://lms-student.rikkei.edu.vn",
        human_pacing: Optional[bool] = None,
    ):
        if solver is not None:
            self.solver = solver
        elif LMSQuestionSolver is not None:
            self.solver = LMSQuestionSolver()
        else:
            from jarvis.modules.lms_question_solver import LMSQuestionSolver as _Solver
            self.solver = _Solver()

        self.bridge = bridge or browser_bridge
        self.engine = engine or task_engine
        self.team_memory = TeamMemory(memory_path)
        self.log_path = Path(log_path)
        self.poll_interval_sec = float(poll_interval_sec)
        self.base_url = base_url.rstrip("/")
        if human_pacing is None:
            self.human_pacing = (
                self.poll_interval_sec >= 2.0
                and "127.0.0.1" not in self.base_url
                and "localhost" not in self.base_url
            )
        else:
            self.human_pacing = bool(human_pacing)

    async def _paced_sleep(self, run: TaskRun, live_sec: float, fast_sec: float = 0.12) -> bool:
        """Sleeps with natural human study pacing on live Rikkei LMS while keeping offline mock tests fast."""
        dur = float(live_sec) if self.human_pacing else float(fast_sec)
        return await self._wait_if_paused_or_cancelled(run, sleep_sec=dur)

    async def _human_type_editor(self, page: Any, editor: Any, text: str, run: TaskRun) -> bool:
        """Types prose into a Rich-Text [contenteditable='true'] editor in natural human chunks. Returns True if cancelled."""
        await editor.click(timeout=4000)
        await page.keyboard.press("Control+a")
        await page.keyboard.press("Backspace")
        content = str(text or "").strip()
        if not self.human_pacing or len(content) <= 80:
            await page.keyboard.insert_text(content)
            return await self._wait_if_paused_or_cancelled(run, sleep_sec=0.12)

        # Split into natural phrase chunks (~55-85 chars) so TipTap/ProseMirror updates smoothly
        words = content.split(" ")
        chunks: List[str] = []
        buf: List[str] = []
        buf_len = 0
        for w in words:
            buf.append(w)
            buf_len += len(w) + 1
            if buf_len >= 60 or w.endswith((".", ";", ":", "\n")):
                chunks.append(" ".join(buf))
                buf = []
                buf_len = 0
        if buf:
            chunks.append(" ".join(buf))

        for idx, chunk in enumerate(chunks):
            if await self._wait_if_paused_or_cancelled(run):
                return True
            piece = chunk if idx == len(chunks) - 1 else (chunk + " ")
            await page.keyboard.insert_text(piece)
            if await self._wait_if_paused_or_cancelled(run, sleep_sec=0.38):
                return True
        return False

    async def _wait_if_paused_or_cancelled(self, run: TaskRun, sleep_sec: float = 0.0) -> bool:
        """
        Honors pause/resume and kill-switch cancellation with <= 0.2s latency.
        Returns True if cancelled, False otherwise.
        """
        if run.cancel_event.is_set():
            return True
        while not run.resume_event.is_set():
            if run.cancel_event.is_set():
                return True
            await asyncio.sleep(0.1)

        if sleep_sec > 0:
            remaining = sleep_sec
            while remaining > 0:
                if run.cancel_event.is_set():
                    return True
                while not run.resume_event.is_set():
                    if run.cancel_event.is_set():
                        return True
                    await asyncio.sleep(0.1)
                step = min(0.2, remaining)
                await asyncio.sleep(step)
                remaining -= step
        return run.cancel_event.is_set()

    async def _check_auth_boundary(self, page: Any) -> Optional[Dict[str, Any]]:
        """Detects login or CAPTCHA boundaries without ever attempting to bypass them."""
        try:
            auth_state = await page.evaluate(_AUTH_BOUNDARY_JS)
        except Exception as e:
            logger.debug(f"Auth boundary check skipped during navigation: {e}")
            return None
        if auth_state in ("login_required", "captcha_blocked"):
            return {
                "ok": False,
                "boundary": auth_state,
                "url": page.url,
                "error": f"Stopped cleanly at {auth_state} boundary on {page.url}.",
            }
        return None

    async def resolve_starting_lesson(
        self,
        page: Any,
        params: RikkeiELearningSchema,
        run: TaskRun,
    ) -> Dict[str, Any]:
        """Opens lesson_url directly or navigates courses -> session -> Trước buổi học -> first incomplete Lesson."""
        if await self._wait_if_paused_or_cancelled(run):
            return {"ok": False, "cancelled": True, "url": page.url}

        if params.lesson_url:
            await page.goto(params.lesson_url, wait_until="domcontentloaded", timeout=20000)
            boundary = await self._check_auth_boundary(page)
            if boundary:
                return boundary
            # If user passed a direct /lessons/<id> URL, we are already on the lesson page
            if "/lessons/" in (page.url or "").lower():
                return {"ok": True, "url": page.url}
            # Otherwise user passed a Course Overview URL (/courses/<id>) -> wait for course tree, then select session & first incomplete lesson
            logger.info(
                f"Rikkei LMS: URL '{page.url}' is a course overview page (not /lessons/); "
                f"resolving session={params.session_number} -> first incomplete lesson..."
            )
            for _ in range(15):
                body_c = await page.evaluate("() => document.body?.innerText || ''")
                if "Buổi " in body_c or "Lesson " in body_c:
                    break
                await page.wait_for_timeout(300)
        else:
            # Navigate to courses catalog
            courses_url = f"{self.base_url}/courses"
            resp = await page.goto(courses_url, wait_until="domcontentloaded", timeout=20000)
            if resp is not None and resp.status >= 400:
                await page.goto(self.base_url, wait_until="domcontentloaded", timeout=20000)

            boundary = await self._check_auth_boundary(page)
            if boundary:
                return boundary

            # Match course_name
            course_target = params.course_name or ""
            course_loc = page.locator(
                f"a:has-text('{course_target}'), button:has-text('{course_target}'), "
                f"[role='button']:has-text('{course_target}'), .course-card:has-text('{course_target}')"
            ).first
            if await course_loc.count() == 0:
                course_loc = page.get_by_text(course_target, exact=False).first
            if await course_loc.count() == 0:
                return {"ok": False, "navigation_error": True, "error": f"Course '{course_target}' not found.", "url": page.url}

            await course_loc.click(timeout=8000)
            await page.wait_for_timeout(300)

            boundary = await self._check_auth_boundary(page)
            if boundary:
                return boundary

        # Open/expand target session if specified (scroll into view first)
        if params.session_number is not None:
            sess_label = f"Buổi {params.session_number}"
            sess_loc = page.locator(
                f"button:has-text('{sess_label}'), a:has-text('{sess_label}'), "
                f"[role='button']:has-text('{sess_label}')"
            ).first
            if await sess_loc.count() == 0:
                sess_loc = page.get_by_text(sess_label, exact=False).first
            if await sess_loc.count() > 0:
                try:
                    await sess_loc.scroll_into_view_if_needed(timeout=3000)
                except Exception:
                    pass
                await sess_loc.click(timeout=6000)
                await page.wait_for_timeout(450)

        # Pick first incomplete Lesson XX under "Trước buổi học" (excluding Mindmap/Trong buổi học/Sau buổi học)
        include_mindmap = bool(params.include_mindmap)
        session_num = params.session_number
        lesson_selector_js = r"""
        ([includeMindmap, sessionNum]) => {
            const excludedSections = ["trong buổi học", "sau buổi học"];
            let scope = document.body;
            // If sessionNum is specified, narrow scope to the card/section containing "Buổi <N>"
            if (sessionNum !== null && sessionNum !== undefined) {
                const sessRe = new RegExp(`buổi\\s*${sessionNum}(?:\\b|:|\\s)`, "i");
                const containers = Array.from(document.querySelectorAll("section, article, div"))
                    .filter(el => {
                        const t = (el.innerText || "");
                        return sessRe.test(t) && /lesson\s*\d+/i.test(t);
                    })
                    .sort((a, b) => (a.innerText || "").length - (b.innerText || "").length);
                if (containers.length > 0) scope = containers[0];
            }
            // Prefer container explicitly holding "Trước buổi học" within scope
            const sections = Array.from(scope.querySelectorAll("section, div, article"));
            const preSection = sections.find(el => {
                const ownText = (el.innerText || "").toLowerCase();
                return ownText.includes("trước buổi học")
                    && !excludedSections.some(ex => ownText.includes(ex))
                    && /lesson\s*\d+/i.test(ownText);
            });
            if (preSection) scope = preSection;

            const candidates = Array.from(scope.querySelectorAll("a, button, [role='button']"));
            for (const el of candidates) {
                const r = el.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) continue;
                const txt = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
                const low = txt.toLowerCase();
                if (!txt) continue;
                if (el.disabled || el.getAttribute("aria-disabled") === "true" || el.classList.contains("disabled")) continue;
                if (excludedSections.some(ex => low.includes(ex))) continue;
                if (!includeMindmap && low.includes("mindmap")) continue;
                if (low.includes("đã hoàn thành") || low.includes("100%") || el.classList.contains("completed")) continue;
                if (/\blesson\s*\d+/i.test(txt) || (includeMindmap && low.includes("mindmap"))) {
                    el.setAttribute("data-jarvis-start-lesson", "1");
                    return { found: true, text: txt };
                }
            }
            return { found: false, text: "" };
        }
        """
        picked = await page.evaluate(lesson_selector_js, [include_mindmap, session_num])
        if not picked.get("found"):
            return {
                "ok": False,
                "navigation_error": True,
                "error": f"No eligible incomplete lesson found under 'Trước buổi học' (session={session_num}).",
                "url": page.url,
            }

        await page.locator("[data-jarvis-start-lesson='1']").first.click(timeout=8000)
        for _ in range(15):
            await page.wait_for_timeout(300)
            if "/lessons/" in (page.url or "").lower():
                break

        boundary = await self._check_auth_boundary(page)
        if boundary:
            return boundary
        return {"ok": True, "url": page.url, "lesson_label": picked.get("text", "")}

    async def _is_button_enabled(self, page: Any, text_substr: str) -> Tuple[bool, Any]:
        loc = page.locator(f"button:has-text('{text_substr}')").first
        try:
            if await loc.count() > 0 and await loc.is_visible() and await loc.is_enabled():
                return True, loc
        except Exception:
            pass
        return False, loc

    async def _set_youtube_speed(self, yt_frame: Any, speed: str, page: Any = None) -> bool:
        try:
            # 1. Wake YouTube auto-hidden player controls (hover + Show player controls button on ytm embed)
            if page is not None:
                try:
                    await page.locator("iframe[src*='youtube']").first.hover(timeout=2000)
                    await asyncio.sleep(0.2)
                except Exception:
                    pass
            show_btn = yt_frame.get_by_role("button", name="Show player controls")
            if await show_btn.count() > 0:
                try:
                    await show_btn.first.click(timeout=2000, force=True)
                    await asyncio.sleep(0.25)
                except Exception:
                    pass

            # 2. Open Playback Settings unless bottom-sheet menu is already open
            speed_menu = yt_frame.locator("[role='menuitem']:has-text('Speed'), [role='menuitem']:has-text('Tốc độ')").first
            if await speed_menu.count() == 0 or not await speed_menu.is_visible():
                settings_btn = yt_frame.get_by_role("button", name="Playback Settings")
                if await settings_btn.count() == 0:
                    settings_btn = yt_frame.locator("button:has-text('Playback Settings'), button[aria-label='Playback Settings']").first
                try:
                    await settings_btn.wait_for(state="visible", timeout=3500)
                except Exception:
                    pass
                if await settings_btn.count() > 0:
                    try:
                        await settings_btn.click(timeout=3000)
                    except Exception:
                        await settings_btn.click(timeout=3000, force=True)
                    await asyncio.sleep(0.35)

            # 3. If modern 2-step bottom-sheet ('Speed' / 'Tốc độ' submenu), click it first
            if await speed_menu.count() > 0:
                try:
                    if await speed_menu.is_visible():
                        await speed_menu.click(timeout=3000)
                        await asyncio.sleep(0.35)
                except Exception:
                    pass

            # 4. Select exact speed option (supports both direct button '2x' and submenu item '2x' / '2')
            speed_num = speed.rstrip("x")
            speed_btn = yt_frame.get_by_role("button", name=speed, exact=True)
            if await speed_btn.count() == 0:
                speed_btn = yt_frame.locator(
                    f"button:has-text('{speed}'), [role='menuitem']:has-text('{speed}'), "
                    f"[role='menuitemradio']:has-text('{speed}'), [role='menuitem']:text-is('{speed_num}')"
                ).first
            try:
                await speed_btn.wait_for(state="visible", timeout=3000)
            except Exception:
                pass
            if await speed_btn.count() > 0:
                try:
                    await speed_btn.click(timeout=3000)
                except Exception:
                    await speed_btn.click(timeout=3000, force=True)
                logger.info(f"Rikkei LMS Video: set YouTube playback speed to {speed}.")
                close_btn = yt_frame.get_by_role("button", name="Close")
                if await close_btn.count() > 0:
                    try:
                        if await close_btn.first.is_visible():
                            await close_btn.first.click(timeout=1500)
                    except Exception:
                        pass
                return True
        except Exception as e:
            logger.info(f"Rikkei LMS Video: speed setting '{speed}' note: {e}")
        return False

    async def _run_video_stage(
        self,
        page: Any,
        params: RikkeiELearningSchema,
        run: TaskRun,
        lesson_title: str,
    ) -> Dict[str, Any]:
        """Stage 1: Play YouTube iframe at configured speed, answer pop-ups, never seek."""
        logger.info(f"Rikkei LMS Stage 1 [Video] starting for '{lesson_title}' ({page.url})")
        boundary = await self._check_auth_boundary(page)
        if boundary:
            logger.warning(f"Rikkei LMS halted at boundary: {boundary.get('boundary')}")
            return boundary

        if await self._wait_if_paused_or_cancelled(run):
            return {"ok": False, "cancelled": True}

        # Detect if the lesson is ALREADY past Video stage (e.g. currently on Bài đọc or Trắc nghiệm)
        yt_visible_now = False
        try:
            yt_loc_now = page.locator("iframe[src*='youtube']").first
            yt_visible_now = await yt_loc_now.count() > 0 and await yt_loc_now.is_visible()
        except Exception:
            yt_visible_now = False

        if not yt_visible_now:
            if self._get_reading_frame(page) is not None or await self._is_reading_editor_ready(page):
                logger.info("Rikkei LMS Stage 1 [Video]: page is already on Stage 2 (Bài đọc); skipping Video stage.")
                return {"ok": True, "video_retries": 0, "popups_answered": 0, "skipped": True}
            body_now = await page.evaluate("() => (document.body?.innerText || '')")
            if "Số lượt còn lại" in body_now or "Cần đạt tối thiểu 100%" in body_now:
                logger.info("Rikkei LMS Stage 1 [Video]: page is already on Stage 3 (Trắc nghiệm); skipping Video stage.")
                return {"ok": True, "video_retries": 0, "popups_answered": 0, "skipped": True}

        # Check if Video stage is already complete before waiting for iframe
        can_adv_now, adv_btn_now = await self._is_button_enabled(page, "Hoàn thành chặng")
        if can_adv_now:
            logger.info("Rikkei LMS Stage 1 [Video]: already complete, advancing stage.")
            await adv_btn_now.click(timeout=5000)
            await page.wait_for_timeout(300)
            return {"ok": True, "video_retries": 0, "popups_answered": 0}

        # Ensure Video tab is active if present
        video_tab = page.get_by_role("button", name="Video")
        if await video_tab.count() > 0:
            try:
                if await video_tab.first.is_visible() and await video_tab.first.is_enabled():
                    await video_tab.first.click(timeout=2000)
            except Exception:
                pass

        yt_iframe_loc = page.locator("iframe[src*='youtube']").first
        yt_frame = page.frame_locator("iframe[src*='youtube']").first
        try:
            await yt_iframe_loc.wait_for(state="visible", timeout=15000)
        except Exception:
            logger.warning("Rikkei LMS Stage 1 [Video]: YouTube iframe did not appear within 15s.")

        if await yt_iframe_loc.count() == 0:
            # Never hang or fail on Video if the Next.js SPA actually hydrated into Reading, Quiz, or Completed!
            if self._get_reading_frame(page) is not None or await page.locator("[contenteditable='true']").count() > 0:
                logger.info("Rikkei LMS Stage 1 [Video]: switched to Reading content; advancing to Stage 2.")
                return {"ok": True, "video_retries": 0, "popups_answered": 0, "skipped": True}
            body_post = await page.evaluate("() => (document.body?.innerText || '')")
            if (
                "Số lượt còn lại" in body_post
                or "Cần đạt tối thiểu 100%" in body_post
                or "Trắc nghiệm:" in body_post
                or "Đã đạt — làm lại để ôn tập" in body_post
            ):
                logger.info("Rikkei LMS Stage 1 [Video]: page is on Stage 3 (Trắc nghiệm); skipping Video stage.")
                return {"ok": True, "video_retries": 0, "popups_answered": 0, "skipped": True}
            can_adv_now, adv_btn_now = await self._is_button_enabled(page, "Hoàn thành chặng")
            if can_adv_now:
                await adv_btn_now.click(timeout=5000)
                await page.wait_for_timeout(300)
                return {"ok": True, "video_retries": 0, "popups_answered": 0}
            return {
                "ok": False,
                "error": "Video stage could not find a visible YouTube player iframe within 15s.",
            }

        if await yt_iframe_loc.count() > 0:
            try:
                play_btn = yt_frame.get_by_role("button", name="Play video")
                if await play_btn.count() == 0:
                    play_btn = yt_frame.locator("button:has-text('Play video'), button[aria-label='Play video']").first
                try:
                    await play_btn.wait_for(state="visible", timeout=10000)
                except Exception:
                    pass
                if await play_btn.count() > 0:
                    await play_btn.click(timeout=5000)
                    logger.info("Rikkei LMS Stage 1 [Video]: clicked 'Play video' inside YouTube iframe.")
                    if await self._wait_if_paused_or_cancelled(run, sleep_sec=1.5):
                        return {"ok": False, "cancelled": True}
            except Exception as e:
                logger.info(f"Rikkei LMS Stage 1 [Video]: Play video click note: {e}")

            if params.playback_speed != "1x":
                await self._set_youtube_speed(yt_frame, params.playback_speed, page=page)

        video_retries = 0
        popups_answered = 0
        last_progress_sig: Optional[str] = None
        stall_polls = 0
        speed_fell_back = False
        max_polls = max(80, int(1200 / max(self.poll_interval_sec, 0.2)))

        for _ in range(max_polls):
            if await self._wait_if_paused_or_cancelled(run):
                return {"ok": False, "cancelled": True}

            boundary = await self._check_auth_boundary(page)
            if boundary:
                return boundary

            # Check stage completion button first
            can_advance, adv_btn = await self._is_button_enabled(page, "Hoàn thành chặng")
            if can_advance:
                await adv_btn.click(timeout=5000)
                await page.wait_for_timeout(250)
                return {
                    "ok": True,
                    "video_retries": video_retries,
                    "popups_answered": popups_answered,
                }

            # Check outside-iframe pop-up ("Nộp đáp án")
            popup_info = await page.evaluate(_EXTRACT_VIDEO_POPUP_JS)
            if popup_info.get("visible") and popup_info.get("options"):
                wrong_options: List[str] = []
                for attempt in range(3):
                    if await self._wait_if_paused_or_cancelled(run):
                        return {"ok": False, "cancelled": True}

                    popup_info = await page.evaluate(_EXTRACT_VIDEO_POPUP_JS)
                    if not popup_info.get("visible"):
                        break
                    options = popup_info.get("options") or []
                    question = popup_info.get("question") or ""
                    if not options:
                        break

                    try:
                        screenshot_bytes = await page.screenshot(type="png")
                    except Exception:
                        screenshot_bytes = None

                    choice_idx = await self.solver.solve_video_popup(
                        question=question,
                        options=options,
                        lesson_title=lesson_title,
                        screenshot_bytes=screenshot_bytes,
                        wrong_options=list(wrong_options) if wrong_options else None,
                    )
                    if not isinstance(choice_idx, int) or choice_idx < 0 or choice_idx >= len(options):
                        choice_idx = 0

                    chosen_text = options[choice_idx]

                    # Re-stamp data-jarvis-popup-opt right before clicking (React may have re-rendered during the async LLM call!)
                    fresh_popup = await page.evaluate(_EXTRACT_VIDEO_POPUP_JS)
                    if not fresh_popup.get("visible"):
                        popups_answered += 1
                        break
                    fresh_opts = fresh_popup.get("options") or []
                    fresh_idx = next(
                        (i for i, o in enumerate(fresh_opts) if o.strip() == chosen_text.strip()),
                        choice_idx if choice_idx < len(fresh_opts) else 0,
                    )
                    clicked_opt = False
                    try:
                        opt_loc = page.locator(f"[data-jarvis-popup-opt='{fresh_idx}']").first
                        if await opt_loc.count() > 0 and await opt_loc.is_visible():
                            await opt_loc.click(timeout=4000)
                            clicked_opt = True
                    except Exception as e:
                        logger.debug(f"Popup opt attribute click fallback: {e}")
                    if not clicked_opt:
                        try:
                            by_text = page.get_by_role("button", name=chosen_text).first
                            if await by_text.count() > 0 and await by_text.is_visible():
                                await by_text.click(timeout=4000)
                                clicked_opt = True
                        except Exception as e:
                            logger.warning(f"Popup option click retry notice: {e}")
                    if not clicked_opt:
                        await page.wait_for_timeout(300)
                        continue
                    await page.wait_for_timeout(150)

                    submit_btn = page.locator("button:has-text('Nộp đáp án')").first
                    if await submit_btn.count() > 0 and await submit_btn.is_enabled():
                        await submit_btn.click(timeout=4000)
                    await page.wait_for_timeout(300)

                    after_popup = await page.evaluate(_EXTRACT_VIDEO_POPUP_JS)
                    if not after_popup.get("visible"):
                        popups_answered += 1
                        break

                    # Pop-up still visible => incorrect answer, retry with wrong_options
                    if chosen_text not in wrong_options:
                        wrong_options.append(chosen_text)
                    video_retries += 1

                # Re-check immediately after popup resolution without full poll sleep
                await asyncio.sleep(0.15)
                continue

            # Auto-resume YouTube video if paused with no pop-up open (e.g. after 2x speed change or focus switch)
            if await yt_iframe_loc.count() > 0:
                try:
                    resume_play = yt_frame.locator(
                        "button[aria-label='Play video'], button[aria-label='Play'], button:has-text('Play video')"
                    ).first
                    if await resume_play.count() > 0 and await resume_play.is_visible():
                        aria = (await resume_play.get_attribute("aria-label") or "").lower()
                        if "replay" not in aria:
                            await resume_play.click(timeout=2500)
                            logger.info("Rikkei LMS Stage 1 [Video]: detected paused YouTube player without popup; clicked Play to resume.")
                            await page.wait_for_timeout(400)
                except Exception:
                    pass

            # Check stall for 2x -> 1x fallback
            try:
                sig = await yt_frame.locator("body").inner_text(timeout=1000)
            except Exception:
                sig = None
            if sig is not None:
                if sig == last_progress_sig:
                    stall_polls += 1
                    if stall_polls >= 2 and params.playback_speed != "1x" and not speed_fell_back:
                        await self._set_youtube_speed(yt_frame, "1x")
                        speed_fell_back = True
                else:
                    stall_polls = 0
                    last_progress_sig = sig

            if await self._wait_if_paused_or_cancelled(run, sleep_sec=self.poll_interval_sec):
                return {"ok": False, "cancelled": True}

        return {"ok": False, "error": "Video stage timed out waiting for completion."}

    async def inspect_lesson_state(self, page: Any) -> Dict[str, Any]:
        """
        Inspects the live Rikkei LMS lesson state (progress %, active stage, Reading Q1..Q3 statuses,
        and completion/modal buttons) so interrupted runs resume cleanly from the exact unfinished step.
        """
        try:
            raw = await page.evaluate(
                r"""
                () => {
                    const body = document.body?.innerText || "";
                    const progMatch = body.match(/Tiến độ bài học\s*:?\s*(\d{1,3})\s*%/i);
                    const progressPct = progMatch ? parseInt(progMatch[1], 10) : null;

                    const isVis = (el) => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    };

                    const ytIframe = document.querySelector("iframe[src*='youtube']");
                    const ytVisible = Boolean(ytIframe && isVis(ytIframe));

                    const readingIframe = document.querySelector("iframe[src*='reading-html']");
                    const readingIframeVisible = Boolean(readingIframe && isVis(readingIframe));

                    const eds = Array.from(document.querySelectorAll('[contenteditable="true"]'));
                    const editorVisible = eds.some(e => isVis(e));

                    const isQuizVisible = (
                        body.includes("Số lượt còn lại")
                        || body.includes("Cần đạt tối thiểu 100%")
                        || body.includes("Trắc nghiệm:")
                        || body.includes("Đã đạt — làm lại để ôn tập")
                    );
                    const isReadingTextVisible = body.includes("CÂU HỎI KIỂM TRA BÀI ĐỌC") || body.includes("Mục lục bài đọc");

                    const allBtns = Array.from(document.querySelectorAll("button, [role='button']"));
                    const findEnabledBtn = (substr) => allBtns.some(b => {
                        const t = (b.innerText || b.textContent || "").trim();
                        return isVis(b) && !(b.disabled || b.getAttribute("aria-disabled") === "true") && t.includes(substr);
                    });

                    const readingQTabs = allBtns
                        .filter(b => isVis(b) && /^Câu\s+\d+\s+\S+/i.test((b.innerText || "").replace(/\s+/g, " ").trim()))
                        .map((b, i) => {
                            const txt = (b.innerText || "").replace(/\s+/g, " ").trim();
                            const low = txt.toLowerCase();
                            let status = "unwritten";
                            if (low.includes("đã đạt")) status = "passed";
                            else if (low.includes("chưa đạt")) status = "failed";
                            else if (low.includes("đã viết")) status = "written";
                            return { index: i, label: txt, status };
                        });

                    let activeStage = "unknown";
                    if (isQuizVisible) activeStage = "quiz";
                    else if (readingIframeVisible || editorVisible || isReadingTextVisible) activeStage = "reading";
                    else if (ytVisible) activeStage = "video";

                    return {
                        progress_pct: progressPct,
                        active_stage: activeStage,
                        modal_next_visible: findEnabledBtn("Bài tiếp theo"),
                        complete_lesson_enabled: findEnabledBtn("Hoàn thành bài học"),
                        advance_stage_enabled: findEnabledBtn("Hoàn thành chặng"),
                        reading_questions: readingQTabs,
                    };
                }
                """
            )
            if isinstance(raw, dict):
                return raw
        except Exception as e:
            logger.debug(f"inspect_lesson_state note: {e}")
        return {
            "progress_pct": None,
            "active_stage": "unknown",
            "modal_next_visible": False,
            "complete_lesson_enabled": False,
            "advance_stage_enabled": False,
            "reading_questions": [],
        }

    async def _wait_for_lesson_hydrated(self, page: Any, run: TaskRun, timeout_sec: float = 12.0) -> Dict[str, Any]:
        """Waits for Rikkei's React/Next.js SPA to hydrate progress_pct and active stage after navigation."""
        max_polls = max(1, int(timeout_sec / 0.35))
        last_state: Dict[str, Any] = {
            "progress_pct": None,
            "active_stage": "unknown",
            "modal_next_visible": False,
            "complete_lesson_enabled": False,
            "advance_stage_enabled": False,
            "reading_questions": [],
        }
        for _ in range(max_polls):
            if await self._wait_if_paused_or_cancelled(run):
                return {"cancelled": True}
            boundary = await self._check_auth_boundary(page)
            if boundary:
                return {"boundary_result": boundary}
            st = await self.inspect_lesson_state(page)
            last_state = st
            hydrated = (
                st.get("progress_pct") is not None
                or st.get("active_stage") in ("video", "reading", "quiz")
                or st.get("modal_next_visible")
                or st.get("complete_lesson_enabled")
            )
            if hydrated:
                # If progress hydrated before stage content mounted, give React 0.45s to mount active tab content
                if st.get("active_stage") == "unknown" and not st.get("modal_next_visible") and not st.get("complete_lesson_enabled"):
                    await page.wait_for_timeout(450)
                    st = await self.inspect_lesson_state(page)
                return st
            await page.wait_for_timeout(350)
        return last_state

    def _get_reading_frame(self, page: Any) -> Optional[Any]:
        """Returns the same-origin /api/reading-html iframe when Rikkei LMS embeds reading content in an iframe."""
        try:
            for fr in page.frames:
                if "reading-html" in (fr.url or "").lower():
                    return fr
        except Exception:
            pass
        return None

    async def _is_reading_editor_ready(self, page: Any) -> bool:
        """Returns True only when a visible [contenteditable='true'] exists and has no inert ancestor."""
        try:
            return bool(
                await page.evaluate(
                    r"""
                    () => {
                        const eds = Array.from(document.querySelectorAll('[contenteditable="true"]'));
                        for (const ed of eds) {
                            const r = ed.getBoundingClientRect();
                            if (r.width <= 0 || r.height <= 0) continue;
                            let blocked = false;
                            let cur = ed;
                            while (cur) {
                                if (cur.inert || cur.hasAttribute('inert')) {
                                    blocked = true;
                                    break;
                                }
                                cur = cur.parentElement;
                            }
                            if (!blocked) return true;
                        }
                        return false;
                    }
                    """
                )
            )
        except Exception:
            return False

    async def _run_reading_stage(
        self,
        page: Any,
        params: RikkeiELearningSchema,
        run: TaskRun,
    ) -> Dict[str, Any]:
        """Stage 2: Scroll >= 90% (including /api/reading-html iframe), trigger inline sim, fill 3 contenteditable answers, refine until Đã đạt."""
        logger.info(f"Rikkei LMS Stage 2 [Reading] starting ({page.url})")
        boundary = await self._check_auth_boundary(page)
        if boundary:
            return boundary

        if await self._wait_if_paused_or_cancelled(run):
            return {"ok": False, "cancelled": True}

        # Check if already on Stage 3 (Trắc nghiệm)
        body_now = await page.evaluate("() => (document.body?.innerText || '')")
        if "Số lượt còn lại" in body_now or "Cần đạt tối thiểu 100%" in body_now:
            logger.info("Rikkei LMS Stage 2 [Reading]: page is already on Stage 3 (Trắc nghiệm); skipping Reading.")
            return {"ok": True, "reading_context": "", "reading_rounds": 0, "skipped": True}

        # Check if Reading stage is already complete
        can_adv_now, adv_btn_now = await self._is_button_enabled(page, "Hoàn thành chặng")
        if can_adv_now:
            logger.info("Rikkei LMS Stage 2 [Reading]: already complete, advancing stage.")
            await adv_btn_now.click(timeout=5000)
            await page.wait_for_timeout(300)
            return {"ok": True, "reading_context": "", "reading_rounds": 0}

        # Ensure Bài đọc tab is active if visible
        reading_tab = page.get_by_role("button", name="Bài đọc")
        if await reading_tab.count() > 0:
            try:
                if await reading_tab.first.is_visible() and await reading_tab.first.is_enabled():
                    await reading_tab.first.click(timeout=2000)
                    await page.wait_for_timeout(400)
            except Exception:
                pass

        # Wait briefly for /api/reading-html iframe if Rikkei LMS renders reading inside an iframe
        try:
            await page.locator("iframe[src*='reading-html']").first.wait_for(state="attached", timeout=3500)
            await page.wait_for_timeout(350)
        except Exception:
            pass

        r_frame = self._get_reading_frame(page)
        if r_frame is not None:
            logger.info(f"Rikkei LMS Stage 2 [Reading]: detected reading iframe ({r_frame.url[:70]}).")

        # Incremental human-paced scroll until >= 90% AND [contenteditable='true'] is unlocked (not inert)
        min_scroll_steps = 10 if self.human_pacing else 1
        for step_idx in range(1, 14):
            if await self._wait_if_paused_or_cancelled(run):
                return {"ok": False, "cancelled": True}
            frac = min(1.0, step_idx * 0.09)
            pct = 0
            if r_frame is not None:
                try:
                    pct = await r_frame.evaluate(_SCROLL_STEP_JS, frac)
                except Exception:
                    pct = 0
            page_pct = await page.evaluate(_SCROLL_STEP_JS, frac)
            if r_frame is None:
                pct = page_pct
            try:
                await page.mouse.wheel(0, 320)
            except Exception:
                pass

            # Natural section-by-section reading pause (~2.4s/step -> ~25-30s across the article on live LMS)
            if await self._paced_sleep(run, live_sec=2.4, fast_sec=0.14):
                return {"ok": False, "cancelled": True}

            qa_heading = page.get_by_text("CÂU HỎI KIỂM TRA BÀI ĐỌC", exact=False).first
            ed_ready = await self._is_reading_editor_ready(page)
            if step_idx >= min_scroll_steps and pct >= 90 and ed_ready and await qa_heading.count() > 0:
                logger.info(f"Rikkei LMS Stage 2 [Reading]: scroll reached {pct}% (step {step_idx}) and Q&A editor unlocked.")
                break

        # Interact with inline Section 2.4 simulation ('Tự động chạy' / 'Kiểm tra đáp án') and Section 3 ('Xem ví dụ')
        for target_ctx in ([r_frame, page] if r_frame is not None else [page]):
            try:
                auto_sim = target_ctx.locator("button:has-text('Tự động chạy')").first
                if await auto_sim.count() > 0 and await auto_sim.is_visible() and await auto_sim.is_enabled():
                    await auto_sim.click(timeout=3000)
                    logger.info("Rikkei LMS Stage 2 [Reading]: started Section 2.4 simulation ('Tự động chạy').")
                    if await self._paced_sleep(run, live_sec=5.2, fast_sec=0.15):
                        return {"ok": False, "cancelled": True}
                    break
            except Exception as e:
                logger.debug(f"Auto-run simulation button note: {e}")

        for target_ctx in ([r_frame, page] if r_frame is not None else [page]):
            try:
                sim_btn = target_ctx.locator("button:has-text('Kiểm tra đáp án')").first
                if await sim_btn.count() > 0 and await sim_btn.is_visible() and await sim_btn.is_enabled():
                    await sim_btn.click(timeout=3000)
                    logger.info("Rikkei LMS Stage 2 [Reading]: clicked inline simulation 'Kiểm tra đáp án'.")
                    if await self._paced_sleep(run, live_sec=1.5, fast_sec=0.15):
                        return {"ok": False, "cancelled": True}
                    break
            except Exception as e:
                logger.debug(f"Inline simulation button click note: {e}")

        for target_ctx in ([r_frame, page] if r_frame is not None else [page]):
            try:
                ex_btns = target_ctx.locator("button:has-text('Xem ví dụ')")
                ex_cnt = min(4, await ex_btns.count())
                if ex_cnt > 0:
                    for ex_i in range(ex_cnt):
                        cand_ex = ex_btns.nth(ex_i)
                        if await cand_ex.is_visible() and await cand_ex.is_enabled():
                            await cand_ex.click(timeout=2500)
                            if await self._paced_sleep(run, live_sec=1.1, fast_sec=0.08):
                                return {"ok": False, "cancelled": True}
                    logger.info(f"Rikkei LMS Stage 2 [Reading]: expanded {ex_cnt} practical examples ('Xem ví dụ').")
                    break
            except Exception as e:
                logger.debug(f"Expandable examples note: {e}")

        reading_context = ""
        if r_frame is not None:
            try:
                reading_context = await r_frame.evaluate(_EXTRACT_READING_TEXT_JS)
            except Exception:
                reading_context = ""
        if not reading_context or len(reading_context) < 80:
            reading_context = await page.evaluate(_EXTRACT_READING_TEXT_JS)
        logger.info(f"Rikkei LMS Stage 2 [Reading]: extracted {len(reading_context)} chars of reading context.")

        # Refine up to 4 rounds until "Đã đạt"
        last_feedback: Optional[str] = None
        last_hint: Optional[str] = None
        reading_rounds = 0

        for round_num in range(1, 5):
            if await self._wait_if_paused_or_cancelled(run):
                return {"ok": False, "cancelled": True}
            boundary = await self._check_auth_boundary(page)
            if boundary:
                return boundary

            reading_rounds = round_num

            # Fill rich-text [contenteditable="true"] editors (resume-aware: skip questions already 'Đã đạt')
            visible_editors = page.locator("[contenteditable='true']")
            editor_count = await visible_editors.count()
            next_btn = page.locator("button:has-text('Câu tiếp')").first
            has_next_nav = await next_btn.count() > 0

            # Check if explicit per-question status tabs ('Câu 1 Chưa viết', 'Câu 2 Đã đạt', ...) exist
            q_status_tabs = await page.evaluate(
                r"""
                () => {
                    const btns = Array.from(document.querySelectorAll("button, [role='button']")).filter(b => {
                        const r = b.getBoundingClientRect();
                        const t = (b.innerText || "").replace(/\s+/g, " ").trim();
                        return r.width > 0 && r.height > 0 && /^Câu\s+\d+\s+\S+/i.test(t);
                    });
                    btns.forEach((b, i) => b.setAttribute("data-jarvis-rqtab", String(i)));
                    return btns.map((b, i) => {
                        const txt = (b.innerText || "").replace(/\s+/g, " ").trim();
                        const low = txt.toLowerCase();
                        let status = "unwritten";
                        if (low.includes("đã đạt")) status = "passed";
                        else if (low.includes("chưa đạt")) status = "failed";
                        else if (low.includes("đã viết")) status = "written";
                        return { index: i, label: txt, status };
                    });
                }
                """
            )

            # Helper JS: extract the REAL question text from the visible editor's ancestor
            # (starting at ed.parentElement so ed.closest('div') never returns the empty editor itself)
            extract_reading_q_js = r"""
            () => {
                const ed = Array.from(document.querySelectorAll('[contenteditable="true"]'))
                    .find(e => {
                        const r = e.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    });
                if (!ed) {
                    return { question: "", feedback: "", hint: "" };
                }
                let bestQuestion = "";
                let cur = ed.parentElement;
                for (let depth = 0; depth < 6 && cur && cur !== document.body; depth++) {
                    const clone = cur.cloneNode(true);
                    clone.querySelectorAll('[contenteditable="true"], button, [role="button"], select, textarea, input, svg').forEach(n => n.remove());
                    const raw = (clone.innerText || clone.textContent || "")
                        .replace(/\r/g, "")
                        .replace(/[ \t]+\n/g, "\n")
                        .replace(/\n{3,}/g, "\n\n")
                        .trim();
                    const cleaned = raw
                        .replace(/^CÂU HỎI KIỂM TRA BÀI ĐỌC\s*/i, "")
                        .replace(/Kết quả chấm bài đọc[\s\S]*?Điểm cao nhất của từng câu được giữ lại\.\s*/i, "")
                        .trim();
                    if (cleaned.length >= 12) {
                        bestQuestion = cleaned.slice(0, 1400);
                        if (cleaned.includes("?") || /^\d+\./.test(cleaned) || cleaned.length >= 35) {
                            break;
                        }
                    }
                    cur = cur.parentElement;
                }
                const panelText = (cur ? (cur.innerText || "") : (document.body?.innerText || ""));
                const fbM = panelText.match(/Nhận xét\s*:?\s*([\s\S]{5,500}?)(?:Gợi ý đáp án|Điểm|Câu tiếp|Nộp|$)/i);
                const hintM = panelText.match(/Gợi ý đáp án\s*:?\s*([\s\S]{5,500}?)(?:Hoàn thành|Nộp|Câu tiếp|$)/i);
                return {
                    question: bestQuestion,
                    feedback: fbM ? fbM[1].trim() : "",
                    hint: hintM ? hintM[1].trim() : "",
                };
            }
            """

            if q_status_tabs:
                logger.info(
                    f"Rikkei LMS Stage 2 [Reading] round {round_num}: question statuses = "
                    + ", ".join(f"{t['label']}({t['status']})" for t in q_status_tabs)
                )
                for tab in q_status_tabs:
                    if await self._wait_if_paused_or_cancelled(run):
                        return {"ok": False, "cancelled": True}
                    if tab["status"] == "passed":
                        logger.info(f"Rikkei LMS Stage 2 [Reading]: skipping '{tab['label']}' (already passed).")
                        continue

                    await page.locator(f"[data-jarvis-rqtab='{tab['index']}']").first.click(timeout=4000)
                    if await self._paced_sleep(run, live_sec=1.8, fast_sec=0.18):
                        return {"ok": False, "cancelled": True}

                    # Find currently visible contenteditable editor
                    active_ed = None
                    cnt = await visible_editors.count()
                    for idx in range(cnt):
                        cand = visible_editors.nth(idx)
                        if await cand.is_visible():
                            active_ed = cand
                            break

                    # On round 1, if already marked 'Đã viết' (not 'Chưa đạt') and has substantial text, keep it
                    if round_num == 1 and tab["status"] == "written" and active_ed is not None:
                        existing_txt = (await active_ed.inner_text()).strip()
                        if len(existing_txt) >= 25:
                            logger.info(f"Rikkei LMS Stage 2 [Reading]: keeping existing written answer for '{tab['label']}'.")
                            continue

                    q_payload = await page.evaluate(extract_reading_q_js)
                    q_info = (q_payload.get("question") or "").strip() if isinstance(q_payload, dict) else ""
                    q_fb = (q_payload.get("feedback") or "").strip() if isinstance(q_payload, dict) else ""
                    q_hint = (q_payload.get("hint") or "").strip() if isinstance(q_payload, dict) else ""
                    logger.info(
                        f"Rikkei LMS Stage 2 [Reading]: solving '{tab['label']}' -> prompt='{q_info[:110]}'"
                    )
                    answer = await self.solver.solve_reading_open_ended(
                        question=q_info or tab["label"],
                        reading_context=reading_context,
                        feedback=q_fb or last_feedback,
                        hint=q_hint or last_hint,
                    )
                    if active_ed is not None:
                        if await self._human_type_editor(page, active_ed, str(answer), run):
                            return {"ok": False, "cancelled": True}
                        logger.info(f"Rikkei LMS Stage 2 [Reading]: filled '{tab['label']}' ({len(str(answer))} chars).")
                        if await self._paced_sleep(run, live_sec=1.6, fast_sec=0.12):
                            return {"ok": False, "cancelled": True}

                # Ensure we are on the last question tab so 'Nộp bài đọc' / 'Nộp lại để chấm' button is visible
                last_idx = q_status_tabs[-1]["index"]
                try:
                    await page.locator(f"[data-jarvis-rqtab='{last_idx}']").first.click(timeout=3000)
                    if await self._paced_sleep(run, live_sec=1.4, fast_sec=0.15):
                        return {"ok": False, "cancelled": True}
                except Exception:
                    pass
            elif has_next_nav:
                # Navigate question by question via "Câu tiếp →"
                for q_i in range(5):
                    if await self._paced_sleep(run, live_sec=1.4, fast_sec=0.05):
                        return {"ok": False, "cancelled": True}

                    q_payload = await page.evaluate(extract_reading_q_js)
                    q_info = (q_payload.get("question") or "").strip() if isinstance(q_payload, dict) else ""
                    q_fb = (q_payload.get("feedback") or "").strip() if isinstance(q_payload, dict) else ""
                    q_hint = (q_payload.get("hint") or "").strip() if isinstance(q_payload, dict) else ""
                    answer = await self.solver.solve_reading_open_ended(
                        question=q_info or f"Câu {q_i + 1}",
                        reading_context=reading_context,
                        feedback=q_fb or last_feedback,
                        hint=q_hint or last_hint,
                    )

                    # Find currently visible contenteditable editor
                    active_ed = None
                    cnt = await visible_editors.count()
                    for idx in range(cnt):
                        cand = visible_editors.nth(idx)
                        if await cand.is_visible():
                            active_ed = cand
                            break
                    if active_ed is not None:
                        if await self._human_type_editor(page, active_ed, str(answer), run):
                            return {"ok": False, "cancelled": True}
                        if await self._paced_sleep(run, live_sec=1.5, fast_sec=0.08):
                            return {"ok": False, "cancelled": True}

                    # Advance to next question if "Câu tiếp" is visible and enabled
                    next_btn = page.locator("button:has-text('Câu tiếp')").first
                    if await next_btn.count() > 0 and await next_btn.is_visible() and await next_btn.is_enabled():
                        await next_btn.click(timeout=4000)
                        if await self._paced_sleep(run, live_sec=1.2, fast_sec=0.12):
                            return {"ok": False, "cancelled": True}
                    else:
                        break
            else:
                # All editors rendered simultaneously
                for idx in range(max(1, editor_count)):
                    if idx >= editor_count:
                        break
                    ed = visible_editors.nth(idx)
                    if not await ed.is_visible():
                        continue
                    answer = await self.solver.solve_reading_open_ended(
                        question=f"Câu {idx + 1}",
                        reading_context=reading_context,
                        feedback=last_feedback,
                        hint=last_hint,
                    )
                    await ed.click(timeout=4000)
                    await page.keyboard.press("Control+a")
                    await page.keyboard.press("Backspace")
                    await page.keyboard.insert_text(str(answer))
                    await page.wait_for_timeout(80)

            # Snapshot grading state before clicking submit so we can detect when Rikkei AI finishes grading
            grading_sig_js = r"""
            () => {
                const tabs = Array.from(document.querySelectorAll("button, [role='button']"))
                    .map(b => (b.innerText || "").replace(/\s+/g, " ").trim())
                    .filter(t => /^Câu\s+\d+\s+\S+/i.test(t));
                const txt = document.body?.innerText || "";
                const avg = (txt.match(/Điểm trung bình\s*[\d.,]+/i) || [""])[0];
                const fb = (txt.match(/Nhận xét\s*:?\s*.{0,120}/i) || [""])[0];
                const busy = /Đang chấm|Đang nộp|Đang xử lý/i.test(txt);
                return { sig: tabs.join("|") + "||" + avg + "||" + fb, busy };
            }
            """
            pre_grade = await page.evaluate(grading_sig_js)
            pre_sig = pre_grade.get("sig", "") if isinstance(pre_grade, dict) else ""

            if await self._paced_sleep(run, live_sec=1.8, fast_sec=0.05):
                return {"ok": False, "cancelled": True}

            # Submit reading answers (supports initial 'Nộp bài đọc' and retry 'Nộp lại để chấm')
            submit_reading = page.locator(
                "button:has-text('Nộp bài đọc'), button:has-text('Nộp lại để chấm'), button:has-text('Nộp lại')"
            )
            clicked_submit = False
            sub_cnt = await submit_reading.count()
            for s_i in range(sub_cnt):
                cand = submit_reading.nth(s_i)
                try:
                    if await cand.is_visible() and await cand.is_enabled():
                        await cand.click(timeout=5000)
                        clicked_submit = True
                        logger.info(f"Rikkei LMS Stage 2 [Reading] round {round_num}: clicked submit, waiting for AI grading...")
                        break
                except Exception:
                    continue

            # Poll for AI grading completion (up to 25s on live LMS, returns immediately on instant mock)
            if clicked_submit:
                saw_busy = False
                for _poll in range(50):
                    if await self._wait_if_paused_or_cancelled(run):
                        return {"ok": False, "cancelled": True}
                    await page.wait_for_timeout(500)
                    can_adv_now, _ = await self._is_button_enabled(page, "Hoàn thành chặng")
                    if can_adv_now:
                        break
                    cur_grade = await page.evaluate(grading_sig_js)
                    cur_sig = cur_grade.get("sig", "") if isinstance(cur_grade, dict) else ""
                    cur_busy = bool(cur_grade.get("busy", False)) if isinstance(cur_grade, dict) else False
                    if cur_busy:
                        saw_busy = True
                        continue
                    body_now = await page.evaluate("() => document.body?.innerText || ''")
                    if ("Đã đạt" in body_now or "Kết quả chấm bài đọc\nĐạt" in body_now) and "Chưa đạt" not in body_now:
                        break
                    if cur_sig != pre_sig and ("Chưa đạt" in body_now or "Nhận xét" in body_now or "Điểm trung bình" in body_now):
                        await page.wait_for_timeout(300)
                        break
                    if saw_busy and not cur_busy:
                        await page.wait_for_timeout(300)
                        break

            body_text = await page.evaluate("() => document.body?.innerText || ''")
            can_advance, adv_btn = await self._is_button_enabled(page, "Hoàn thành chặng")
            if ("Đã đạt" in body_text and "Chưa đạt" not in body_text) or can_advance:
                if await self._paced_sleep(run, live_sec=2.0, fast_sec=0.1):
                    return {"ok": False, "cancelled": True}
                if can_advance:
                    await adv_btn.click(timeout=5000)
                    if await self._paced_sleep(run, live_sec=1.8, fast_sec=0.25):
                        return {"ok": False, "cancelled": True}
                return {
                    "ok": True,
                    "reading_context": reading_context,
                    "reading_rounds": reading_rounds,
                }

            # Extract AI feedback ("Nhận xét") and hint ("Gợi ý đáp án:")
            fb_match = re.search(r"Nhận xét\s*:?\s*(.+?)(?:Gợi ý đáp án|Điểm|$)", body_text, re.IGNORECASE | re.DOTALL)
            hint_match = re.search(r"Gợi ý đáp án\s*:?\s*(.+?)(?:Hoàn thành|Nộp bài đọc|$)", body_text, re.IGNORECASE | re.DOTALL)
            last_feedback = fb_match.group(1).strip()[:500] if fb_match else "Cần bổ sung dẫn chứng cụ thể từ bài đọc."
            last_hint = hint_match.group(1).strip()[:500] if hint_match else None

            # Navigate back to Question 1 before next refinement round
            for _ in range(5):
                prev_btn = page.locator("button:has-text('Câu trước')").first
                if await prev_btn.count() > 0 and await prev_btn.is_visible() and await prev_btn.is_enabled():
                    await prev_btn.click(timeout=3000)
                    await page.wait_for_timeout(80)
                else:
                    break

        return {
            "ok": False,
            "reading_context": reading_context,
            "reading_rounds": reading_rounds,
            "error": "Reading stage did not reach 'Đã đạt' after 4 refinement rounds.",
        }

    async def _hydrate_reading_context_for_quiz(self, page: Any, run: TaskRun) -> str:
        """Fetches grounded reading text when starting/resuming directly at Stage 3 (67%)."""
        r_frame = self._get_reading_frame(page)
        if r_frame is not None:
            try:
                ctx = await r_frame.evaluate(_EXTRACT_READING_TEXT_JS)
                if ctx and len(ctx.strip()) >= 80:
                    return ctx.strip()
            except Exception:
                pass

        # Briefly visit unlocked 'Bài đọc' tab to grab the reading material, then return to 'Trắc nghiệm'
        reading_tab = page.get_by_role("button", name="Bài đọc")
        quiz_tab = page.get_by_role("button", name="Trắc nghiệm")
        if await reading_tab.count() > 0:
            try:
                if await reading_tab.first.is_visible() and await reading_tab.first.is_enabled():
                    await reading_tab.first.click(timeout=2500)
                    try:
                        await page.locator("iframe[src*='reading-html']").first.wait_for(state="attached", timeout=3500)
                        await page.wait_for_timeout(450)
                    except Exception:
                        await page.wait_for_timeout(350)
                    r_frame = self._get_reading_frame(page)
                    ctx = ""
                    if r_frame is not None:
                        try:
                            ctx = await r_frame.evaluate(_EXTRACT_READING_TEXT_JS)
                        except Exception:
                            ctx = ""
                    if not ctx or len(ctx.strip()) < 80:
                        ctx = await page.evaluate(_EXTRACT_READING_TEXT_JS)
                    if await quiz_tab.count() > 0 and await quiz_tab.first.is_visible() and await quiz_tab.first.is_enabled():
                        await quiz_tab.first.click(timeout=2500)
                        await page.wait_for_timeout(450)
                    if ctx and len(ctx.strip()) >= 80:
                        logger.info(f"Rikkei LMS Stage 3 [Quiz]: hydrated {len(ctx)} chars of reading context from Bài đọc tab.")
                        return ctx.strip()
            except Exception as e:
                logger.debug(f"Quiz reading_context hydration note: {e}")
        return ""

    async def _wait_for_quiz_dom_ready(self, page: Any, run: TaskRun) -> Dict[str, Any]:
        """Waits up to 12s for Rikkei Quiz React state to mount options, start button, or passed state."""
        max_polls = 30 if self.human_pacing else 10
        for _ in range(max_polls):
            if await self._wait_if_paused_or_cancelled(run):
                return {"cancelled": True}

            # Click start button if Quiz shows an intro gate ('Bắt đầu làm bài' / 'Bắt đầu kiểm tra')
            start_btn = page.locator(
                "button:has-text('Bắt đầu làm'), button:has-text('Bắt đầu kiểm tra'), button:has-text('Làm bài ngay')"
            ).first
            try:
                if await start_btn.count() > 0 and await start_btn.is_visible() and await start_btn.is_enabled():
                    await start_btn.click(timeout=3000)
                    await page.wait_for_timeout(400)
            except Exception:
                pass

            q_probe = await page.evaluate(_EXTRACT_QUIZ_CURRENT_JS)
            opts = (q_probe.get("options") or []) if isinstance(q_probe, dict) else []
            body_text = await page.evaluate("() => document.body?.innerText || ''")
            can_complete, _ = await self._is_button_enabled(page, "Hoàn thành bài học")
            has_single_blocks = await page.locator("[data-question-index], .quiz-question").count() > 0
            already_passed = (
                can_complete
                or "Đạt yêu cầu" in body_text
                or "Đã đạt — làm lại để ôn tập" in body_text
                or "Qua màn!" in body_text
            )
            if already_passed or len(opts) >= 2 or has_single_blocks:
                return {
                    "ready": True,
                    "already_passed": already_passed,
                    "options_count": len(opts),
                    "total_num": q_probe.get("total_num") if isinstance(q_probe, dict) else None,
                }
            if await self._wait_if_paused_or_cancelled(run, sleep_sec=0.4):
                return {"cancelled": True}
        return {"ready": False, "already_passed": False, "options_count": 0, "total_num": None}

    async def _finalize_passed_quiz(
        self,
        page: Any,
        run: TaskRun,
        quiz_attempts: int,
        strict_audit: bool,
        can_advance_next_lesson: bool,
    ) -> Dict[str, Any]:
        """Clicks 'Hoàn thành bài học' (modal dialog first, then footer) -> 'Qua màn!' -> 'Bài tiếp theo →'."""
        if await self._paced_sleep(run, live_sec=1.2, fast_sec=0.1):
            return {"ok": False, "cancelled": True}

        # 1) Prefer 'Hoàn thành bài học' inside the 100% result [role='dialog'] modal so backdrop never blocks click
        clicked_complete = False
        dialog_complete = page.locator("[role='dialog'] button:has-text('Hoàn thành bài học')").first
        try:
            if await dialog_complete.count() > 0 and await dialog_complete.is_visible() and await dialog_complete.is_enabled():
                await dialog_complete.click(timeout=5000)
                clicked_complete = True
                logger.info("Rikkei LMS Stage 3 [Quiz]: clicked 'Hoàn thành bài học' inside result dialog modal.")
                await page.wait_for_timeout(400)
        except Exception as e:
            logger.debug(f"Dialog complete click note: {e}")

        # 2) Fallback / follow-up: footer 'Hoàn thành bài học 🎉' if 'Qua màn!' is not open yet
        body_after = await page.evaluate("() => document.body?.innerText || ''")
        if "Qua màn!" not in body_after:
            can_complete, complete_btn = await self._is_button_enabled(page, "Hoàn thành bài học")
            if can_complete and not clicked_complete:
                try:
                    await complete_btn.click(timeout=5000)
                    logger.info("Rikkei LMS Stage 3 [Quiz]: clicked footer 'Hoàn thành bài học'.")
                    await page.wait_for_timeout(350)
                except Exception as e:
                    logger.debug(f"Footer complete click note: {e}")

        # Wait up to 4s for 'Qua màn!' / 'Bài tiếp theo →' modal to appear
        for _ in range(10):
            next_probe = page.locator("button:has-text('Bài tiếp theo')").first
            if await next_probe.count() > 0 and await next_probe.is_visible():
                break
            await page.wait_for_timeout(250)

        clicked_next = False
        if can_advance_next_lesson:
            next_lesson_btn = page.locator("button:has-text('Bài tiếp theo')").first
            if await next_lesson_btn.count() > 0 and await next_lesson_btn.is_visible() and await next_lesson_btn.is_enabled():
                prev_url = page.url
                if await self._paced_sleep(run, live_sec=1.5, fast_sec=0.1):
                    return {"ok": False, "cancelled": True}
                await next_lesson_btn.click(timeout=5000)
                logger.info("Rikkei LMS Stage 3 [Quiz]: clicked 'Bài tiếp theo →'.")
                for _ in range(12):
                    await page.wait_for_timeout(250)
                    if page.url != prev_url:
                        break
                clicked_next = True

        return {
            "ok": True,
            "passed": True,
            "quiz_attempts": quiz_attempts,
            "has_next_lesson": clicked_next,
            "strict_audit_used": strict_audit,
        }

    async def _run_quiz_stage(
        self,
        page: Any,
        params: RikkeiELearningSchema,
        run: TaskRun,
        reading_context: str,
        can_advance_next_lesson: bool,
    ) -> Dict[str, Any]:
        """Stage 3: Wait for Quiz DOM, hydrate reading_context, solve MCQs via jump/Câu sau -> Nộp đáp án -> 100% modal."""
        logger.info(f"Rikkei LMS Stage 3 [Quiz] starting ({page.url})")
        boundary = await self._check_auth_boundary(page)
        if boundary:
            return boundary

        if await self._wait_if_paused_or_cancelled(run):
            return {"ok": False, "cancelled": True}

        # Hydrate reading_context if we skipped Reading (resumed directly at >= 67%)
        if not (reading_context or "").strip():
            reading_context = await self._hydrate_reading_context_for_quiz(page, run)

        quiz_tab = page.get_by_role("button", name="Trắc nghiệm")
        if await quiz_tab.count() > 0:
            try:
                if await quiz_tab.first.is_visible() and await quiz_tab.first.is_enabled():
                    await quiz_tab.first.click(timeout=2500)
                    await page.wait_for_timeout(500)
            except Exception:
                pass

        ready_info = await self._wait_for_quiz_dom_ready(page, run)
        if ready_info.get("cancelled"):
            return {"ok": False, "cancelled": True}
        if ready_info.get("already_passed"):
            logger.info("Rikkei LMS Stage 3 [Quiz]: quiz is already passed; finalizing lesson.")
            return await self._finalize_passed_quiz(
                page, run, quiz_attempts=0, strict_audit=False, can_advance_next_lesson=can_advance_next_lesson
            )

        wrong_history: Dict[int, List[str]] = {}
        quiz_attempts = 0

        for attempt_num in range(1, 4):
            if await self._wait_if_paused_or_cancelled(run):
                return {"ok": False, "cancelled": True}
            boundary = await self._check_auth_boundary(page)
            if boundary:
                return boundary

            ready_loop = await self._wait_for_quiz_dom_ready(page, run)
            if ready_loop.get("cancelled"):
                return {"ok": False, "cancelled": True}
            if ready_loop.get("already_passed"):
                return await self._finalize_passed_quiz(
                    page, run, quiz_attempts=quiz_attempts, strict_audit=False, can_advance_next_lesson=can_advance_next_lesson
                )

            body_text = await page.evaluate("() => document.body?.innerText || ''")
            att_match = re.search(r"Số lượt còn lại\s*:\s*(\d+)\s*/\s*(\d+)", body_text, re.IGNORECASE)
            attempts_left = int(att_match.group(1)) if att_match else max(1, 4 - attempt_num)

            # Enforce manual submit gate or last-attempt stop guard
            if not params.allow_auto_submit or (params.stop_on_last_quiz_attempt and attempts_left <= 1):
                reason = "last_attempt_guard" if (params.stop_on_last_quiz_attempt and attempts_left <= 1) else "manual_submit_gate"
                return {
                    "ok": True,
                    "awaiting_confirmation": True,
                    "reason": reason,
                    "attempts_left": attempts_left,
                    "quiz_attempts": quiz_attempts,
                    "url": page.url,
                }

            strict_audit = attempts_left <= 1
            quiz_attempts = attempt_num
            selected_choices: Dict[int, str] = {}

            # Detect paginated question jump buttons via aria-label / title / innerText / numeric jump pills
            q_buttons = await page.evaluate(
                r"""
                () => {
                    const btns = Array.from(document.querySelectorAll("button, [role='button']")).filter(b => {
                        const r = b.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) return false;
                        if (b.closest("header, nav, footer, [role='contentinfo'], complementary, aside")) return false;
                        const label = (
                            b.getAttribute("aria-label")
                            || b.getAttribute("title")
                            || b.innerText
                            || b.textContent
                            || ""
                        ).replace(/\s+/g, " ").trim();
                        if (/^Câu\s+\d+$/i.test(label)) return true;
                        const txt = (b.innerText || b.textContent || "").trim();
                        if (/^\d{1,2}$/.test(txt) && r.width <= 68 && r.height <= 68) {
                            const pTxt = (b.parentElement?.innerText || "").replace(/\s+/g, " ").trim();
                            if (/^1(?:\s+\d+){1,19}$/.test(pTxt)) return true;
                        }
                        return false;
                    });
                    btns.forEach((b, i) => b.setAttribute("data-jarvis-qnav", String(i)));
                    return btns.map((b, i) => (
                        b.getAttribute("aria-label")
                        || b.getAttribute("title")
                        || b.innerText
                        || `Câu ${i + 1}`
                    ).replace(/\s+/g, " ").trim());
                }
                """
            )

            counter_m = re.search(r"Câu\s+(\d+)\s*/\s*(\d+)", body_text, re.IGNORECASE)
            total_questions = len(q_buttons) if q_buttons else (int(counter_m.group(2)) if counter_m else 0)

            logger.info(
                f"Rikkei LMS Stage 3 [Quiz] attempt {attempt_num} (attempts_left={attempts_left}): "
                f"detected total_questions={total_questions} (jump_buttons={len(q_buttons)})."
            )

            if total_questions > 0:
                # Ensure we start on Question 1
                if q_buttons:
                    try:
                        await page.locator("[data-jarvis-qnav='0']").first.click(timeout=3500)
                        await page.wait_for_timeout(180)
                    except Exception:
                        pass
                else:
                    for _ in range(total_questions):
                        prev_q = page.locator("button:has-text('Câu trước')").first
                        if await prev_q.count() > 0 and await prev_q.is_visible() and await prev_q.is_enabled():
                            await prev_q.click(timeout=2500)
                            await page.wait_for_timeout(120)
                        else:
                            break

                for q_idx in range(total_questions):
                    if await self._wait_if_paused_or_cancelled(run):
                        return {"ok": False, "cancelled": True}

                    # If jump button exists and counter isn't on q_idx + 1, click jump button directly
                    q_data = await page.evaluate(_EXTRACT_QUIZ_CURRENT_JS)
                    cur_num = q_data.get("current_num") if isinstance(q_data, dict) else None
                    if q_buttons and cur_num is not None and cur_num != q_idx + 1:
                        try:
                            await page.locator(f"[data-jarvis-qnav='{q_idx}']").first.click(timeout=3500)
                            await page.wait_for_timeout(180)
                            q_data = await page.evaluate(_EXTRACT_QUIZ_CURRENT_JS)
                        except Exception:
                            pass

                    if await self._paced_sleep(run, live_sec=1.1, fast_sec=0.06):
                        return {"ok": False, "cancelled": True}

                    options = (q_data.get("options") or []) if isinstance(q_data, dict) else []
                    question = ((q_data.get("question") or "") if isinstance(q_data, dict) else "") or f"Câu {q_idx + 1}"
                    if not options:
                        logger.warning(f"Rikkei LMS Stage 3 [Quiz]: no options found on Q{q_idx + 1}, retrying extract...")
                        await page.wait_for_timeout(350)
                        q_data = await page.evaluate(_EXTRACT_QUIZ_CURRENT_JS)
                        options = (q_data.get("options") or []) if isinstance(q_data, dict) else []
                        question = ((q_data.get("question") or "") if isinstance(q_data, dict) else "") or f"Câu {q_idx + 1}"
                    if not options:
                        continue

                    logger.info(
                        f"Rikkei LMS Stage 3 [Quiz]: solving Q{q_idx + 1}/{total_questions} -> '{question[:100]}'"
                    )
                    solver_res = await self.solver.solve_mcq_quiz(
                        question=question,
                        options=options,
                        reading_context=reading_context,
                        wrong_history=list(wrong_history.get(q_idx, [])) or None,
                        strict_audit=strict_audit,
                    )
                    choice = str(solver_res.get("choice", "A")).strip().upper()[:1]
                    if choice not in ("A", "B", "C", "D"):
                        choice = "A"
                    selected_choices[q_idx] = choice

                    # Re-stamp attributes if React's countdown timer re-rendered the DOM during the async LLM call
                    letter_loc = page.locator(f"[data-jarvis-quiz-letter='{choice}']").first
                    if await letter_loc.count() == 0:
                        await page.evaluate(_EXTRACT_QUIZ_CURRENT_JS)
                        letter_loc = page.locator(f"[data-jarvis-quiz-letter='{choice}']").first
                    if await letter_loc.count() > 0 and await letter_loc.is_visible():
                        await letter_loc.click(timeout=4000)
                    else:
                        opt_idx = next(
                            (i for i, opt in enumerate(options) if re.match(rf"^{choice}(?:[\.\:\)\s]|$)", opt.strip(), re.IGNORECASE)),
                            min("ABCD".index(choice), len(options) - 1),
                        )
                        await page.locator(f"[data-jarvis-quiz-opt='{opt_idx}']").first.click(timeout=4000)
                    logger.info(f"Rikkei LMS Stage 3 [Quiz]: selected '{choice}' for Q{q_idx + 1}.")

                    if await self._paced_sleep(run, live_sec=1.0, fast_sec=0.08):
                        return {"ok": False, "cancelled": True}

                    # Advance to next question via Rikkei's 'Câu sau' / 'Câu tiếp' button (or jump button fallback)
                    if q_idx + 1 < total_questions:
                        next_q_btn = page.locator("button:has-text('Câu sau'), button:has-text('Câu tiếp')").first
                        advanced = False
                        try:
                            if await next_q_btn.count() > 0 and await next_q_btn.is_visible() and await next_q_btn.is_enabled():
                                await next_q_btn.click(timeout=3500)
                                advanced = True
                        except Exception:
                            advanced = False
                        if not advanced and q_idx + 1 < len(q_buttons):
                            try:
                                await page.locator(f"[data-jarvis-qnav='{q_idx + 1}']").first.click(timeout=3500)
                                advanced = True
                            except Exception:
                                pass
                        await page.wait_for_timeout(180)
            else:
                # Single-page quiz fallback: solve all visible question blocks
                blocks = await page.evaluate(
                    r"""
                    () => {
                        const qEls = Array.from(document.querySelectorAll("[data-question-index], .quiz-question"));
                        return qEls.map((el, idx) => {
                            el.setAttribute("data-jarvis-qblock", String(idx));
                            const opts = Array.from(el.querySelectorAll("button, [role='button']")).filter(b => {
                                const t = (b.innerText || b.textContent || "").trim();
                                return /^[A-D][\.\:\)\s]/.test(t) || /^[A-D]$/.test(t);
                            });
                            opts.forEach((b, oi) => b.setAttribute("data-jarvis-qblock-opt", `${idx}_${oi}`));
                            const qText = (el.querySelector("h3, h4, p, pre, .question-text")?.innerText || el.innerText || "").trim();
                            return { question: qText, options: opts.map(b => (b.innerText || b.textContent || "").trim()) };
                        });
                    }
                    """
                )
                for q_idx, blk in enumerate(blocks):
                    options = blk.get("options") or []
                    if not options:
                        continue
                    solver_res = await self.solver.solve_mcq_quiz(
                        question=blk.get("question") or f"Câu {q_idx + 1}",
                        options=options,
                        reading_context=reading_context,
                        wrong_history=list(wrong_history.get(q_idx, [])) or None,
                        strict_audit=strict_audit,
                    )
                    choice = str(solver_res.get("choice", "A")).strip().upper()[:1]
                    if choice not in ("A", "B", "C", "D"):
                        choice = "A"
                    selected_choices[q_idx] = choice
                    opt_idx = next(
                        (i for i, opt in enumerate(options) if re.match(rf"^{choice}(?:[\.\:\)\s]|$)", opt.strip(), re.IGNORECASE)),
                        min("ABCD".index(choice), len(options) - 1),
                    )
                    await page.locator(f"[data-jarvis-qblock-opt='{q_idx}_{opt_idx}']").first.click(timeout=4000)
                    await page.wait_for_timeout(80)

            if not selected_choices:
                logger.warning(f"Rikkei LMS Stage 3 [Quiz] attempt {attempt_num}: 0 questions answered (DOM not ready).")
                await page.wait_for_timeout(600)
                continue

            # Ensure we are on the final question so Rikkei's 'Nộp đáp án' button replaces 'Câu sau'
            submit_quiz = page.locator("button:has-text('Nộp đáp án'), button:has-text('Nộp bài')").first
            if (await submit_quiz.count() == 0 or not await submit_quiz.is_visible()) and q_buttons:
                try:
                    await page.locator(f"[data-jarvis-qnav='{len(q_buttons) - 1}']").first.click(timeout=3000)
                    await page.wait_for_timeout(200)
                except Exception:
                    pass

            if await self._paced_sleep(run, live_sec=1.2, fast_sec=0.08):
                return {"ok": False, "cancelled": True}

            # Click 'Nộp đáp án'
            clicked_quiz_submit = False
            submit_candidates = page.locator("button:has-text('Nộp đáp án'), button:has-text('Nộp bài')")
            for s_i in range(await submit_candidates.count()):
                cand = submit_candidates.nth(s_i)
                try:
                    if await cand.is_visible() and await cand.is_enabled():
                        await cand.click(timeout=5000)
                        clicked_quiz_submit = True
                        logger.info(f"Rikkei LMS Stage 3 [Quiz] attempt {attempt_num}: clicked 'Nộp đáp án', waiting for result...")
                        break
                except Exception:
                    continue

            # Handle optional confirm modal if Rikkei ever asks 'Xác nhận nộp'
            await page.wait_for_timeout(250)
            confirm_sub = page.locator("[role='dialog'] button:has-text('Xác nhận'), [role='dialog'] button:has-text('Nộp')").first
            try:
                if await confirm_sub.count() > 0 and await confirm_sub.is_visible() and await confirm_sub.is_enabled():
                    await confirm_sub.click(timeout=3000)
            except Exception:
                pass

            # Poll up to 12s for Quiz grading result / [role='dialog'] 100% modal
            quiz_passed = False
            if clicked_quiz_submit:
                poll_limit = 28 if self.human_pacing else 8
                for _ in range(poll_limit):
                    if await self._wait_if_paused_or_cancelled(run):
                        return {"ok": False, "cancelled": True}
                    dialog_complete = page.locator("[role='dialog'] button:has-text('Hoàn thành bài học')").first
                    dialog_open = await page.locator("[role='dialog']").count() > 0
                    can_complete, _ = await self._is_button_enabled(page, "Hoàn thành bài học")
                    post_text = await page.evaluate("() => document.body?.innerText || ''")
                    if (
                        (await dialog_complete.count() > 0 and await dialog_complete.is_visible())
                        or can_complete
                        or "Đạt yêu cầu" in post_text
                        or "Đã đạt — làm lại để ôn tập" in post_text
                        or ("100%" in post_text and "Chưa đạt" not in post_text and ("Đúng" in post_text or "Đạt" in post_text))
                    ):
                        quiz_passed = True
                        break
                    if "Chưa đạt" in post_text or (dialog_open and ("Làm lại" in post_text or "Thử lại" in post_text or "Đóng" in post_text)):
                        break
                    await page.wait_for_timeout(350)

            if quiz_passed:
                return await self._finalize_passed_quiz(
                    page,
                    run,
                    quiz_attempts=quiz_attempts,
                    strict_audit=strict_audit,
                    can_advance_next_lesson=can_advance_next_lesson,
                )

            # Not 100% yet -> record wrong answers into wrong_history per question
            wrong_indices = await page.evaluate(
                r"""
                () => {
                    const wrong = [];
                    const navs = Array.from(document.querySelectorAll("[data-jarvis-qnav]"));
                    navs.forEach((btn, idx) => {
                        const cls = (btn.className || "").toLowerCase();
                        const st = (btn.getAttribute("data-status") || "").toLowerCase();
                        const txt = (btn.innerText || "").toLowerCase();
                        if (cls.includes("wrong") || cls.includes("incorrect") || cls.includes("error") || cls.includes("red")
                            || st === "wrong" || st === "incorrect" || txt.includes("✗") || txt.includes("sai")) {
                            wrong.push(idx);
                        }
                    });
                    if (wrong.length === 0) {
                        const body = document.body?.innerText || "";
                        const matches = body.matchAll(/Câu\s+(\d+)\s*[:\-]?\s*(?:Sai|Chưa đúng|Incorrect)/gi);
                        for (const m of matches) {
                            wrong.push(Math.max(0, parseInt(m[1], 10) - 1));
                        }
                    }
                    return wrong;
                }
                """
            )
            targets = wrong_indices if wrong_indices else list(selected_choices.keys())
            for q_idx in targets:
                ch = selected_choices.get(q_idx)
                if ch:
                    hist = wrong_history.setdefault(q_idx, [])
                    if ch not in hist:
                        hist.append(ch)

            # Dismiss result dialog modal ('Làm lại' / 'Thử lại' / 'Đóng') and start retry attempt cleanly
            dialog_retry = page.locator("[role='dialog'] button:has-text('Làm lại'), [role='dialog'] button:has-text('Thử lại')").first
            if await dialog_retry.count() > 0 and await dialog_retry.is_visible() and await dialog_retry.is_enabled():
                await dialog_retry.click(timeout=4000)
                await page.wait_for_timeout(300)
            else:
                dialog_close = page.locator("[role='dialog'] button:has-text('Đóng')").first
                if await dialog_close.count() > 0 and await dialog_close.is_visible() and await dialog_close.is_enabled():
                    await dialog_close.click(timeout=3000)
                    await page.wait_for_timeout(250)
                retry_btn = page.locator("button:has-text('Làm lại'), button:has-text('Thử lại')").first
                if await retry_btn.count() > 0 and await retry_btn.is_visible() and await retry_btn.is_enabled():
                    await retry_btn.click(timeout=4000)
                    await page.wait_for_timeout(250)

        return {
            "ok": False,
            "quiz_attempts": quiz_attempts,
            "error": "Quiz did not reach 100% within available attempts.",
        }

    def _append_run_log(self, record: Dict[str, Any]) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    async def _emit_notify(self, on_notify: Optional[Callable[[str], Any]], message: str) -> None:
        if not on_notify:
            return
        try:
            maybe = on_notify(message)
            if asyncio.iscoroutine(maybe):
                await maybe
        except Exception as e:
            logger.debug(f"on_notify callback ignored error: {e}")

    async def run(
        self,
        params: RikkeiELearningSchema,
        task_id: Optional[str] = None,
        on_notify: Optional[Callable[[str], Any]] = None,
    ) -> Dict[str, Any]:
        """Executes up to params.max_lessons Rikkei LMS lessons end-to-end."""
        tid = task_id or f"lms_{uuid.uuid4().hex[:8]}"
        goal_label = params.course_name or params.lesson_url or "Rikkei E-Learning"
        run = TaskRun(task_id=tid, goal=f"Rikkei LMS: {goal_label}", total_units=params.max_lessons * 3)
        self.engine._active_runs[tid] = run
        self.engine._sync_hud_tasks()

        # Always read TeamMemory before every run
        _ = self.team_memory.read()

        page = None
        lessons_report: List[Dict[str, Any]] = []
        result: Dict[str, Any] = {
            "ok": False,
            "task_id": tid,
            "lessons_completed": 0,
            "lessons": lessons_report,
            "url": params.lesson_url or self.base_url,
        }

        try:
            page = await self.bridge.acquire_task_page(
                tid,
                url_hint=params.lesson_url or self.base_url,
                steal_focus=False,
            )

            start_res = await self.resolve_starting_lesson(page, params, run)
            if not start_res.get("ok"):
                result.update(start_res)
                if start_res.get("cancelled"):
                    run.status = "cancelled"
                return result

            for lesson_idx in range(params.max_lessons):
                if await self._wait_if_paused_or_cancelled(run):
                    run.status = "cancelled"
                    result.update({"ok": False, "cancelled": True, "url": page.url})
                    return result

                lesson_title = ""
                try:
                    lesson_title = (await page.title()) or f"Lesson {lesson_idx + 1}"
                except Exception:
                    lesson_title = f"Lesson {lesson_idx + 1}"

                # Wait for Next.js/React SPA to hydrate progress_pct & active stage before deciding which stages to skip
                lstate = await self._wait_for_lesson_hydrated(page, run, timeout_sec=12.0)
                if lstate.get("cancelled"):
                    run.status = "cancelled"
                    result.update({"ok": False, "cancelled": True, "url": page.url})
                    return result
                if lstate.get("boundary_result"):
                    result.update(lstate["boundary_result"])
                    return result
                prog_pct = lstate.get("progress_pct")
                active_stage = lstate.get("active_stage", "unknown")
                logger.info(
                    f"Rikkei LMS Lesson {lesson_idx + 1} state: progress={prog_pct}%, "
                    f"active_stage={active_stage}, modal_next={lstate.get('modal_next_visible')}, "
                    f"complete_enabled={lstate.get('complete_lesson_enabled')}"
                )

                # Case A: 'Qua màn!' modal already open -> advance immediately
                if lstate.get("modal_next_visible"):
                    next_btn = page.locator("button:has-text('Bài tiếp theo')").first
                    has_next = False
                    if lesson_idx + 1 < params.max_lessons and await next_btn.count() > 0:
                        await next_btn.click(timeout=5000)
                        await page.wait_for_timeout(350)
                        has_next = True
                    lessons_report.append(
                        {"index": lesson_idx + 1, "title": lesson_title, "completed": True, "video_retries": 0, "popups_answered": 0, "reading_rounds": 0, "quiz_attempts": 0, "first_pass": True}
                    )
                    result["lessons_completed"] = len(lessons_report)
                    result["url"] = page.url
                    if not has_next:
                        break
                    continue

                # Case B: Lesson already 100% -> click 'Hoàn thành bài học' -> next lesson
                if lstate.get("complete_lesson_enabled") or (prog_pct is not None and prog_pct >= 100):
                    if lstate.get("complete_lesson_enabled"):
                        await page.locator("button:has-text('Hoàn thành bài học')").first.click(timeout=5000)
                        await page.wait_for_timeout(300)
                    next_btn = page.locator("button:has-text('Bài tiếp theo')").first
                    has_next = False
                    if lesson_idx + 1 < params.max_lessons and await next_btn.count() > 0 and await next_btn.is_visible() and await next_btn.is_enabled():
                        await next_btn.click(timeout=5000)
                        await page.wait_for_timeout(350)
                        has_next = True
                    lessons_report.append(
                        {"index": lesson_idx + 1, "title": lesson_title, "completed": True, "video_retries": 0, "popups_answered": 0, "reading_rounds": 0, "quiz_attempts": 0, "first_pass": True}
                    )
                    result["lessons_completed"] = len(lessons_report)
                    result["url"] = page.url
                    if not has_next:
                        break
                    continue

                skip_video = (prog_pct is not None and prog_pct >= 33) or active_stage in ("reading", "quiz")
                skip_reading = (prog_pct is not None and prog_pct >= 67) or active_stage == "quiz"

                # Stage 1: Video (skip if already >= 33% or on Reading/Quiz)
                if skip_video:
                    logger.info(f"Rikkei LMS Lesson {lesson_idx + 1}: skipping Stage 1 [Video] (progress={prog_pct}%, active={active_stage}).")
                    v_res = {"ok": True, "video_retries": 0, "popups_answered": 0, "skipped": True}
                else:
                    run.progress_text = f"Lesson {lesson_idx + 1}: Video"
                    self.engine._sync_hud_tasks()
                    v_res = await self._run_video_stage(page, params, run, lesson_title)
                    if not v_res.get("ok"):
                        result.update(v_res)
                        result["url"] = page.url
                        if v_res.get("cancelled"):
                            run.status = "cancelled"
                        return result
                run.completed_units += 1
                self.engine._sync_hud_tasks()

                # Stage 2: Reading (skip if already >= 67% or on Quiz)
                if skip_reading:
                    logger.info(f"Rikkei LMS Lesson {lesson_idx + 1}: skipping Stage 2 [Reading] (progress={prog_pct}%, active={active_stage}).")
                    r_res = {"ok": True, "reading_context": "", "reading_rounds": 0, "skipped": True}
                else:
                    run.progress_text = f"Lesson {lesson_idx + 1}: Reading"
                    self.engine._sync_hud_tasks()
                    r_res = await self._run_reading_stage(page, params, run)
                    if not r_res.get("ok"):
                        result.update(r_res)
                        result["url"] = page.url
                        if r_res.get("cancelled"):
                            run.status = "cancelled"
                        return result
                run.completed_units += 1
                self.engine._sync_hud_tasks()

                # Stage 3: Quiz
                run.progress_text = f"Lesson {lesson_idx + 1}: Quiz"
                self.engine._sync_hud_tasks()
                q_res = await self._run_quiz_stage(
                    page,
                    params,
                    run,
                    reading_context=r_res.get("reading_context", ""),
                    can_advance_next_lesson=(lesson_idx + 1 < params.max_lessons),
                )
                if q_res.get("awaiting_confirmation"):
                    result.update(q_res)
                    result["lessons_completed"] = len(lessons_report)
                    result["url"] = page.url
                    return result
                if not q_res.get("ok"):
                    result.update(q_res)
                    result["url"] = page.url
                    if q_res.get("cancelled"):
                        run.status = "cancelled"
                    return result

                run.completed_units += 1
                self.engine._sync_hud_tasks()

                v_retries = int(v_res.get("video_retries", 0))
                r_rounds = int(r_res.get("reading_rounds", 1))
                q_attempts = int(q_res.get("quiz_attempts", 1))
                lessons_report.append(
                    {
                        "index": lesson_idx + 1,
                        "title": lesson_title,
                        "completed": True,
                        "video_retries": v_retries,
                        "popups_answered": int(v_res.get("popups_answered", 0)),
                        "reading_rounds": r_rounds,
                        "quiz_attempts": q_attempts,
                        "first_pass": (v_retries == 0 and r_rounds <= 1 and q_attempts <= 1),
                    }
                )
                result["lessons_completed"] = len(lessons_report)
                result["url"] = page.url

                if not q_res.get("has_next_lesson"):
                    break

            result["ok"] = True
            return result

        finally:
            run.status = "completed" if run.status == "running" else run.status
            self.engine._active_runs.pop(tid, None)
            self.engine._sync_hud_tasks()

            # Persist structured telemetry and TeamMemory
            log_record = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "task_id": tid,
                "ok": bool(result.get("ok")),
                "status": run.status,
                "boundary": result.get("boundary"),
                "awaiting_confirmation": bool(result.get("awaiting_confirmation", False)),
                "lessons_completed": result.get("lessons_completed", 0),
                "lessons": lessons_report,
                "url": result.get("url", ""),
            }
            try:
                self._append_run_log(log_record)
                self.team_memory.record_run_summary(log_record)
            except Exception as e:
                logger.warning(f"Failed to write LMS run telemetry/memory: {e}")

            if on_notify:
                summary_msg = (
                    f"Rikkei LMS [{tid}]: ok={result.get('ok')} | "
                    f"lessons={result.get('lessons_completed', 0)} | "
                    f"boundary={result.get('boundary') or 'none'}"
                )
                await self._emit_notify(on_notify, summary_msg)

            try:
                await self.bridge.release_task_page(tid, close_tab=False)
            except Exception as e:
                logger.debug(f"release_task_page note: {e}")
