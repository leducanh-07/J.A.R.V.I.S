"""
J.A.R.V.I.S. 3.x Grounded LMS Question Solver
Solves Rikkei LMS E-Learning checkpoints:
1. Video pop-up checkpoints (with optional screenshot multimodal context)
2. Reading open-ended rich-text questions (Vietnamese academic prose, evidence-grounded, feedback-aware)
3. 100%-threshold MCQ quizzes (wrong-history exclusion, web verification, critic cross-check)

Routing:
- Cloud multimodal via ModelRouter when cloud credentials are configured.
- Local fallback strictly on base `qwen2.5:7b` (`num_ctx=3072`) — NEVER `jarvis:latest` (English-only Modelfile) —
  with GPU saturation guard (`_is_gpu_saturated_by_other_app`).
"""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

import ollama

from jarvis.core.model_router import ModelRouter, model_router
from jarvis.schemas.search import WebSearchSchema

# Lazily resolved inside verify_with_web_search to avoid heavy jarvis.tools.__init__ COM side-effects on import,
# while still allowing unit tests to patch `jarvis.modules.lms_question_solver.handle_web_search`.
handle_web_search: Any = None

logger = logging.getLogger("jarvis.modules.lms_question_solver")

_VIETNAMESE_DIACRITIC_RE = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]",
    re.IGNORECASE,
)
_WORD_RE = re.compile(
    r"[a-zA-Z0-9_àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]+",
    re.IGNORECASE,
)
_NUMBER_OR_COMPLEXITY_RE = re.compile(r"(?:\bO\([^)]+\)|\b\d+(?:[.,]\d+)?(?:\s*(?:%|ms|s|ns|MB|KB|GB|phần tử|bước))?)", re.IGNORECASE)
_TABLE_LINE_RE = re.compile(r"(?:\|.+\|)|(?:\t.+)")
_SIM_BLOCK_RE = re.compile(r"(?i)(?:mục\s*2\.4|\b2\.4\b|mô phỏng|simulation|bảng\s*\d+(?:\.\d+)?)")
_HEADING_RE = re.compile(r"^(?:#{1,6}\s+.+|\d+(?:\.\d+)*\.?\s+\S.+|bảng\s+\d+(?:\.\d+)?.*)", re.IGNORECASE)
_MCQ_LETTERS = ("A", "B", "C", "D")

_STOPWORDS = {
    "và", "là", "của", "trong", "cho", "với", "các", "một", "được", "khi", "nào",
    "sau", "đây", "có", "không", "từ", "để", "như", "thế", "tại", "sao", "về",
    "hãy", "nêu", "trình", "bày", "giải", "thích", "câu", "hỏi", "đáp", "án",
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "what",
    "which", "how", "why", "into", "about",
}

_VI_ACADEMIC_SYSTEM_PROMPT = (
    "Bạn là trợ lý học thuật tiếng Việt chuyên ngành Khoa học Máy tính và Kỹ thuật Phần mềm. "
    "Trả lời chính xác, khách quan, súc tích, bám sát tuyệt đối tài liệu bài đọc được cung cấp "
    "(số liệu, bảng biểu, kết quả mô phỏng, độ phức tạp thuật toán, đoạn mã). "
    "KHÔNG sử dụng cách xưng hô 'sir' hay tiếng Anh khi câu hỏi là tiếng Việt. "
    "Tuân thủ chặt chẽ định dạng đầu ra được yêu cầu."
)

_CRITIC_SYSTEM_PROMPT = (
    "Bạn là chuyên gia phản biện kiểm định đáp án trắc nghiệm học thuật (Critic). "
    "Nhiệm vụ của bạn là kiểm tra chéo đáp án nháp dựa trên tài liệu bài đọc, kết quả tìm kiếm web (nếu có), "
    "và danh sách đáp án đã bị loại trừ. Nếu đáp án nháp sai hoặc thiếu căn cứ, hãy sửa sang đáp án chính xác nhất. "
    "Chỉ trả về JSON hợp lệ theo đúng cấu trúc yêu cầu."
)


def _has_vietnamese(text: str) -> bool:
    return bool(_VIETNAMESE_DIACRITIC_RE.search(text or ""))


def _tokenize(text: str) -> List[str]:
    return [t.lower() for t in _WORD_RE.findall(text or "") if len(t) >= 2 and t.lower() not in _STOPWORDS]


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    """Extracts a JSON object from raw LLM output (supports fenced ```json``` blocks and surrounding prose)."""
    if not raw_text:
        return None
    txt = raw_text.strip()
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        try:
            parsed = json.loads(fenced.group(1))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(txt[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


def _normalize_option_text(text: str) -> str:
    cleaned = re.sub(r"^\s*[A-Da-d][\.\)\:\-]\s*", "", (text or "").strip())
    return " ".join(cleaned.lower().split())


class ContextAndWebResearcher:
    """Packs structured reading context for 3072-token local context windows and verifies facts via live web search."""

    def _split_structured_chunks(self, reading_text: str) -> List[Dict[str, Any]]:
        """Splits reading material into semantic chunks: code blocks, tables, simulation 2.4 blocks, headings, paragraphs."""
        lines = reading_text.replace("\r\n", "\n").split("\n")
        chunks: List[Dict[str, Any]] = []
        buf: List[str] = []
        buf_kind = "text"
        in_code = False

        def _flush() -> None:
            nonlocal buf, buf_kind
            content = "\n".join(buf).strip()
            if content:
                kind = buf_kind
                if _SIM_BLOCK_RE.search(content):
                    kind = "simulation"
                chunks.append({"idx": len(chunks), "kind": kind, "text": content})
            buf = []
            buf_kind = "text"

        for line in lines:
            stripped = line.strip()
            if stripped.startswith("```"):
                if not in_code:
                    _flush()
                    in_code = True
                    buf_kind = "code"
                    buf.append(line)
                else:
                    buf.append(line)
                    in_code = False
                    _flush()
                continue

            if in_code:
                buf.append(line)
                continue

            if not stripped:
                _flush()
                continue

            is_table = bool(_TABLE_LINE_RE.search(line))
            is_heading = bool(_HEADING_RE.match(stripped))

            if is_heading:
                _flush()
                buf_kind = "heading"
                buf.append(line)
                continue

            if is_table:
                if buf and buf_kind not in ("table", "heading"):
                    _flush()
                buf_kind = "table"
                buf.append(line)
                continue

            if buf_kind == "table" and not is_table:
                _flush()

            buf.append(line)

        _flush()
        return chunks

    def build_grounded_context(self, reading_text: str, question: str, max_chars: int = 5400) -> str:
        """
        Splits reading text into structured chunks (headings, tables, code blocks, simulation 2.4 blocks),
        ranks chunks by relevance to `question` while prioritizing tables/simulations/numbers,
        and packs within `max_chars` (<= ~1800 tokens for local num_ctx=3072).
        """
        raw = (reading_text or "").strip()
        if not raw:
            return ""
        if max_chars <= 0:
            return ""
        if len(raw) <= max_chars:
            return raw

        chunks = self._split_structured_chunks(raw)
        if not chunks:
            return raw[:max_chars]

        q_tokens = set(_tokenize(question))
        q_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", question or ""))

        scored: List[Tuple[float, Dict[str, Any]]] = []
        for ch in chunks:
            txt = ch["text"]
            c_tokens = set(_tokenize(txt))
            overlap = len(q_tokens & c_tokens)
            score = overlap * 3.0

            if q_tokens:
                score += (overlap / max(1, len(q_tokens))) * 4.0

            # Prioritize tables, simulation 2.4 blocks, code blocks, and numerical evidence
            kind = ch["kind"]
            if kind == "simulation":
                score += 6.0
            elif kind == "table":
                score += 5.0
            elif kind == "code":
                score += 3.5
            elif kind == "heading":
                score += 2.0

            num_matches = _NUMBER_OR_COMPLEXITY_RE.findall(txt)
            if num_matches:
                score += min(4.0, 0.8 * len(num_matches))

            if q_nums:
                c_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", txt))
                score += len(q_nums & c_nums) * 4.0

            scored.append((score, ch))

        scored.sort(key=lambda item: (-item[0], item[1]["idx"]))

        selected: List[Dict[str, Any]] = []
        used_chars = 0
        sep_len = 2  # "\n\n"

        for _score, ch in scored:
            text = ch["text"]
            addition = len(text) + (sep_len if selected else 0)
            if used_chars + addition <= max_chars:
                selected.append(ch)
                used_chars += addition
            elif not selected:
                # First chunk alone exceeds max_chars; include truncated head
                truncated = dict(ch)
                truncated["text"] = text[:max_chars]
                selected.append(truncated)
                used_chars = len(truncated["text"])
                break

        # Restore original reading order for coherent flow
        selected.sort(key=lambda ch: ch["idx"])
        packed = "\n\n".join(ch["text"] for ch in selected)
        return packed[:max_chars]

    async def verify_with_web_search(self, query: str, max_results: int = 3) -> str:
        """Calls handle_web_search safely, returning empty string on network or tool failure."""
        clean_query = (query or "").strip()
        if not clean_query:
            return ""
        clamped = max(1, min(6, int(max_results)))
        try:
            search_fn = handle_web_search
            if search_fn is None:
                from jarvis.tools.search_tool import handle_web_search as _handle_web_search
                search_fn = _handle_web_search
            result = await search_fn(WebSearchSchema(query=clean_query, max_results=clamped))
            if not result or result.startswith("No live web results"):
                return ""
            return result.strip()
        except Exception as e:
            logger.debug(f"LMS web verification fallback: {e}")
            return ""


class QualityAuditChecker:
    """Scores draft LMS answers against 'Done Well' checks and returns actionable fixes."""

    def audit_open_ended(
        self,
        question: str,
        draft_answer: str,
        reading_context: str = "",
        feedback: Optional[str] = None,
    ) -> Dict[str, Any]:
        fixes: List[str] = []
        score = 1.0
        needs_web_search = False

        ans = (draft_answer or "").strip()
        if not ans:
            return {
                "passed": False,
                "score": 0.0,
                "fixes": ["Câu trả lời đang trống; cần viết câu trả lời đầy đủ dựa trên bài đọc."],
                "needs_web_search": not bool((reading_context or "").strip()),
            }

        if len(ans) < 25:
            score -= 0.35
            fixes.append("Câu trả lời quá ngắn; cần giải thích rõ ràng và bổ sung dẫn chứng cụ thể.")

        # Vietnamese language check when question is in Vietnamese
        if _has_vietnamese(question):
            if not _has_vietnamese(ans):
                score -= 0.45
                fixes.append("Câu hỏi bằng tiếng Việt nhưng câu trả lời không có dấu tiếng Việt; bắt buộc viết bằng tiếng Việt chuẩn.")
            if re.search(r"\b(?:sir|certainly,?\s+sir|of course,?\s+sir)\b", ans, re.IGNORECASE):
                score -= 0.25
                fixes.append("Loại bỏ xưng hô tiếng Anh ('sir') và giữ văn phong học thuật tiếng Việt.")

        # Evidence / grounding check against reading context
        if (reading_context or "").strip():
            ctx_tokens = set(_tokenize(reading_context))
            ans_tokens = set(_tokenize(ans))
            overlap = len(ctx_tokens & ans_tokens)
            if ctx_tokens and overlap < 2:
                score -= 0.30
                fixes.append("Thiếu dẫn chứng/thuật ngữ từ tài liệu bài đọc; cần trích dẫn cụ thể khái niệm, số liệu hoặc kết quả mô phỏng trong bài.")
                needs_web_search = True
        else:
            needs_web_search = True

        # Check if feedback points were addressed (basic keyword presence check)
        if feedback and feedback.strip():
            fb_tokens = set(_tokenize(feedback))
            ans_tokens = set(_tokenize(ans))
            if fb_tokens and len(fb_tokens & ans_tokens) == 0:
                score -= 0.15
                fixes.append("Cần khắc phục trực tiếp các điểm đã được nêu trong mục Nhận xét của hệ thống chấm.")

        score = max(0.0, min(1.0, round(score, 2)))
        passed = score >= 0.75 and len(fixes) == 0
        return {
            "passed": passed,
            "score": score,
            "fixes": fixes,
            "needs_web_search": needs_web_search,
        }

    def audit_mcq(
        self,
        question: str,
        options: List[str],
        choice: str,
        reason: str = "",
        confidence: str = "medium",
        reading_context: str = "",
        wrong_history: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        fixes: List[str] = []
        score = 1.0
        needs_web_search = False

        norm_choice = (choice or "").strip().upper()
        valid_letters = list(_MCQ_LETTERS[: max(1, min(4, len(options) or 4))])

        if norm_choice not in valid_letters:
            score -= 0.60
            fixes.append(f"Lựa chọn '{choice}' không hợp lệ; phải thuộc {valid_letters}.")
            needs_web_search = True

        # Never pick a choice in wrong_history
        wrong_letters = _resolve_wrong_mcq_letters(options, wrong_history)
        if norm_choice in wrong_letters:
            score -= 0.70
            fixes.append(f"Đáp án '{norm_choice}' nằm trong lịch sử đã chọn sai ({sorted(wrong_letters)}); bắt buộc chọn phương án khác.")
            needs_web_search = True

        if not (reason or "").strip():
            score -= 0.25
            fixes.append("Thiếu lập luận/dẫn chứng giải thích cho đáp án đã chọn.")
        elif (reading_context or "").strip():
            ctx_tokens = set(_tokenize(reading_context))
            reason_tokens = set(_tokenize(reason))
            if ctx_tokens and len(ctx_tokens & reason_tokens) == 0:
                score -= 0.15
                fixes.append("Lập luận chưa bám sát thuật ngữ/dẫn chứng trong tài liệu bài đọc.")

        if (confidence or "").lower() != "high":
            needs_web_search = True

        score = max(0.0, min(1.0, round(score, 2)))
        passed = score >= 0.75 and len(fixes) == 0
        return {
            "passed": passed,
            "score": score,
            "fixes": fixes,
            "needs_web_search": needs_web_search,
        }

    def audit_video_popup(
        self,
        question: str,
        options: List[str],
        choice_idx: int,
        wrong_options: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        fixes: List[str] = []
        score = 1.0
        needs_web_search = False

        if not options:
            return {"passed": False, "score": 0.0, "fixes": ["Không có danh sách đáp án."], "needs_web_search": False}

        if not isinstance(choice_idx, int) or choice_idx < 0 or choice_idx >= len(options):
            score -= 0.70
            fixes.append(f"Chỉ số đáp án {choice_idx} nằm ngoài phạm vi 0..{len(options) - 1}.")
            needs_web_search = True
        else:
            wrong_indices = _resolve_wrong_option_indices(options, wrong_options)
            if choice_idx in wrong_indices and len(wrong_indices) < len(options):
                score -= 0.70
                fixes.append(f"Đáp án '{options[choice_idx]}' đã bị loại trong wrong_options; phải chọn đáp án khác.")
                needs_web_search = True

        score = max(0.0, min(1.0, round(score, 2)))
        passed = score >= 0.75 and len(fixes) == 0
        return {
            "passed": passed,
            "score": score,
            "fixes": fixes,
            "needs_web_search": needs_web_search,
        }

    def audit(
        self,
        task_type: str,
        question: str,
        draft: Any,
        options: Optional[List[str]] = None,
        reading_context: str = "",
        wrong_history: Optional[List[str]] = None,
        confidence: str = "medium",
        reason: str = "",
        feedback: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Unified dispatcher for open_ended, mcq, and video_popup audits."""
        kind = (task_type or "").strip().lower()
        if kind == "mcq":
            return self.audit_mcq(
                question=question,
                options=options or [],
                choice=str(draft or ""),
                reason=reason,
                confidence=confidence,
                reading_context=reading_context,
                wrong_history=wrong_history,
            )
        if kind == "video_popup":
            idx = draft if isinstance(draft, int) else -1
            return self.audit_video_popup(
                question=question,
                options=options or [],
                choice_idx=idx,
                wrong_options=wrong_history,
            )
        return self.audit_open_ended(
            question=question,
            draft_answer=str(draft or ""),
            reading_context=reading_context,
            feedback=feedback,
        )


def _resolve_wrong_option_indices(options: List[str], wrong_options: Optional[List[str]]) -> set[int]:
    """Maps wrong option strings (exact text, normalized text, letter A-D, or index string) to 0-based indices."""
    wrong_indices: set[int] = set()
    if not wrong_options or not options:
        return wrong_indices

    norm_opts = [_normalize_option_text(o) for o in options]
    for w in wrong_options:
        if w is None:
            continue
        w_str = str(w).strip()
        if not w_str:
            continue
        # Match letter A..D
        if len(w_str) == 1 and w_str.upper() in _MCQ_LETTERS:
            idx = _MCQ_LETTERS.index(w_str.upper())
            if idx < len(options):
                wrong_indices.add(idx)
                continue
        # Match numeric index
        if w_str.isdigit():
            idx = int(w_str)
            if 0 <= idx < len(options):
                wrong_indices.add(idx)
                continue
        # Match option text
        w_norm = _normalize_option_text(w_str)
        for i, n_opt in enumerate(norm_opts):
            if w_norm == n_opt or (w_norm and w_norm in n_opt and len(w_norm) >= 4):
                wrong_indices.add(i)
    return wrong_indices


def _resolve_wrong_mcq_letters(options: List[str], wrong_history: Optional[List[str]]) -> set[str]:
    """Maps wrong_history entries (letters 'A'..'D' or option texts) to uppercase MCQ letters."""
    letters: set[str] = set()
    if not wrong_history:
        return letters
    for w in wrong_history:
        if not w:
            continue
        w_str = str(w).strip()
        if len(w_str) == 1 and w_str.upper() in _MCQ_LETTERS:
            letters.add(w_str.upper())
            continue
        m_prefix = re.match(r"^\s*([A-Da-d])[\.\)\:\-\s]", w_str)
        if m_prefix and not options:
            letters.add(m_prefix.group(1).upper())
            continue
        if options:
            for idx in _resolve_wrong_option_indices(options, [w_str]):
                if idx < len(_MCQ_LETTERS):
                    letters.add(_MCQ_LETTERS[idx])
    return letters


def _parse_mcq_response(
    raw_text: Optional[str],
    options: List[str],
    wrong_letters: set[str],
) -> Tuple[Optional[str], str, str]:
    """Parses (choice_letter, confidence, reason) from LLM output."""
    valid_letters = list(_MCQ_LETTERS[: max(1, min(4, len(options) or 4))])
    if not raw_text:
        return None, "low", ""

    data = _extract_json_object(raw_text)
    if data:
        raw_choice = str(data.get("choice") or "").strip().upper()
        if len(raw_choice) > 1 and raw_choice[0] in valid_letters:
            raw_choice = raw_choice[0]
        choice = raw_choice if raw_choice in valid_letters else None
        conf = str(data.get("confidence") or "medium").strip().lower()
        if conf not in {"high", "medium", "low"}:
            conf = "medium"
        reason = str(data.get("reason") or "").strip()
        return choice, conf, reason

    # Regex fallback for semi-structured output
    m_choice = re.search(r"(?:choice|đáp án|chọn)\s*[:=\-]?\s*[\"']?([A-D])\b", raw_text, re.IGNORECASE)
    if m_choice and m_choice.group(1).upper() in valid_letters:
        return m_choice.group(1).upper(), "medium", raw_text.strip()[:300]

    m_standalone = re.search(r"\b([A-D])\b", raw_text)
    if m_standalone and m_standalone.group(1).upper() in valid_letters:
        letter = m_standalone.group(1).upper()
        if letter not in wrong_letters:
            return letter, "low", raw_text.strip()[:300]

    return None, "low", raw_text.strip()[:300]


def _parse_popup_index(raw_text: Optional[str], options: List[str]) -> Optional[int]:
    """Parses a 0-based option index from LLM output."""
    if not raw_text or not options:
        return None

    data = _extract_json_object(raw_text)
    if data:
        if "index" in data:
            try:
                idx = int(data["index"])
                if 0 <= idx < len(options):
                    return idx
            except Exception:
                pass
        if "choice" in data:
            ch = str(data["choice"]).strip()
            if ch.isdigit() and 0 <= int(ch) < len(options):
                return int(ch)
            if len(ch) == 1 and ch.upper() in _MCQ_LETTERS:
                idx = _MCQ_LETTERS.index(ch.upper())
                if idx < len(options):
                    return idx
            norm_ch = _normalize_option_text(ch)
            for i, opt in enumerate(options):
                if norm_ch == _normalize_option_text(opt):
                    return i

    # Fallback: match option text directly
    low_raw = raw_text.lower()
    for i, opt in enumerate(options):
        norm_opt = _normalize_option_text(opt)
        if norm_opt and norm_opt in low_raw:
            return i

    # Fallback: match index number
    m_idx = re.search(r"(?:index|chỉ số|đáp án)\s*[:=\-]?\s*(\d+)", raw_text, re.IGNORECASE)
    if m_idx:
        idx = int(m_idx.group(1))
        if 0 <= idx < len(options):
            return idx

    return None


_SAFE_AST_BLOCKED_CALLS = {
    "open", "exec", "eval", "compile", "__import__", "input",
    "getattr", "setattr", "delattr", "globals", "locals", "vars", "breakpoint", "exit", "quit",
}


def _extract_python_code_from_question(question: str) -> Optional[str]:
    """Extracts an executable Python snippet from Vietnamese/English MCQ questions when present."""
    if not question:
        return None
    q = question.replace("\r\n", "\n").replace("\r", "\n")

    # 1) Explicit fenced code block
    m_fence = re.search(r"```(?:python|py)?\s*\n([\s\S]+?)\n```", q, re.IGNORECASE)
    if m_fence:
        return m_fence.group(1).strip()

    # 2) Inline code attached right after Vietnamese prompt (e.g. 'Đoạn mã sau in ra gì?a = [3, 1, 2]\n...')
    normalized = re.sub(r"([?:.])\s*(?=(?:def |for |while |if |[a-zA-Z_][a-zA-Z0-9_]*\s*=|print\())", r"\1\n", q)
    lines = normalized.splitlines()

    code_lines: List[str] = []
    in_code = False
    code_start_re = re.compile(
        r"^\s*(?:def\s+\w+\(|class\s+\w+|for\s+\w+\s+in\s+|while\s+|if\s+|elif\s+|else\s*:|return\b|print\(|[a-zA-Z_][a-zA-Z0-9_]*\s*=)"
    )
    for ln in lines:
        stripped = ln.strip()
        if not stripped:
            if in_code and code_lines:
                code_lines.append("")
            continue
        # Strip inline Vietnamese prose wrapping a variable assignment like 'Với students = [...] , một bạn...'
        m_inline_assign = re.search(
            r"([a-zA-Z_][a-zA-Z0-9_]*\s*=\s*[\[\(\{].+[\]\)\}])",
            stripped,
        )
        if not in_code and m_inline_assign and not code_start_re.match(ln):
            code_lines.append(m_inline_assign.group(1))
            continue

        if code_start_re.match(ln) or (in_code and (ln.startswith((" ", "\t")) or stripped.startswith(("print(", "result.", "s.", "a.", "b.")))):
            # Stop if line is clearly Vietnamese prose question
            if re.search(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", stripped) and not re.search(r'["\']', stripped):
                if in_code:
                    in_code = False
                continue
            in_code = True
            code_lines.append(ln)
        else:
            in_code = False

    snippet = "\n".join(code_lines).strip()
    if not snippet or len(snippet) < 8:
        return None
    # Only run if it looks like real Python computation (assignment/def/print/sorted/sort)
    if not any(tok in snippet for tok in ("print(", "sorted(", ".sort(", "def ", "while ", "for ")):
        return None
    # Auto-print last assigned variable if no explicit print() exists (e.g. 'step1 = ...; step2 = ...')
    if "print(" not in snippet:
        last_line = [l.strip() for l in snippet.splitlines() if l.strip()][-1]
        m_var = re.match(r"^([a-zA-Z_][a-zA-Z0-9_]*)\s*=", last_line)
        if m_var:
            snippet += f"\nprint({m_var.group(1)})"
    return snippet


def _is_safe_python_ast(code: str) -> bool:
    """Rejects imports, dunder access, file/network/OS calls before sandbox execution."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return False
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            return False
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            return False
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _SAFE_AST_BLOCKED_CALLS:
                return False
    return True


def _safe_eval_python_question(question: str) -> Optional[Dict[str, str]]:
    """Executes an extracted pure-Python quiz snippet in an isolated subprocess (2s timeout, no I/O)."""
    snippet = _extract_python_code_from_question(question)
    if not snippet or not _is_safe_python_ast(snippet):
        return None

    harness = (
        "import builtins, sys\n"
        "try:\n"
        "    sys.stdout.reconfigure(encoding='utf-8')\n"
        "except Exception:\n"
        "    pass\n"
        "SAFE = {k: getattr(builtins, k) for k in ("
        "'abs','all','any','bool','dict','enumerate','Exception','False','filter','float',"
        "'IndexError','int','isinstance','KeyError','len','list','map','max','min','None',"
        "'print','range','reversed','round','set','sorted','str','sum','True','tuple','type','TypeError','ValueError','zip'"
        ") if hasattr(builtins, k)}\n"
        f"code = {snippet!r}\n"
        "env = {'__builtins__': SAFE}\n"
        "try:\n"
        "    exec(compile(code, '<quiz>', 'exec'), env, env)\n"
        "except Exception as exc:\n"
        "    print(f'__ERR__:{type(exc).__name__}:{exc}')\n"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-S", "-c", harness],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
        )
        out = (proc.stdout or "").strip()
        if not out:
            return None
        if out.startswith("__ERR__:"):
            return {"stdout": "", "error": out.replace("__ERR__:", "", 1).strip(), "snippet": snippet}
        return {"stdout": out[:400], "error": "", "snippet": snippet}
    except Exception:
        return None


def _match_sandbox_output_to_option(
    sandbox_res: Dict[str, str],
    options: List[str],
    valid_letters: List[str],
    wrong_letters: set[str],
) -> Optional[str]:
    """Returns the unique MCQ letter A..D if sandbox stdout/error matches exactly one valid option."""
    stdout = (sandbox_res.get("stdout") or "").strip()
    err = (sandbox_res.get("error") or "").strip()

    def _norm(s: str) -> str:
        return re.sub(r"\s+", " ", s.replace('"', "'")).strip().lower()

    matched: List[str] = []
    for i, opt in enumerate(options[: len(valid_letters)]):
        lt = valid_letters[i]
        if lt in wrong_letters:
            continue
        opt_body = re.sub(r"^[A-Da-d][\.\)\:\-\s]+", "", opt.strip()).strip()
        n_opt = _norm(opt_body)
        if stdout:
            n_out = _norm(stdout)
            if n_opt == n_out or n_out == n_opt.strip("`"):
                matched.append(lt)
        elif err:
            err_type = err.split(":", 1)[0].lower()
            if err_type and err_type in n_opt and any(k in n_opt for k in ("lỗi", "error", "báo lỗi")):
                matched.append(lt)
    return matched[0] if len(matched) == 1 else None


class LMSQuestionSolver:
    """
    Hybrid Cloud + Local (`qwen2.5:7b`) LMS Question Solver with Quality Audit Loop,
    Web Search verification, Critic cross-check, and GPU saturation guard.
    """

    def __init__(
        self,
        local_model: str = "qwen2.5:7b",
        router: Optional[ModelRouter] = None,
        researcher: Optional[ContextAndWebResearcher] = None,
        checker: Optional[QualityAuditChecker] = None,
        gpu_wait_max_sec: int = 60,
    ):
        # CRITICAL: Never use jarvis:latest (English-only British persona in Modelfile)
        if not local_model or "jarvis" in local_model.lower():
            logger.warning("LMSQuestionSolver overriding '%s' with base 'qwen2.5:7b' for Vietnamese academic accuracy.", local_model)
            local_model = "qwen2.5:7b"
        self.local_model = local_model
        self.router = router if router is not None else model_router
        self.researcher = researcher if researcher is not None else ContextAndWebResearcher()
        self.checker = checker if checker is not None else QualityAuditChecker()
        self.gpu_wait_max_sec = max(0, int(gpu_wait_max_sec))

    async def _wait_for_gpu_if_saturated(self) -> None:
        """Waits in 5s increments up to gpu_wait_max_sec when another app is saturating GPU VRAM."""
        try:
            from jarvis.core.kernel import _is_gpu_saturated_by_other_app
        except Exception:
            return

        waited = 0
        while waited < self.gpu_wait_max_sec:
            try:
                saturated = _is_gpu_saturated_by_other_app()
            except Exception:
                saturated = False
            if not saturated:
                return
            step = min(5, self.gpu_wait_max_sec - waited)
            logger.info("GPU saturated by another app; waiting %ss before local qwen2.5:7b call (%s/%ss).", step, waited, self.gpu_wait_max_sec)
            await asyncio.sleep(step)
            waited += step

    def _call_local_ollama_sync(self, prompt: str, system_prompt: str) -> Optional[str]:
        host = os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434"
        client = ollama.Client(host=host, timeout=45.0)
        resp = client.chat(
            model=self.local_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            options={"num_ctx": 3072, "temperature": 0.15},
        )
        content = getattr(getattr(resp, "message", None), "content", None)
        if content is None and isinstance(resp, dict):
            content = resp.get("message", {}).get("content", "")
        return (content or "").strip() or None

    async def _invoke_llm(
        self,
        prompt: str,
        system_prompt: str = _VI_ACADEMIC_SYSTEM_PROMPT,
        image_bytes: Optional[bytes] = None,
    ) -> Optional[str]:
        """Routes to Cloud Multimodal first when credentials exist, else falls back to local qwen2.5:7b."""
        if self.router is not None and self.router.has_cloud_credentials():
            try:
                cloud_reply = await self.router.call_cloud_multimodal(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    image_bytes=image_bytes,
                )
                if cloud_reply:
                    return cloud_reply.strip()
            except Exception as e:
                logger.warning("Cloud multimodal solver failed, falling back to local %s: %s", self.local_model, e)

        await self._wait_for_gpu_if_saturated()
        try:
            return await asyncio.to_thread(self._call_local_ollama_sync, prompt, system_prompt)
        except Exception as e:
            logger.error("Local Ollama solver (%s) failed: %s", self.local_model, e)
            return None

    async def solve_video_popup(
        self,
        question: str,
        options: List[str],
        lesson_title: str,
        screenshot_bytes: Optional[bytes] = None,
        wrong_options: Optional[List[str]] = None,
    ) -> int:
        """
        Solves an in-video pop-up checkpoint and returns the 0-based index of the best option.
        Never selects an option in `wrong_options` if valid alternatives remain.
        """
        if not options:
            return 0

        wrong_indices = _resolve_wrong_option_indices(options, wrong_options)
        valid_indices = [i for i in range(len(options)) if i not in wrong_indices]
        if len(valid_indices) == 1:
            return valid_indices[0]

        web_notes = ""
        if wrong_options:
            web_notes = await self.researcher.verify_with_web_search(f"{lesson_title} {question}", max_results=3)

        formatted_opts = "\n".join(
            f"{i}. {opt}{' [ĐÃ LOẠI - KHÔNG CHỌN]' if i in wrong_indices else ''}"
            for i, opt in enumerate(options)
        )

        fixes_note = ""
        chosen_idx: Optional[int] = None

        for _round in range(2):
            prompt = (
                f"Bài học: {lesson_title}\n"
                f"Câu hỏi pop-up giữa video: {question}\n"
                f"Các lựa chọn (chỉ số 0-based):\n{formatted_opts}\n"
            )
            if web_notes:
                prompt += f"\nThông tin tra cứu tham khảo:\n{web_notes[:1200]}\n"
            if fixes_note:
                prompt += f"\nYêu cầu sửa lỗi từ bộ kiểm định:\n{fixes_note}\n"
            prompt += (
                '\nHãy chọn đúng 1 chỉ số nguyên (0-based) cho đáp án chính xác nhất. '
                'Chỉ trả về JSON: {"index": <int>, "reason": "<ngắn gọn>"}'
            )

            raw = await self._invoke_llm(prompt, system_prompt=_VI_ACADEMIC_SYSTEM_PROMPT, image_bytes=screenshot_bytes)
            parsed_idx = _parse_popup_index(raw, options)
            if parsed_idx is not None:
                chosen_idx = parsed_idx

            audit = self.checker.audit_video_popup(
                question=question,
                options=options,
                choice_idx=chosen_idx if chosen_idx is not None else -1,
                wrong_options=wrong_options,
            )
            if audit["passed"] and chosen_idx is not None:
                return chosen_idx

            if audit["needs_web_search"] and not web_notes:
                web_notes = await self.researcher.verify_with_web_search(f"{lesson_title} {question}", max_results=3)
            fixes_note = "; ".join(audit["fixes"])

        # Deterministic safety guarantee: never pick a wrong option if valid alternatives remain
        if chosen_idx is not None and chosen_idx in valid_indices:
            return chosen_idx
        return valid_indices[0] if valid_indices else 0

    async def solve_reading_open_ended(
        self,
        question: str,
        reading_context: str,
        feedback: Optional[str] = None,
        hint: Optional[str] = None,
    ) -> str:
        """
        Solves an open-ended reading comprehension question in concise, evidence-grounded Vietnamese.
        Supports iterative refinement using LMS grading `feedback` and `hint`, plus up to 2 quality audit rounds.
        """
        grounded_ctx = self.researcher.build_grounded_context(reading_context, question, max_chars=5400)
        web_notes = ""
        fixes_note = ""
        best_answer = ""

        for _round in range(2):
            prompt_parts = [
                "Dựa chặt chẽ vào TÀI LIỆU BÀI ĐỌC dưới đây để trả lời câu hỏi tự luận kiểm tra bài đọc.",
                f"CÂU HỎI:\n{question}",
            ]
            if grounded_ctx:
                prompt_parts.append(f"TÀI LIỆU BÀI ĐỌC (đã trích lọc):\n{grounded_ctx}")
            if feedback:
                prompt_parts.append(f"NHẬN XÉT TỪ LẦN CHẤM TRƯỚC (cần khắc phục triệt để):\n{feedback}")
            if hint:
                prompt_parts.append(f"GỢI Ý ĐÁP ÁN:\n{hint}")
            if web_notes:
                prompt_parts.append(f"THÔNG TIN TRA CỨU BỔ SUNG:\n{web_notes[:1200]}")
            if fixes_note:
                prompt_parts.append(f"YÊU CẦU CHỈNH SỬA TỪ BỘ KIỂM ĐỊNH CHẤT LƯỢNG:\n{fixes_note}")

            prompt_parts.append(
                "YÊU CẦU TRẢ LỜI:\n"
                "- Trả lời ĐÚNG TRỌNG TÂM tất cả các ý trong câu hỏi trên, viết bằng tiếng Việt học thuật rõ ràng, súc tích (3-6 câu hoặc gạch đầu dòng ngắn gọn).\n"
                "- Dẫn chứng cụ thể số liệu, bảng biểu, trạng thái mô phỏng, độ phức tạp O(...) hoặc tên biến/đoạn mã có trong bài đọc.\n"
                "- Chỉ dùng văn bản thuần (plain text): KHÔNG dùng ký hiệu LaTeX như $...$ hay \\le, KHÔNG dùng markdown **in đậm**, `backtick` hay ###; dùng ký hiệu Unicode thông thường như <=, >=, !=, O(n + m).\n"
                "- Không mở đầu bằng lời chào, không dùng từ 'sir', không giải thích lan man ngoài đề."
            )
            prompt = "\n\n".join(prompt_parts)

            draft = await self._invoke_llm(prompt, system_prompt=_VI_ACADEMIC_SYSTEM_PROMPT)
            if draft:
                # Strip accidental markdown fences, inline markdown, and raw LaTeX so rich-text editor stays clean
                cleaned = re.sub(r"^```(?:markdown|text)?\s*|\s*```$", "", draft.strip(), flags=re.IGNORECASE).strip()
                cleaned = cleaned.replace("\\le", "<=").replace("\\ge", ">=").replace("\\neq", "!=").replace("\\times", "×")
                cleaned = re.sub(r"\$([^$\n]{1,80})\$", r"\1", cleaned)
                cleaned = cleaned.replace("**", "").replace("`", "")
                best_answer = cleaned.strip()

            audit = self.checker.audit_open_ended(
                question=question,
                draft_answer=best_answer,
                reading_context=grounded_ctx,
                feedback=feedback,
            )
            if audit["passed"]:
                return best_answer

            if audit["needs_web_search"] and not web_notes:
                web_notes = await self.researcher.verify_with_web_search(question, max_results=3)
            fixes_note = "; ".join(audit["fixes"])

        if best_answer:
            return best_answer

        # Emergency grounded fallback if all LLM backends failed
        if grounded_ctx:
            return f"Dựa trên tài liệu bài đọc: {grounded_ctx[:450].strip()}"
        return "Cần xem lại nội dung bài đọc để trả lời câu hỏi này."

    async def solve_mcq_quiz(
        self,
        question: str,
        options: List[str],
        reading_context: str,
        wrong_history: Optional[List[str]] = None,
        strict_audit: bool = False,
    ) -> Dict[str, Any]:
        """
        Solves a 100%-threshold MCQ quiz question with Quality Audit Loop (max 2 rounds),
        wrong_history exclusion, and Web Search + Critic cross-check when uncertain or audited.
        Returns:
            {"choice": "A"|"B"|"C"|"D", "confidence": "high"|"medium"|"low",
             "reason": str, "used_web_search": bool, "quality_rounds": int}
        """
        valid_letters = list(_MCQ_LETTERS[: max(1, min(4, len(options) or 4))])
        wrong_letters = _resolve_wrong_mcq_letters(options, wrong_history)
        remaining_letters = [lt for lt in valid_letters if lt not in wrong_letters]

        # Deterministic Python Sandbox Verification for coding MCQs (100% exact output in <50ms)
        sandbox_res = _safe_eval_python_question(question)
        sandbox_note = ""
        if sandbox_res:
            exact_lt = _match_sandbox_output_to_option(sandbox_res, options, valid_letters, wrong_letters)
            if exact_lt is not None:
                val_str = sandbox_res.get("stdout") or sandbox_res.get("error") or ""
                logger.info("LMSQuestionSolver: Python sandbox matched exact MCQ choice '%s' (output=%s).", exact_lt, val_str[:80])
                return {
                    "choice": exact_lt,
                    "confidence": "high",
                    "reason": f"Chạy kiểm chứng trực tiếp bằng Python sandbox cho kết quả chính xác: {val_str}",
                    "used_web_search": False,
                    "quality_rounds": 1,
                }
            val_str = sandbox_res.get("stdout") or f"Raised {sandbox_res.get('error')}"
            sandbox_note = f"KẾT QUẢ CHẠY THỬ PYTHON SANDBOX (100% CHÍNH XÁC — BẮT BUỘC DỰA VÀO ĐÂY):\n{val_str}"

        grounded_ctx = self.researcher.build_grounded_context(reading_context, question, max_chars=5400)
        formatted_opts = "\n".join(
            f"{valid_letters[i]}. {re.sub(r'^[A-Da-d][\\.\\)\\:\\-]\\s*', '', opt.strip())}"
            f"{' [ĐÃ CHỌN SAI TRƯỚC ĐÓ - CẤM CHỌN]' if valid_letters[i] in wrong_letters else ''}"
            for i, opt in enumerate(options[: len(valid_letters)])
        )

        used_web_search = False
        web_notes = ""
        fixes_note = ""
        quality_rounds = 0

        choice: Optional[str] = None
        confidence = "low"
        reason = ""

        # Quality Loop: Solver -> Checker -> Solver with exact fixes (max 2 rounds)
        for round_idx in range(1, 3):
            quality_rounds = round_idx
            prompt_parts = [
                f"CÂU HỎI TRẮC NGHIỆM:\n{question}",
                f"CÁC PHƯƠNG ÁN:\n{formatted_opts}",
            ]
            if grounded_ctx:
                prompt_parts.append(f"TÀI LIỆU BÀI ĐỌC:\n{grounded_ctx}")
            if sandbox_note:
                prompt_parts.append(sandbox_note)
            if wrong_letters:
                prompt_parts.append(f"CÁC ĐÁP ÁN ĐÃ SAI (TUYỆT ĐỐI KHÔNG CHỌN LẠI): {', '.join(sorted(wrong_letters))}")
            if web_notes:
                prompt_parts.append(f"KẾT QUẢ KIỂM CHỨNG WEB:\n{web_notes[:1200]}")
            if fixes_note:
                prompt_parts.append(f"LỖI CẦN SỬA TỪ BỘ KIỂM ĐỊNH:\n{fixes_note}")
            prompt_parts.append(
                'Chỉ trả về JSON hợp lệ theo định dạng: '
                '{"choice": "A"|"B"|"C"|"D", "confidence": "high"|"medium"|"low", "reason": "<giải thích ngắn gọn bằng tiếng Việt có dẫn chứng>"}'
            )

            raw = await self._invoke_llm("\n\n".join(prompt_parts), system_prompt=_VI_ACADEMIC_SYSTEM_PROMPT)
            parsed_choice, parsed_conf, parsed_reason = _parse_mcq_response(raw, options, wrong_letters)
            if parsed_choice is not None:
                choice = parsed_choice
                confidence = parsed_conf
                reason = parsed_reason

            audit = self.checker.audit_mcq(
                question=question,
                options=options,
                choice=choice or "",
                reason=reason,
                confidence=confidence,
                reading_context=grounded_ctx,
                wrong_history=wrong_history,
            )
            if audit["passed"]:
                break
            fixes_note = "; ".join(audit["fixes"])

        # Escalation: Web Search + Critic cross-check when uncertain, retrying after wrong_history, or strict_audit
        needs_critic = (confidence != "high") or bool(wrong_letters) or bool(strict_audit) or (choice is None)
        if needs_critic:
            if not web_notes:
                web_notes = await self.researcher.verify_with_web_search(question, max_results=3)
                used_web_search = True

            critic_parts = [
                "Hãy phản biện và kiểm chứng lại câu trả lời trắc nghiệm sau:",
                f"CÂU HỎI:\n{question}",
                f"CÁC PHƯƠNG ÁN:\n{formatted_opts}",
                f"ĐÁP ÁN NHÁP HIỆN TẠI: {choice or 'Chưa có'} (confidence={confidence})\nLập luận nháp: {reason or 'Không có'}",
            ]
            if grounded_ctx:
                critic_parts.append(f"TÀI LIỆU BÀI ĐỌC:\n{grounded_ctx[:3200]}")
            if web_notes:
                critic_parts.append(f"KẾT QUẢ TÌM KIẾM WEB:\n{web_notes[:1200]}")
            if wrong_letters:
                critic_parts.append(f"ĐÁP ÁN ĐÃ LOẠI (CẤM CHỌN): {', '.join(sorted(wrong_letters))}")
            critic_parts.append(
                'Hãy xác nhận hoặc sửa đáp án. Chỉ trả về JSON: '
                '{"choice": "A"|"B"|"C"|"D", "confidence": "high"|"medium"|"low", "reason": "<giải thích cuối cùng bằng tiếng Việt>"}'
            )

            critic_raw = await self._invoke_llm("\n\n".join(critic_parts), system_prompt=_CRITIC_SYSTEM_PROMPT)
            c_choice, c_conf, c_reason = _parse_mcq_response(critic_raw, options, wrong_letters)
            if c_choice is not None and (c_choice not in wrong_letters or not remaining_letters):
                choice = c_choice
                confidence = c_conf
                if c_reason:
                    reason = c_reason

        # Final hard guard: choice must be in A/B/C/D and never in wrong_history if alternatives exist
        if choice not in valid_letters or (choice in wrong_letters and remaining_letters):
            choice = remaining_letters[0] if remaining_letters else valid_letters[0]
            confidence = "low"
            if not reason:
                reason = f"Chọn phương án hợp lệ còn lại ({choice}) sau khi loại trừ lịch sử sai."

        return {
            "choice": choice,
            "confidence": confidence,
            "reason": reason or f"Đáp án {choice} phù hợp nhất với nội dung bài học.",
            "used_web_search": used_web_search,
            "quality_rounds": quality_rounds,
        }
