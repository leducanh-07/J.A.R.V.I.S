"""
J.A.R.V.I.S. 3.x Universal Cognitive LMS Agent (AXTree Observe -> Reason -> Act -> Verify)
Mirrors Antigravity's Chrome DevTools Browser Subagent workflow to autonomously complete
courses and lessons on ANY web LMS (Rikkei LMS, PTTC1 Moodle, Coursera, Canvas, generic LMS).

Architecture:
- Perception: Chrome CDP `Accessibility.getFullAXTree` via `CDPAXTreeEngine` (never relies on
  fragile CSS selectors or stale injected `data-*` attributes).
- Reasoning: Hybrid Cloud (`gemini-2.5-flash`) with local `qwen2.5:7b` fallback, grounded in
  domain playbooks (Rikkei LMS / PTTC1 Moodle / Generic).
- Execution: Atomic CDP actions (`click`, `type_text`, `scroll`, `press_key`, `navigate`, `wait`)
  combined with efficient Sub-Skills (`watch_video_2x`, `read_article_paced`, `solve_question`,
  `scan_moodle_course_index`) and post-action AXTree state diff verification.
- Guardrails: Never bypass Login/CAPTCHA, never seek locked videos, skip `mod_assign`/BTVN by
  default, enforce human pacing on live sites, and honor pause/cancel kill-switch in <= 0.2s.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from jarvis.browser.axtree_engine import AXSnapshot, CDPAXTreeEngine
from jarvis.browser.cdp_bridge import browser_bridge
from jarvis.browser.rikkei_lms_runner import (
    TeamMemory,
    _EXTRACT_READING_TEXT_JS,
    _SCROLL_STEP_JS,
)
from jarvis.core.model_router import ModelRouter, model_router
from jarvis.core.task_engine import TaskRun, task_engine
from jarvis.modules.lms_question_solver import LMSQuestionSolver
from jarvis.schemas.lms import UniversalLMSSchema

logger = logging.getLogger("jarvis.browser.universal_lms")

_RIKKEI_PLAYBOOK_BRIEF = (
    "RIKKEI LMS RULES (lms-student.rikkei.edu.vn):\n"
    "- Each lesson has 3 stages: Video (0%->33%), Bài đọc (33%->67%), Trắc nghiệm (67%->100%).\n"
    "- Course URL (/courses/<id>) without /lessons/: expand target Buổi N -> open first incomplete Lesson under 'Trước buổi học' (skip Mindmap/Trong buổi học/Sau buổi học).\n"
    "- Video stage: call `watch_video_2x` sub-skill (NEVER seek video; auto-resumes if paused; solves pop-up quizzes).\n"
    "- Bài đọc stage: call `solve_current_reading_axtree` sub-skill (scrolls >= 90% with human pacing, solves all non-passed open-ended questions, submits, waits for AI grading, and clicks 'Hoàn thành chặng').\n"
    "- Trắc nghiệm stage (Quiz 100% required): ALWAYS call `solve_current_quiz_axtree` sub-skill directly! It reads all questions via AXTree, runs the Python sandbox verifier for code-output questions, clicks options with React self-healing, submits, handles the 100% `[IN_DIALOG]` modal -> 'Hoàn thành bài học' -> 'Qua màn!'.\n"
    "- After 'Qua màn!': if items_completed < max_items and 'Bài tiếp theo' button exists, click 'Bài tiếp theo'; otherwise return `done`."
)

_MOODLE_PTTC1_PLAYBOOK_BRIEF = (
    "PTTC1 MOODLE RULES (lms.pttc1.edu.vn — Moodle 4.x Edwiser RemUI):\n"
    "- Use `scan_moodle_course_index` on course/view.php to read .courseindex-item[data-for='cm'] (.completion_incomplete). ALWAYS skip `mod_assign` (Bài tập quá trình / Bài tập thu hoạch) when skip_assignments=True.\n"
    "- mod_videotime / mod_resource / mod_folder: open URL; if manual completion button ('Đánh dấu đã hoàn thành') is visible, click it; then return to course/view.php.\n"
    "- mod_forum (Diễn đàn tham luận): if requires 'Bắt đầu các cuộc thảo luận: 1', click 'Thêm Một Chủ Đề Thảo Luận Mới', type subject + concise academic summary into TinyMCE textbox uid, submit. Then open own thread, click 'Phúc Đáp', type '1', submit, and WAIT for AJAX confirmation before leaving!\n"
    "- Sequential unlocking: after completing a forum/chapter, always re-scan course index to pick newly unlocked chapters.\n"
    "- mod_quiz: check attempts_left; answer all questions via `solve_question(kind='mcq')` (if a choice says deleted/broken bank item, pick any valid radio without crashing), click 'Kết thúc bài làm' -> 'Nộp bài và kết thúc' -> confirm modal."
)

_GENERIC_LMS_PLAYBOOK_BRIEF = (
    "GENERIC WEB LMS RULES:\n"
    "- Inspect the full AXTree to find the current incomplete lesson, stage, video, reading, forum, or quiz.\n"
    "- NEVER bypass login or CAPTCHA (emit `need_human`). NEVER seek/scrub locked video players.\n"
    "- Use `solve_question` for academic questions, verify every action changed page state, and stop cleanly with `done` when the target goal is achieved."
)

_PLANNER_SYSTEM_PROMPT = (
    "You are J.A.R.V.I.S. Universal Web/LMS Cognitive Agent operating Chrome via Accessibility Tree (AXTree).\n"
    "You see the exact live AXTree of the current page with `uid`s, dialog flags (`[IN_DIALOG]`), disabled flags, and action history.\n"
    "Choose the SINGLE best next action to make progress toward the user's GOAL.\n"
    "ALWAYS return strict JSON ONLY (no markdown fences) with schema:\n"
    '{"action": "click|type_text|scroll|press_key|navigate|wait|watch_video_2x|read_article_paced|solve_current_reading_axtree|solve_current_quiz_axtree|scan_moodle_course_index|solve_question|need_human|done", '
    '"uid": "<optional uid from AXTree>", '
    '"text": "<for type_text or reason>", '
    '"url": "<for navigate>", '
    '"key": "<for press_key>", '
    '"direction": "down|up", '
    '"seconds": 2, '
    '"kind": "reading|mcq|popup|forum", '
    '"question": "<for solve_question>", '
    '"options": ["..."], '
    '"thought": "<1 concise sentence explaining why>"}\n'
    "RULES:\n"
    "- If `[IN_DIALOG]` buttons exist (like a 100% result modal or confirm dialog), interact with `[IN_DIALOG]` buttons FIRST so modal overlays never block background clicks.\n"
    "- Never invent a `uid` that is not in the current AXTree.\n"
    "- If login_required or captcha_blocked, immediately return `{\"action\": \"need_human\", \"text\": \"login_required|captcha_blocked\"}`."
)


def detect_lms_platform(url: str, title: str = "") -> str:
    low = f"{url} {title}".lower()
    if "rikkei.edu.vn" in low:
        return "rikkei"
    if "pttc1.edu.vn" in low or "/course/view.php" in low or "/my/courses.php" in low or "/mod/" in low:
        return "moodle_pttc1"
    return "generic"


def _extract_json_obj(raw: str) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


class UniversalLMSAgent:
    """
    Universal Observe -> Reason -> Act -> Verify Cognitive LMS Agent.
    Uses `CDPAXTreeEngine` + Hybrid Gemini/Qwen Planner + Deterministic Sub-Skills.
    """

    def __init__(
        self,
        ax_engine: Optional[CDPAXTreeEngine] = None,
        solver: Optional[LMSQuestionSolver] = None,
        router: Optional[ModelRouter] = None,
        bridge: Any = None,
        engine: Any = None,
        planner_fn: Optional[Callable[[Dict[str, Any]], Any]] = None,
        memory_path: Path = Path("data/rikkei_team_memory.md"),
        log_path: Path = Path("logs/universal_lms_runs.jsonl"),
        poll_interval_sec: float = 18.0,
        human_pacing: Optional[bool] = None,
    ) -> None:
        self.ax = ax_engine or CDPAXTreeEngine()
        self.solver = solver or LMSQuestionSolver()
        self.router = router or model_router
        self.bridge = bridge or browser_bridge
        self.engine = engine or task_engine
        self._planner_fn = planner_fn
        self.team_memory = TeamMemory(memory_path)
        self.log_path = Path(log_path)
        self.poll_interval_sec = float(poll_interval_sec)
        self._human_pacing_override = human_pacing

    def _is_human_pacing(self, url: str) -> bool:
        if self._human_pacing_override is not None:
            return bool(self._human_pacing_override)
        low = (url or "").lower()
        return self.poll_interval_sec >= 2.0 and "127.0.0.1" not in low and "localhost" not in low

    async def _wait_if_paused_or_cancelled(self, run: TaskRun, sleep_sec: float = 0.0) -> bool:
        if run.cancel_event.is_set():
            return True
        while not run.resume_event.is_set():
            if run.cancel_event.is_set():
                return True
            await asyncio.sleep(0.1)
        if sleep_sec > 0:
            rem = sleep_sec
            while rem > 0:
                if run.cancel_event.is_set():
                    return True
                while not run.resume_event.is_set():
                    if run.cancel_event.is_set():
                        return True
                    await asyncio.sleep(0.1)
                step = min(0.2, rem)
                await asyncio.sleep(step)
                rem -= step
        return run.cancel_event.is_set()

    async def _emit_progress(self, on_progress: Optional[Callable[[str], Any]], msg: str) -> None:
        logger.info(f"UniversalLMS: {msg}")
        if not on_progress:
            return
        try:
            res = on_progress(msg)
            if asyncio.iscoroutine(res):
                await res
        except Exception:
            pass

    async def _plan_next_action(self, state_payload: Dict[str, Any]) -> Dict[str, Any]:
        """Calls injected planner_fn (for tests) or Hybrid Cloud/Local LLM to choose next action."""
        if self._planner_fn is not None:
            res = self._planner_fn(state_payload)
            if asyncio.iscoroutine(res):
                res = await res
            if isinstance(res, dict):
                return res

        platform = state_payload.get("platform", "generic")
        playbook = (
            _RIKKEI_PLAYBOOK_BRIEF
            if platform == "rikkei"
            else (_MOODLE_PTTC1_PLAYBOOK_BRIEF if platform == "moodle_pttc1" else _GENERIC_LMS_PLAYBOOK_BRIEF)
        )
        history_lines = "\n".join(f"- {h}" for h in (state_payload.get("history") or [])[-12:]) or "(none)"
        prompt = (
            f"GOAL: {state_payload.get('goal', '')}\n"
            f"PLATFORM: {platform}\n"
            f"ITEMS_COMPLETED_SO_FAR: {state_payload.get('items_completed', 0)} / {state_payload.get('max_items', 6)}\n"
            f"READING_CONTEXT_READY: {bool(state_payload.get('reading_context'))} ({len(state_payload.get('reading_context') or '')} chars)\n"
            f"LAST_SOLVER_ANSWER: {state_payload.get('last_solver_answer') or '(none)'}\n\n"
            f"{playbook}\n\n"
            f"RECENT ACTION HISTORY:\n{history_lines}\n\n"
            f"CURRENT LIVE AXTREE SNAPSHOT:\n{state_payload.get('ax_text', '')}\n\n"
            "Return the single next JSON action now."
        )

        raw: Optional[str] = None
        if self.router.has_cloud_credentials():
            raw = await self.router.call_cloud_multimodal(
                prompt=prompt,
                system_prompt=_PLANNER_SYSTEM_PROMPT,
                timeout_sec=25.0,
            )
        if not raw:
            raw = await self.solver._invoke_llm(prompt, system_prompt=_PLANNER_SYSTEM_PROMPT)

        parsed = _extract_json_obj(raw or "")
        if parsed and parsed.get("action"):
            return parsed
        return {"action": "wait", "seconds": 1, "thought": "Planner returned non-JSON; waiting briefly before re-observing."}

    # ------------------------------------------------------------------
    # Sub-Skill 1: Deterministic Video Watcher (2x, Auto-Resume, AXTree Pop-ups)
    # ------------------------------------------------------------------
    async def _subskill_watch_video(
        self,
        page: Any,
        run: TaskRun,
        speed: str = "2x",
        lesson_title: str = "",
        on_progress: Optional[Callable[[str], Any]] = None,
    ) -> Dict[str, Any]:
        yt_loc = page.locator("iframe[src*='youtube']").first
        yt_frame = page.frame_locator("iframe[src*='youtube']").first
        try:
            await yt_loc.wait_for(state="visible", timeout=12000)
        except Exception:
            return {"ok": False, "reason": "no_youtube_iframe"}

        # Click Play video if visible
        try:
            play_btn = yt_frame.locator("button[aria-label='Play video'], button:has-text('Play video'), button[aria-label='Play']").first
            if await play_btn.count() > 0 and await play_btn.is_visible():
                await play_btn.click(timeout=4000)
                await asyncio.sleep(0.5)
        except Exception:
            pass

        # Set requested playback speed (2-step YouTube menu safe)
        if speed != "1x":
            try:
                show_ctrl = yt_frame.locator("button[aria-label='Show player controls']").first
                if await show_ctrl.count() > 0 and await show_ctrl.is_visible():
                    await show_ctrl.click(timeout=2000)
                    await asyncio.sleep(0.25)
                settings_btn = yt_frame.locator("button[aria-label='Playback Settings'], button[aria-label='Settings']").first
                if await settings_btn.count() > 0 and await settings_btn.is_visible():
                    await settings_btn.click(timeout=2500)
                    await asyncio.sleep(0.25)
                    speed_menu = yt_frame.locator("[role='menuitem']:has-text('Playback speed'), button:has-text('Speed')").first
                    if await speed_menu.count() > 0 and await speed_menu.is_visible():
                        await speed_menu.click(timeout=2000)
                        await asyncio.sleep(0.2)
                    spd = yt_frame.locator(f"button:has-text('{speed}'), [role='menuitemradio']:has-text('{speed}')").first
                    if await spd.count() > 0:
                        await spd.click(timeout=2500)
            except Exception as e:
                logger.debug(f"YouTube speed setup note: {e}")

        await self._emit_progress(on_progress, f"Watching video at {speed} (auto-resume + pop-up guard active).")

        popups_answered = 0
        max_polls = max(60, int(1200 / max(self.poll_interval_sec, 0.2)))
        for _ in range(max_polls):
            if await self._wait_if_paused_or_cancelled(run):
                return {"ok": False, "cancelled": True}

            snap = await self.ax.take_ax_snapshot(page, include_iframes=True)
            if snap.auth_state != "authenticated":
                return {"ok": False, "boundary": snap.auth_state, "url": snap.url}

            # Stage done? ("Hoàn thành chặng" enabled)
            adv_nodes = snap.find_nodes(role="button", name_contains="Hoàn thành chặng", enabled_only=True)
            if adv_nodes:
                await self.ax.click_uid(page, adv_nodes[0].uid, snap)
                await asyncio.sleep(0.3)
                return {"ok": True, "popups_answered": popups_answered}

            # Check for in-video pop-up via AXTree (dialog or 'Nộp đáp án' button)
            submit_nodes = snap.find_nodes(role="button", name_contains="Nộp đáp án", enabled_only=False)
            if submit_nodes:
                wrong_opts: List[str] = []
                for _attempt in range(3):
                    if await self._wait_if_paused_or_cancelled(run):
                        return {"ok": False, "cancelled": True}
                    p_snap = await self.ax.take_ax_snapshot(page, include_iframes=False)
                    sub_now = p_snap.find_nodes(role="button", name_contains="Nộp đáp án", enabled_only=False)
                    if not sub_now:
                        popups_answered += 1
                        break
                    opt_nodes = [
                        n for n in p_snap.nodes
                        if n.role == "button" and not n.disabled
                        and (n.in_dialog or p_snap.has_dialog is False)
                        and n.name
                        and not any(
                            ex in n.name.lower()
                            for ex in ("nộp đáp án", "video", "bài đọc", "trắc nghiệm", "hoàn thành", "mục lục", "hướng dẫn")
                        )
                    ]
                    if not opt_nodes:
                        break
                    q_texts = [n.name for n in p_snap.nodes if n.role in ("StaticText", "heading", "paragraph") and (n.in_dialog or "?" in n.name)]
                    question = " ".join(q_texts[-3:]) or lesson_title
                    opt_labels = [n.name for n in opt_nodes]
                    idx = await self.solver.solve_video_popup(
                        question=question,
                        options=opt_labels,
                        lesson_title=lesson_title,
                        wrong_options=wrong_opts or None,
                    )
                    idx = idx if (isinstance(idx, int) and 0 <= idx < len(opt_nodes)) else 0
                    chosen_node = opt_nodes[idx]
                    # Click via AXTree engine (auto self-heals if React re-rendered during solve!)
                    await self.ax.click_uid(page, chosen_node.uid, p_snap)
                    await asyncio.sleep(0.15)
                    # Fresh snapshot to click enabled 'Nộp đáp án'
                    p_snap2 = await self.ax.take_ax_snapshot(page, include_iframes=False)
                    sub_enabled = p_snap2.find_nodes(role="button", name_contains="Nộp đáp án", enabled_only=True)
                    if sub_enabled:
                        await self.ax.click_uid(page, sub_enabled[0].uid, p_snap2)
                    await asyncio.sleep(0.25)
                    p_after = await self.ax.take_ax_snapshot(page, include_iframes=False)
                    if not p_after.find_nodes(role="button", name_contains="Nộp đáp án", enabled_only=False):
                        popups_answered += 1
                        break
                    if chosen_node.name not in wrong_opts:
                        wrong_opts.append(chosen_node.name)
                continue

            # Auto-resume YouTube if paused without a pop-up
            if snap.youtube_state and snap.youtube_state.get("paused_or_ready"):
                try:
                    pb = yt_frame.locator("button[aria-label='Play video'], button[aria-label='Play'], button:has-text('Play video')").first
                    if await pb.count() > 0 and await pb.is_visible():
                        aria = (await pb.get_attribute("aria-label") or "").lower()
                        if "replay" not in aria:
                            await pb.click(timeout=2500)
                            logger.info("UniversalLMS Video: resumed paused YouTube player automatically.")
                except Exception:
                    pass

            if await self._wait_if_paused_or_cancelled(run, sleep_sec=min(self.poll_interval_sec, 12.0)):
                return {"ok": False, "cancelled": True}

        return {"ok": False, "error": "Video watcher reached maximum polling window."}

    # ------------------------------------------------------------------
    # Sub-Skill 2: Human-Paced Reading Article Scroll, Simulations & Extract
    # ------------------------------------------------------------------
    async def _subskill_read_article(
        self,
        page: Any,
        run: TaskRun,
        human_pace: bool = True,
        on_progress: Optional[Callable[[str], Any]] = None,
    ) -> Dict[str, Any]:
        r_frame = None
        for fr in page.frames:
            if "reading-html" in (fr.url or "").lower():
                r_frame = fr
                break

        await self._emit_progress(on_progress, "Reading article with natural pacing and extracting grounded context.")
        min_steps = 10 if human_pace else 2
        step_pause = 2.2 if human_pace else 0.08
        for s_i in range(1, 13):
            if await self._wait_if_paused_or_cancelled(run):
                return {"ok": False, "cancelled": True}
            frac = min(1.0, s_i * 0.09)
            pct = 0
            if r_frame is not None:
                try:
                    pct = await r_frame.evaluate(_SCROLL_STEP_JS, frac)
                except Exception:
                    pct = 0
            page_pct = await page.evaluate(_SCROLL_STEP_JS, frac)
            if r_frame is None:
                pct = page_pct
            if await self._wait_if_paused_or_cancelled(run, sleep_sec=step_pause):
                return {"ok": False, "cancelled": True}
            if s_i >= min_steps and pct >= 90:
                break

        # Trigger inline simulations ('Tự động chạy', 'Kiểm tra đáp án') and 'Xem ví dụ'
        for ctx in ([r_frame, page] if r_frame is not None else [page]):
            for label, wait_s in (("Tự động chạy", 4.5 if human_pace else 0.1), ("Kiểm tra đáp án", 1.2 if human_pace else 0.1)):
                try:
                    btn = ctx.locator(f"button:has-text('{label}')").first
                    if await btn.count() > 0 and await btn.is_visible() and await btn.is_enabled():
                        await btn.click(timeout=2500)
                        if await self._wait_if_paused_or_cancelled(run, sleep_sec=wait_s):
                            return {"ok": False, "cancelled": True}
                except Exception:
                    pass
            try:
                ex_btns = ctx.locator("button:has-text('Xem ví dụ')")
                for ei in range(min(4, await ex_btns.count())):
                    eb = ex_btns.nth(ei)
                    if await eb.is_visible() and await eb.is_enabled():
                        await eb.click(timeout=2000)
                        if await self._wait_if_paused_or_cancelled(run, sleep_sec=0.8 if human_pace else 0.05):
                            return {"ok": False, "cancelled": True}
            except Exception:
                pass

        reading_text = ""
        if r_frame is not None:
            try:
                reading_text = await r_frame.evaluate(_EXTRACT_READING_TEXT_JS)
            except Exception:
                reading_text = ""
        if not reading_text or len(reading_text) < 80:
            reading_text = await page.evaluate(_EXTRACT_READING_TEXT_JS)
        return {"ok": True, "reading_context": (reading_text or "").strip()}

    # ------------------------------------------------------------------
    # Sub-Skill 3: PTTC1 Moodle Course Index Scanner (Sequential Unlock Safe)
    # ------------------------------------------------------------------
    async def _subskill_scan_moodle_index(self, page: Any, skip_assignments: bool = True) -> Dict[str, Any]:
        """Reads Moodle 4.x Course Index (.courseindex-item[data-for='cm']) and returns pending items."""
        items = await page.evaluate(
            r"""
            (skipAssign) => {
                const nodes = Array.from(document.querySelectorAll(".courseindex-item[data-for='cm'], li.activity"));
                const results = [];
                for (const el of nodes) {
                    const a = el.querySelector("a[href]");
                    const href = a ? a.href : "";
                    const title = (a?.innerText || el.innerText || "").replace(/\s+/g, " ").trim();
                    const cls = (el.className || "").toLowerCase();
                    const comp = el.querySelector(".completioninfo, .completion_complete, .completion_incomplete");
                    const compCls = (comp?.className || "").toLowerCase();
                    const isComplete = compCls.includes("completion_complete") || cls.includes("completion_complete");
                    const isIncomplete = compCls.includes("completion_incomplete") || cls.includes("completion_incomplete");
                    const isLocked = el.classList.contains("dimmed") || el.getAttribute("aria-disabled") === "true" || !href;
                    let modType = "unknown";
                    const m = href.match(/\/mod\/([a-z0-9_]+)\//i);
                    if (m) modType = "mod_" + m[1].toLowerCase();
                    if (skipAssign && (modType === "mod_assign" || /bài tập (?:thu hoạch|quá trình|về nhà)/i.test(title))) {
                        continue;
                    }
                    results.push({
                        cm_id: el.dataset?.id || "",
                        title: title.slice(0, 140),
                        url: href,
                        mod_type: modType,
                        complete: isComplete,
                        incomplete: isIncomplete,
                        locked: isLocked,
                    });
                }
                return results;
            }
            """,
            skip_assignments,
        )
        pending = [it for it in (items or []) if it.get("incomplete") and not it.get("complete") and not it.get("locked")]
        return {"ok": True, "total_tracked": len(items or []), "pending_count": len(pending), "pending": pending}

    # ------------------------------------------------------------------
    # Active Chrome Tab Resolver (Zero URL Hallucination on Resume)
    # ------------------------------------------------------------------
    async def _resolve_active_lms_page(self, tid: str, requested_url: str) -> tuple[Any, bool]:
        """
        Resolves the target page. When `requested_url` is 'ACTIVE_CHROME_TAB' (or empty),
        connects to Chrome CDP and attaches directly to the highest-priority already-open
        LMS tab without navigating away. Returns `(page, attached_to_live_tab)`.
        """
        raw = (requested_url or "").strip()
        if raw and raw.upper() != "ACTIVE_CHROME_TAB":
            page = await self.bridge.acquire_task_page(tid, url_hint=raw, steal_focus=False)
            await page.goto(raw, wait_until="domcontentloaded", timeout=25000)
            return page, False

        await self.bridge.ensure_page(url_hint="", launch_if_missing=True)
        ctx = getattr(self.bridge, "_context", None)
        pages = [p for p in (ctx.pages if ctx is not None else []) if not p.is_closed()]

        def _score_page(p: Any) -> int:
            u = (getattr(p, "url", "") or "").lower()
            if not u or u.startswith(("about:", "chrome://", "edge://")):
                return 0
            if "rikkei.edu.vn" in u and "/lessons/" in u:
                return 100
            if "pttc1.edu.vn" in u and "/mod/" in u:
                return 95
            if "rikkei.edu.vn" in u and "/courses/" in u:
                return 90
            if "pttc1.edu.vn" in u and "/course/" in u:
                return 85
            if any(h in u for h in ("rikkei.edu.vn", "pttc1.edu.vn", "coursera.org", "canvas", "/lms", "/rikkei/")):
                return 20 if ("/login" in u or "/signin" in u) else 70
            return 0

        ranked = sorted((( _score_page(p), p) for p in pages), key=lambda x: x[0], reverse=True)
        if ranked and ranked[0][0] > 0:
            best_page = ranked[0][1]
            logger.info(f"UniversalLMS: attached directly to active Chrome LMS tab: {best_page.url}")
            return best_page, True

        return None, False

    # ------------------------------------------------------------------
    # Sub-Skill 4: Full AXTree Rikkei Quiz Solver (with Python Sandbox!)
    # ------------------------------------------------------------------
    async def _subskill_solve_quiz_axtree(
        self,
        page: Any,
        run: TaskRun,
        reading_context: str = "",
        allow_auto_submit: bool = True,
        on_progress: Optional[Callable[[str], Any]] = None,
    ) -> Dict[str, Any]:
        """
        Solves an entire Rikkei MCQ Quiz via pure CDPAXTreeEngine + LMSQuestionSolver
        (including the sandboxed Python code verifier) and handles the 100% [IN_DIALOG] modal.
        """
        wrong_history: Dict[str, List[str]] = {}
        human_pace = self._is_human_pacing(getattr(page, "url", ""))

        for attempt in range(1, 4):
            if await self._wait_if_paused_or_cancelled(run):
                return {"ok": False, "cancelled": True}

            snap = await self.ax.wait_for_stable_state(page, timeout_sec=6.0 if human_pace else 2.5, cancel_event=run.cancel_event)
            ax_txt = snap.to_compact_text()

            if "Số lượt còn lại: 0/" in ax_txt or "hết lượt" in ax_txt.lower():
                return {"ok": False, "error": "Quiz has 0 attempts remaining.", "attempts_left": 0}

            # Already at 100% modal or Qua màn!?
            if "Qua màn!" in ax_txt:
                return {"ok": True, "score": 100, "attempt": attempt}
            dlg_done = snap.find_nodes(role="button", name_contains="Hoàn thành bài học", in_dialog=True, enabled_only=True)
            if dlg_done:
                await self.ax.click_uid(page, dlg_done[0].uid, snap)
                await asyncio.sleep(0.4 if human_pace else 0.15)
                return {"ok": True, "score": 100, "attempt": attempt}

            m_total = re.search(r"Câu\s+\d+\s*/\s*(\d+)", ax_txt)
            total_q = int(m_total.group(1)) if m_total else 5
            await self._emit_progress(on_progress, f"Solving Quiz via AXTree + Python Sandbox (attempt {attempt}/3, {total_q} questions)...")

            picked_this_attempt: Dict[str, str] = {}
            for q_idx in range(1, total_q + 1):
                if await self._wait_if_paused_or_cancelled(run):
                    return {"ok": False, "cancelled": True}

                q_snap = await self.ax.take_ax_snapshot(page, include_iframes=False)
                # Extract clean question + code block directly from visible page body
                q_body = await page.evaluate(
                    r"""
                    () => {
                        const main = document.querySelector("main, #root, [class*='quiz'], body");
                        return (main?.innerText || document.body?.innerText || "").trim();
                    }
                    """
                )
                # Find A..D option buttons in AXTree
                opt_nodes = []
                for n in q_snap.nodes:
                    if n.role != "button" or n.disabled or not n.name:
                        continue
                    if re.match(r"^[A-D](?:[\.\:\)\s\n]|$)", n.name.strip()):
                        opt_nodes.append(n)
                if not opt_nodes:
                    # Fallback: non-nav buttons inside main area
                    nav_skip = ("câu trước", "câu sau", "nộp đáp án", "hoàn thành", "video", "bài đọc", "trắc nghiệm", "đóng", "làm lại")
                    opt_nodes = [
                        n for n in q_snap.nodes
                        if n.role == "button" and not n.disabled and len(n.name.strip()) >= 2
                        and not any(k in n.name.lower() for k in nav_skip)
                        and not re.fullmatch(r"\d+", n.name.strip())
                    ][:4]

                if not opt_nodes:
                    return {"ok": False, "error": f"Could not locate option buttons on Q{q_idx}."}

                opt_labels = [n.name.strip() for n in opt_nodes]
                q_key = f"q{q_idx}"
                mcq_res = await self.solver.solve_mcq_quiz(
                    question=q_body[:3500],
                    options=opt_labels,
                    reading_context=reading_context,
                    wrong_history=wrong_history.get(q_key),
                    strict_audit=(attempt > 1),
                )
                choice_letter = str(mcq_res.get("choice") or "A").strip().upper()[:1]
                chosen_idx = max(0, min(len(opt_nodes) - 1, ord(choice_letter) - ord("A")))
                for i, nd in enumerate(opt_nodes):
                    if re.match(rf"^{choice_letter}(?:[\.\:\)\s\n]|$)", nd.name.strip()):
                        chosen_idx = i
                        break
                chosen_node = opt_nodes[chosen_idx]
                picked_this_attempt[q_key] = chosen_node.name.strip()

                logger.info(
                    f"UniversalLMS Quiz Q{q_idx}/{total_q}: choice={choice_letter} "
                    f"(conf={mcq_res.get('confidence')}, reason={str(mcq_res.get('reason') or '')[:90]})"
                )
                await self.ax.click_uid(page, chosen_node.uid, q_snap)
                await asyncio.sleep(0.35 if human_pace else 0.12)

                nav_snap = await self.ax.take_ax_snapshot(page, include_iframes=False)
                if q_idx < total_q:
                    nxt = nav_snap.find_nodes(role="button", name_contains="Câu sau", enabled_only=True)
                    if nxt:
                        await self.ax.click_uid(page, nxt[0].uid, nav_snap)
                        await asyncio.sleep(0.35 if human_pace else 0.12)
                else:
                    if not allow_auto_submit:
                        return {"ok": True, "awaiting_manual_submit": True}
                    sub = nav_snap.find_nodes(role="button", name_contains="Nộp đáp án", enabled_only=True)
                    if sub:
                        await self.ax.click_uid(page, sub[0].uid, nav_snap)
                        await asyncio.sleep(0.6 if human_pace else 0.2)

            # Poll for 100% modal or retry button
            for _ in range(20):
                if await self._wait_if_paused_or_cancelled(run, sleep_sec=0.4 if human_pace else 0.12):
                    return {"ok": False, "cancelled": True}
                res_snap = await self.ax.take_ax_snapshot(page, include_iframes=False)
                res_txt = res_snap.to_compact_text()

                if "Qua màn!" in res_txt:
                    await self._emit_progress(on_progress, "Quiz passed 100% (Qua màn!).")
                    return {"ok": True, "score": 100, "attempt": attempt}

                dlg_done = res_snap.find_nodes(role="button", name_contains="Hoàn thành bài học", in_dialog=True, enabled_only=True)
                if dlg_done:
                    await self.ax.click_uid(page, dlg_done[0].uid, res_snap)
                    await asyncio.sleep(0.5 if human_pace else 0.15)
                    await self._emit_progress(on_progress, "Quiz passed 100% -> clicked Hoàn thành bài học.")
                    return {"ok": True, "score": 100, "attempt": attempt}

                retry_btns = res_snap.find_nodes(role="button", name_contains="Làm lại", enabled_only=True)
                if retry_btns:
                    for qk, chosen_lbl in picked_this_attempt.items():
                        wrong_history.setdefault(qk, [])
                        if chosen_lbl not in wrong_history[qk]:
                            wrong_history[qk].append(chosen_lbl)
                    await self._emit_progress(on_progress, f"Quiz attempt {attempt} < 100%; retrying with strict audit...")
                    await self.ax.click_uid(page, retry_btns[0].uid, res_snap)
                    await asyncio.sleep(0.6 if human_pace else 0.2)
                    break

        return {"ok": False, "error": "Quiz did not reach 100% after 3 attempts."}

    # ------------------------------------------------------------------
    # Sub-Skill 5: Full AXTree Rikkei Reading Q&A Solver
    # ------------------------------------------------------------------
    async def _subskill_solve_reading_axtree(
        self,
        page: Any,
        run: TaskRun,
        reading_context: str = "",
        human_pace: bool = True,
        on_progress: Optional[Callable[[str], Any]] = None,
    ) -> Dict[str, Any]:
        """Scrolls article with human pacing, solves non-passed Reading questions, submits & advances."""
        if not reading_context or len(reading_context) < 120:
            r_res = await self._subskill_read_article(page, run, human_pace=human_pace, on_progress=on_progress)
            if r_res.get("cancelled"):
                return r_res
            reading_context = r_res.get("reading_context") or reading_context

        for round_num in range(1, 3):
            if await self._wait_if_paused_or_cancelled(run):
                return {"ok": False, "cancelled": True}

            snap = await self.ax.take_ax_snapshot(page, include_iframes=False)
            adv = snap.find_nodes(role="button", name_contains="Hoàn thành chặng", enabled_only=True)
            if adv:
                await self.ax.click_uid(page, adv[0].uid, snap)
                await asyncio.sleep(0.4 if human_pace else 0.15)
                return {"ok": True, "reading_context": reading_context}

            q_tabs = [
                n for n in snap.nodes
                if n.role == "button" and re.search(r"Câu\s+\d+", n.name or "")
            ]
            answered_any = False
            for q_tab in q_tabs:
                if "đạt" in (q_tab.name or "").lower() and "chưa đạt" not in (q_tab.name or "").lower():
                    continue
                await self.ax.click_uid(page, q_tab.uid, snap)
                await asyncio.sleep(0.3 if human_pace else 0.1)
                q_snap = await self.ax.take_ax_snapshot(page, include_iframes=False)
                tb_nodes = q_snap.find_nodes(role="textbox", enabled_only=True)
                if not tb_nodes:
                    continue
                q_text = " ".join(
                    n.name for n in q_snap.nodes
                    if n.role in ("StaticText", "heading", "paragraph") and "?" in (n.name or "")
                ) or q_tab.name
                ans = await self.solver.solve_reading_open_ended(
                    question=q_text,
                    reading_context=reading_context,
                )
                await self.ax.type_uid(
                    page,
                    tb_nodes[0].uid,
                    str(ans),
                    q_snap,
                    clear_first=True,
                    human_pace=human_pace,
                    cancel_event=run.cancel_event,
                )
                answered_any = True
                snap = await self.ax.take_ax_snapshot(page, include_iframes=False)

            if answered_any:
                sub_snap = await self.ax.take_ax_snapshot(page, include_iframes=False)
                sub_btns = (
                    sub_snap.find_nodes(role="button", name_contains="Nộp bài đọc", enabled_only=True)
                    or sub_snap.find_nodes(role="button", name_contains="Nộp lại để chấm", enabled_only=True)
                )
                if sub_btns:
                    await self.ax.click_uid(page, sub_btns[0].uid, sub_snap)
                    await self._emit_progress(on_progress, f"Submitted reading answers (round {round_num}); waiting for AI grading...")
                    for _ in range(30):
                        if await self._wait_if_paused_or_cancelled(run, sleep_sec=1.0 if human_pace else 0.15):
                            return {"ok": False, "cancelled": True}
                        g_snap = await self.ax.take_ax_snapshot(page, include_iframes=False)
                        adv_now = g_snap.find_nodes(role="button", name_contains="Hoàn thành chặng", enabled_only=True)
                        if adv_now:
                            await self.ax.click_uid(page, adv_now[0].uid, g_snap)
                            await asyncio.sleep(0.4 if human_pace else 0.15)
                            return {"ok": True, "reading_context": reading_context}

        return {"ok": False, "reading_context": reading_context, "error": "Reading stage did not unlock Hoàn thành chặng."}

    # ------------------------------------------------------------------
    # Main Universal Observe -> Reason -> Act -> Verify Loop
    # ------------------------------------------------------------------
    async def run(
        self,
        params: UniversalLMSSchema,
        task_id: Optional[str] = None,
        on_progress: Optional[Callable[[str], Any]] = None,
    ) -> Dict[str, Any]:
        tid = task_id or f"ulms_{uuid.uuid4().hex[:8]}"
        run = TaskRun(task_id=tid, goal=f"Universal LMS: {params.goal or params.url}", total_units=params.max_items)
        self.engine._active_runs[tid] = run
        _ = self.team_memory.read()

        page = None
        attached_live = False
        history: List[str] = []
        reading_context = ""
        last_solver_answer = ""
        wrong_history: Dict[str, List[str]] = {}
        items_completed = 0
        actions_taken = 0
        result: Dict[str, Any] = {
            "ok": False,
            "task_id": tid,
            "platform": detect_lms_platform(params.url),
            "items_completed": 0,
            "actions_taken": 0,
            "url": params.url,
        }

        try:
            page, attached_live = await self._resolve_active_lms_page(tid, params.url)
            if page is None:
                result["error"] = "No active LMS tab found in Chrome. Please open your lesson or paste the LMS URL, sir."
                return result
            result["url"] = page.url
            result["platform"] = detect_lms_platform(page.url)

            human_pace = self._is_human_pacing(page.url)
            max_steps = max(20, params.max_items * 22)

            for step_num in range(1, max_steps + 1):
                if await self._wait_if_paused_or_cancelled(run):
                    run.status = "cancelled"
                    result.update({"ok": False, "cancelled": True, "url": page.url})
                    return result

                snap = await self.ax.wait_for_stable_state(
                    page,
                    timeout_sec=10.0 if human_pace else 3.0,
                    cancel_event=run.cancel_event,
                )
                if snap.auth_state in ("login_required", "captcha_blocked"):
                    result.update(
                        {
                            "ok": False,
                            "boundary": snap.auth_state,
                            "url": snap.url,
                            "error": f"Stopped cleanly at {snap.auth_state} boundary on {snap.url}.",
                        }
                    )
                    return result

                platform = detect_lms_platform(snap.url, snap.title)
                result["platform"] = platform
                result["url"] = snap.url

                decision = await self._plan_next_action(
                    {
                        "step": step_num,
                        "goal": params.goal or f"Complete up to {params.max_items} lessons/activities on {platform}",
                        "platform": platform,
                        "url": snap.url,
                        "title": snap.title,
                        "snapshot": snap,
                        "ax_text": snap.to_compact_text(),
                        "history": history,
                        "reading_context": reading_context,
                        "last_solver_answer": last_solver_answer,
                        "items_completed": items_completed,
                        "max_items": params.max_items,
                        "skip_assignments": params.skip_assignments,
                    }
                )

                act = str(decision.get("action") or "").strip().lower()
                thought = str(decision.get("thought") or "").strip()
                actions_taken += 1
                result["actions_taken"] = actions_taken

                if act == "need_human":
                    reason = str(decision.get("text") or "human_verification_required").strip()
                    result.update({"ok": False, "boundary": reason, "url": snap.url, "error": f"Paused for human: {reason}"})
                    return result

                if act == "done":
                    items_completed = max(items_completed, int(decision.get("items_completed") or items_completed or 1))
                    result.update(
                        {
                            "ok": True,
                            "items_completed": items_completed,
                            "summary": str(decision.get("text") or thought or "Completed target LMS goal."),
                            "url": snap.url,
                        }
                    )
                    return result

                before_hash = snap.ax_hash

                if act == "click":
                    uid = str(decision.get("uid") or "").strip()
                    res = await self.ax.click_uid(page, uid, snap)
                    history.append(f"step {step_num}: click({uid}) -> ok={res.get('ok')} recovered={res.get('recovered')} ({thought[:70]})")
                    await asyncio.sleep(0.35 if human_pace else 0.12)

                elif act == "type_text":
                    uid = str(decision.get("uid") or "").strip()
                    txt = str(decision.get("text") or last_solver_answer or "")
                    res = await self.ax.type_uid(
                        page,
                        uid,
                        txt,
                        snap,
                        clear_first=bool(decision.get("clear_first", True)),
                        human_pace=human_pace,
                        cancel_event=run.cancel_event,
                    )
                    history.append(f"step {step_num}: type_text({uid}, {len(txt)} chars) -> ok={res.get('ok')}")
                    await asyncio.sleep(0.25 if human_pace else 0.08)

                elif act == "press_key":
                    key = str(decision.get("key") or "Enter")
                    await page.keyboard.press(key)
                    history.append(f"step {step_num}: press_key({key})")
                    await asyncio.sleep(0.2)

                elif act == "scroll":
                    direction = str(decision.get("direction") or "down").lower()
                    delta = 420 if direction == "down" else -420
                    try:
                        await page.mouse.wheel(0, delta)
                    except Exception:
                        pass
                    history.append(f"step {step_num}: scroll({direction})")
                    await asyncio.sleep(0.35 if human_pace else 0.08)

                elif act == "navigate":
                    target_url = str(decision.get("url") or "").strip()
                    if target_url:
                        await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
                        history.append(f"step {step_num}: navigate({target_url[:80]})")

                elif act == "wait":
                    secs = min(15.0, max(0.2, float(decision.get("seconds") or 1.5)))
                    if await self._wait_if_paused_or_cancelled(run, sleep_sec=secs if human_pace else min(secs, 0.3)):
                        run.status = "cancelled"
                        result.update({"ok": False, "cancelled": True, "url": page.url})
                        return result
                    history.append(f"step {step_num}: wait({secs}s)")

                elif act == "watch_video_2x":
                    v_res = await self._subskill_watch_video(
                        page,
                        run,
                        speed=params.playback_speed,
                        lesson_title=snap.title,
                        on_progress=on_progress,
                    )
                    if v_res.get("cancelled"):
                        run.status = "cancelled"
                        result.update({"ok": False, "cancelled": True, "url": page.url})
                        return result
                    if v_res.get("boundary"):
                        result.update(v_res)
                        return result
                    history.append(f"step {step_num}: watch_video_2x -> ok={v_res.get('ok')} popups={v_res.get('popups_answered', 0)}")

                elif act == "read_article_paced":
                    r_res = await self._subskill_read_article(
                        page,
                        run,
                        human_pace=human_pace,
                        on_progress=on_progress,
                    )
                    if r_res.get("cancelled"):
                        run.status = "cancelled"
                        result.update({"ok": False, "cancelled": True, "url": page.url})
                        return result
                    reading_context = r_res.get("reading_context") or reading_context
                    history.append(f"step {step_num}: read_article_paced -> extracted {len(reading_context)} chars")

                elif act == "solve_current_reading_axtree":
                    sr_res = await self._subskill_solve_reading_axtree(
                        page,
                        run,
                        reading_context=reading_context,
                        human_pace=human_pace,
                        on_progress=on_progress,
                    )
                    if sr_res.get("cancelled"):
                        run.status = "cancelled"
                        result.update({"ok": False, "cancelled": True, "url": page.url})
                        return result
                    reading_context = sr_res.get("reading_context") or reading_context
                    history.append(f"step {step_num}: solve_current_reading_axtree -> ok={sr_res.get('ok')} err={sr_res.get('error', '')}")

                elif act == "solve_current_quiz_axtree":
                    sq_res = await self._subskill_solve_quiz_axtree(
                        page,
                        run,
                        reading_context=reading_context,
                        allow_auto_submit=params.allow_auto_submit,
                        on_progress=on_progress,
                    )
                    if sq_res.get("cancelled"):
                        run.status = "cancelled"
                        result.update({"ok": False, "cancelled": True, "url": page.url})
                        return result
                    if sq_res.get("ok"):
                        items_completed += 1
                        result["items_completed"] = items_completed
                    history.append(f"step {step_num}: solve_current_quiz_axtree -> ok={sq_res.get('ok')} score={sq_res.get('score')} err={sq_res.get('error', '')}")

                elif act == "scan_moodle_course_index":
                    m_res = await self._subskill_scan_moodle_index(page, skip_assignments=params.skip_assignments)
                    top_pending = [f"{p['title']} ({p['mod_type']}: {p['url']})" for p in m_res.get("pending", [])[:5]]
                    history.append(
                        f"step {step_num}: scan_moodle_course_index -> pending={m_res.get('pending_count')} | next={top_pending}"
                    )

                elif act == "solve_question":
                    kind = str(decision.get("kind") or "mcq").lower()
                    q_txt = str(decision.get("question") or "").strip()
                    opts = decision.get("options") or []
                    if kind in ("reading", "forum"):
                        ans = await self.solver.solve_reading_open_ended(
                            question=q_txt,
                            reading_context=reading_context,
                            feedback=decision.get("feedback"),
                            hint=decision.get("hint"),
                        )
                        last_solver_answer = str(ans)
                        history.append(f"step {step_num}: solve_question({kind}) -> {len(last_solver_answer)} chars ready")
                    elif kind == "popup":
                        idx = await self.solver.solve_video_popup(
                            question=q_txt,
                            options=opts,
                            lesson_title=snap.title,
                            wrong_options=wrong_history.get(q_txt[:60]),
                        )
                        last_solver_answer = opts[idx] if (isinstance(idx, int) and 0 <= idx < len(opts)) else str(idx)
                        history.append(f"step {step_num}: solve_question(popup) -> '{last_solver_answer}'")
                    else:
                        mcq_res = await self.solver.solve_mcq_quiz(
                            question=q_txt,
                            options=opts,
                            reading_context=reading_context,
                            wrong_history=wrong_history.get(q_txt[:60]),
                            strict_audit=bool(decision.get("strict_audit", False)),
                        )
                        last_solver_answer = str(mcq_res.get("choice") or "A")
                        history.append(
                            f"step {step_num}: solve_question(mcq) -> choice={last_solver_answer} ({mcq_res.get('confidence')})"
                        )
                else:
                    history.append(f"step {step_num}: unknown action '{act}' ignored")

                # Verify post-action state transition
                after_snap = await self.ax.take_ax_snapshot(page, include_iframes=False)
                if after_snap.ax_hash == before_hash and act in ("click", "type_text"):
                    history.append(f"verify {step_num}: page state unchanged after {act}; re-evaluate on next step.")

            result["error"] = f"Reached max_steps ({max_steps}) before completing goal."
            return result

        finally:
            run.status = "completed" if run.status == "running" else run.status
            self.engine._active_runs.pop(tid, None)
            if page is not None:
                await self.ax.detach(page)
                if not attached_live:
                    try:
                        await self.bridge.release_task_page(tid, close_tab=False)
                    except Exception:
                        pass
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                rec = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "task_id": tid,
                    "ok": bool(result.get("ok")),
                    "platform": result.get("platform"),
                    "items_completed": result.get("items_completed", 0),
                    "actions_taken": result.get("actions_taken", 0),
                    "boundary": result.get("boundary"),
                    "url": result.get("url", ""),
                }
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except Exception:
                pass
