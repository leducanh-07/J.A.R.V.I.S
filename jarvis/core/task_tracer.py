"""
J.A.R.V.I.S. 3.x Execution Traceability, Post-Action Verifier & Task Replay (Cycle 3)
Records structured execution traces to logs/task_traces.jsonl (0 VRAM overhead)
and enables /history inspection and /retry replay across Telegram and PC CLI.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("jarvis.core.task_tracer")

_FAILURE_MARKERS = re.compile(
    r"\b(?:failed|access\s+denied|could\s+not|timed\s+out|blocked|refused|"
    r"requires\s+administrator|no\s+matching|not\s+found|internal\s+error)\b",
    re.IGNORECASE,
)


def verify_tool_outcome(
    tool_name: Optional[str],
    tool_result: Optional[str],
    status: str = "success",
) -> Tuple[bool, str]:
    """Lightweight 0-VRAM post-action verifier detecting hidden failures in tool outputs."""
    if status != "success":
        return False, f"kernel_status={status}"
    if not tool_name:
        return True, "chat_ok"

    txt = (tool_result or "").strip()
    if not txt:
        return False, "empty_tool_output"

    match = _FAILURE_MARKERS.search(txt)
    if match:
        return False, f"detected_issue:{match.group(0).lower()}"

    return True, "verified_ok"


@dataclass
class TaskTrace:
    trace_id: str
    ts: str
    channel: str
    user_input: str
    tool_name: Optional[str]
    tool_args: Optional[Dict[str, Any]]
    latency_ms: float
    status: str
    verified_ok: bool
    verify_note: str
    summary: str


class TaskTracer:
    """Persists compact JSONL execution traces for /history and /retry replay."""

    def __init__(self, trace_file: Optional[Path] = None, max_entries: int = 300):
        self.trace_file = Path(trace_file or "logs/task_traces.jsonl")
        self.max_entries = max_entries
        self.trace_file.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        channel: str,
        user_input: str,
        tool_name: Optional[str],
        tool_args: Optional[Dict[str, Any]],
        tool_result: Optional[str],
        reply_text: str,
        latency_ms: float,
        status: str = "success",
    ) -> TaskTrace:
        verified_ok, verify_note = verify_tool_outcome(tool_name, tool_result, status=status)
        effective_status = status if verified_ok else ("partial_or_failed" if status == "success" else status)
        trace = TaskTrace(
            trace_id=f"trace_{uuid.uuid4().hex[:6]}",
            ts=datetime.now(timezone.utc).isoformat(),
            channel=channel,
            user_input=(user_input or "").strip()[:300],
            tool_name=tool_name,
            tool_args=tool_args if isinstance(tool_args, dict) else None,
            latency_ms=round(float(latency_ms), 1),
            status=effective_status,
            verified_ok=verified_ok,
            verify_note=verify_note,
            summary=(reply_text or "").strip().replace("\n", " ")[:180],
        )
        try:
            with self.trace_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(asdict(trace), ensure_ascii=False) + "\n")
            self._compact_if_needed()
        except Exception as e:
            logger.debug(f"Task trace write note: {e}")
        return trace

    def _compact_if_needed(self) -> None:
        try:
            lines = self.trace_file.read_text(encoding="utf-8").splitlines()
            if len(lines) > self.max_entries * 2:
                kept = lines[-self.max_entries :]
                self.trace_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
        except Exception:
            pass

    def _load_all(self) -> List[TaskTrace]:
        if not self.trace_file.is_file():
            return []
        traces: List[TaskTrace] = []
        try:
            for line in self.trace_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    traces.append(TaskTrace(**data))
                except Exception:
                    continue
        except Exception:
            pass
        return traces

    def recent(self, limit: int = 8) -> List[TaskTrace]:
        items = self._load_all()
        return list(reversed(items[-max(1, min(30, int(limit))) :]))

    def get(self, trace_id: str) -> Optional[TaskTrace]:
        tid = (trace_id or "").strip()
        if not tid:
            return None
        for item in reversed(self._load_all()):
            if item.trace_id == tid:
                return item
        return None

    def format_history(self, limit: int = 8) -> str:
        items = self.recent(limit=limit)
        if not items:
            return "No recent execution traces recorded yet, sir."
        lines = [f"Recent execution history (latest {len(items)}), sir:"]
        for t in items:
            icon = "✅" if t.verified_ok else "⚠️"
            tool_tag = f" [{t.tool_name}]" if t.tool_name else " [chat]"
            lines.append(f"{icon} {t.trace_id}{tool_tag} ({t.latency_ms:.0f} ms) — {t.user_input[:70]}")
        lines.append("Use '/retry <trace_id>' (or '/retry <trace_id> <changes>') to replay a task.")
        return "\n".join(lines)


task_tracer = TaskTracer()
