"""
J.A.R.V.I.S. 3.x Unified Plan-Before-Execute & Voice Read-Back Gate
Routes simple/fast-path inputs immediately while generating a concise 3-5 line
pre-execution plan for multi-step tasks and long/mutating Voice commands.
"""
from __future__ import annotations

import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import ollama

logger = logging.getLogger("jarvis.core.plan_gate")

COMPLEXITY_FAST_PATH = "SIMPLE_FAST_PATH"
COMPLEXITY_DIRECT = "SIMPLE_DIRECT"
COMPLEXITY_PLAN = "COMPLEX_NEEDS_PLAN"
COMPLEXITY_VOICE_CONFIRM = "VOICE_NEEDS_CONFIRM"

_MULTI_STEP_REGEX = re.compile(
    r"\b(?:and\s+then|then|after\s+that|sau\s+đó|xong\s+rồi|rồi|kèm\s+theo)\b",
    re.IGNORECASE,
)
_COMPLEX_WORKFLOW_REGEX = re.compile(
    r"\b(?:mindmap|workflow|dag|điền\s+form|vẽ\s+sơ\s+đồ|nhiều\s+bước)\b",
    re.IGNORECASE,
)
_VOICE_MUTATING_REGEX = re.compile(
    r"\b(?:delete|organize|install|upgrade|restart|shutdown|submit|draw|fill|clean|kill|terminate|registry|"
    r"xóa|dọn|cài|nộp|vẽ|điền|tắt\s+máy|khởi\s+động\s+lại)\b",
    re.IGNORECASE,
)


@dataclass
class PendingPlan:
    plan_id: str
    raw_input: str
    effective_input: str
    channel: str
    heard_transcript: Optional[str]
    plan_summary: str
    predicted_tools: List[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.monotonic)

    def format_for_channel(self, channel: Optional[str] = None) -> str:
        ch = (channel or self.channel).lower()
        lines: List[str] = []
        if self.heard_transcript:
            lines.append(f"I heard: \"{self.heard_transcript}\"")
        lines.append(f"[Plan {self.plan_id}]")
        lines.append(self.plan_summary)
        if ch == "cli":
            lines.append("Reply 'y' to run, '/edit <changes>' to adjust, or 'n' to cancel, sir.")
        else:
            lines.append(f"Use '/confirm {self.plan_id}', '/edit {self.plan_id} <changes>', or '/cancel {self.plan_id}', sir.")
        return "\n".join(lines)


def classify_input_complexity(clean_input: str, channel: str, has_file: bool = False) -> str:
    """Classifies whether input executes immediately or requires Plan-Before-Execute / Voice Read-Back."""
    from jarvis.core.kernel import _try_fast_path_dispatch

    if _try_fast_path_dispatch(clean_input) is not None:
        return COMPLEXITY_FAST_PATH

    low = (clean_input or "").lower()
    if has_file or "[source_file:" in low or _MULTI_STEP_REGEX.search(clean_input) or _COMPLEX_WORKFLOW_REGEX.search(clean_input):
        return COMPLEXITY_PLAN

    if channel == "voice":
        words = clean_input.split()
        if len(words) >= 8 or _VOICE_MUTATING_REGEX.search(clean_input):
            return COMPLEXITY_VOICE_CONFIRM

    return COMPLEXITY_DIRECT


class TaskPlanGate:
    """Stores pending multi-step execution plans and generates concise 3-5 line previews."""

    def __init__(self, ttl_sec: float = 600.0):
        self._ttl_sec = ttl_sec
        self._pending: Dict[str, PendingPlan] = {}

    def clear_expired(self, ttl_sec: Optional[float] = None) -> None:
        limit = ttl_sec if ttl_sec is not None else self._ttl_sec
        now = time.monotonic()
        stale = [pid for pid, p in self._pending.items() if (now - p.created_at) > limit]
        for pid in stale:
            self._pending.pop(pid, None)

    def _deterministic_preview(self, clean_input: str, candidate_tools: List[str]) -> str:
        goal_line = f"Goal: {clean_input.strip()[:120]}"
        tools_line = f"Tools: {', '.join(candidate_tools[:4]) if candidate_tools else 'kernel_direct'}"
        return (
            f"{goal_line}\n"
            f"Steps:\n"
            f"1) Inspect relevant context and target state.\n"
            f"2) Execute requested sequence cleanly and verify result.\n"
            f"{tools_line}"
        )

    @staticmethod
    def _cap_lines(text: str, max_lines: int = 5, max_chars: int = 440) -> str:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()][:max_lines]
        joined = "\n".join(lines)
        return joined[:max_chars].rstrip()

    async def build_preview_plan(
        self,
        clean_input: str,
        has_file: bool = False,
        model_name: str = "jarvis:latest",
    ) -> Tuple[str, List[str]]:
        """Generates a crisp 3-5 line preview without heavy JSON tool schemas (keeps num_ctx=3072 safe)."""
        from jarvis.core.kernel import _is_gpu_saturated_by_other_app
        from jarvis.core.model_router import model_router
        from jarvis.core.tool_registry import registry
        from jarvis.gateways.tts import sanitize_user_reply

        scoped_tools = registry.get_ollama_tools(query=clean_input, has_file=has_file)
        candidate_names = [t["function"]["name"] for t in scoped_tools if "function" in t]

        gpu_busy = _is_gpu_saturated_by_other_app()
        prompt = (
            f"Task: {clean_input}\n"
            f"Candidate tools: {', '.join(candidate_names[:10])}\n"
            "Draft a crisp execution plan in plain text (3 to 5 lines total, no markdown asterisks, no URLs):\n"
            "Line 1: Goal: <short goal>\n"
            "Lines 2-4: numbered steps (1) ... 2) ...)\n"
            "Last line: Tools: <tool names>"
        )

        # Tier-2 Opt-In Cloud Escalation when hybrid mode is active and GPU is busy or document/context is large
        if model_router.should_escalate_to_cloud(clean_input, gpu_saturated=gpu_busy, has_large_doc=has_file):
            cloud_plan = await model_router.call_cloud_planner(prompt)
            if cloud_plan:
                cleaned_cloud = sanitize_user_reply(cloud_plan, allow_links=False)
                if cleaned_cloud and len(cleaned_cloud.splitlines()) >= 2:
                    return self._cap_lines(cleaned_cloud), candidate_names[:4]

        if gpu_busy:
            return self._cap_lines(self._deterministic_preview(clean_input, candidate_names)), candidate_names[:4]

        try:
            from jarvis.core.compute_scheduler import PRIORITY_INTERACTIVE, llm_arbiter

            host = os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434"

            def _call_preview() -> str:
                client = ollama.Client(host=host, timeout=8.0)
                resp = client.chat(
                    model=model_name,
                    messages=[
                        {"role": "system", "content": "You produce ultra-concise 3-5 line execution previews in English."},
                        {"role": "user", "content": prompt},
                    ],
                )
                return (resp.message.content or "").strip()

            raw_plan = await llm_arbiter.run_async(_call_preview, priority=PRIORITY_INTERACTIVE)
            cleaned = sanitize_user_reply(raw_plan, allow_links=False)
            if cleaned and len(cleaned.splitlines()) >= 2:
                return self._cap_lines(cleaned), candidate_names[:4]
        except Exception as e:
            logger.debug(f"Plan preview LLM fallback note: {e}")

        return self._cap_lines(self._deterministic_preview(clean_input, candidate_names)), candidate_names[:4]

    async def create_pending(
        self,
        raw_input: str,
        clean_input: str,
        channel: str,
        has_file: bool = False,
        heard_transcript: Optional[str] = None,
    ) -> PendingPlan:
        self.clear_expired()
        summary, tools = await self.build_preview_plan(clean_input, has_file=has_file)
        pid = f"plan_{uuid.uuid4().hex[:6]}"
        plan = PendingPlan(
            plan_id=pid,
            raw_input=raw_input,
            effective_input=clean_input,
            channel=channel,
            heard_transcript=heard_transcript,
            plan_summary=summary,
            predicted_tools=tools,
        )
        self._pending[pid] = plan
        return plan

    async def revise_plan(self, plan_id: str, revision_note: str) -> Optional[PendingPlan]:
        self.clear_expired()
        plan = self._pending.get(plan_id)
        if not plan:
            return None
        updated_instr = f"{plan.raw_input}\n[User refinement: {revision_note.strip()}]"
        has_file = "[source_file:" in updated_instr.lower()
        summary, tools = await self.build_preview_plan(updated_instr, has_file=has_file)
        plan.effective_input = updated_instr
        plan.plan_summary = summary
        plan.predicted_tools = tools
        plan.created_at = time.monotonic()
        return plan

    def get_plan(self, plan_id: str) -> Optional[PendingPlan]:
        self.clear_expired()
        return self._pending.get(plan_id)

    def get_latest(self, channel: Optional[str] = None, max_age_sec: Optional[float] = None) -> Optional[PendingPlan]:
        self.clear_expired()
        now = time.monotonic()
        matches = [
            p for p in self._pending.values()
            if (channel is None or p.channel == channel)
            and (max_age_sec is None or (now - p.created_at) <= max_age_sec)
        ]
        if not matches:
            return None
        return max(matches, key=lambda p: p.created_at)

    def pop_plan(self, plan_id: str) -> Optional[PendingPlan]:
        self.clear_expired()
        return self._pending.pop(plan_id, None)

    def cancel_plan(self, plan_id: str) -> bool:
        return self._pending.pop(plan_id, None) is not None


plan_gate = TaskPlanGate()
