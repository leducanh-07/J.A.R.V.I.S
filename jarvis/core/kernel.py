"""
J.A.R.V.I.S. 2.0 Central Agent Kernel
Orchestrates multi-step ReAct tool calling, real-time token/sentence streaming,
bilingual semantic memory injection (PostgreSQL + bge-m3), and grounded British persona synthesis.
"""
import os
import re
import json
import time
import shutil
import asyncio
import inspect
import logging
import subprocess
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional, Callable, Tuple
from dataclasses import dataclass
import httpx
import ollama

from jarvis.core.tool_registry import registry
import jarvis.tools  # Ensures all tools register with registry

logger = logging.getLogger("jarvis.kernel")

# Tools that gather information and benefit from LLM synthesis or multi-step chaining
INFO_SYNTHESIS_TOOLS = {"web_search", "fetch_webpage", "recall_memory", "system_control", "parse_file", "browser_inspect", "read_clipboard"}
MAX_REACT_STEPS = 6
OLLAMA_CHAT_TIMEOUT_SEC = 30.0


def _get_gpu_vram_pressure() -> Optional[Tuple[int, int, int]]:
    """Returns (used_mb, total_mb, gpu_util_pct) quickly via nvidia-smi, or None if unavailable."""
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            encoding="utf-8",
            timeout=1.2,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        ).strip()
        parts = [int(float(p.strip())) for p in out.split(",")[:3]]
        if len(parts) == 3:
            return parts[0], parts[1], parts[2]
    except Exception:
        pass
    return None


def _is_gpu_saturated_by_other_app() -> bool:
    """Detects heavy game/3D load saturating VRAM (>88% used & high GPU load) when Ollama isn't active."""
    stats = _get_gpu_vram_pressure()
    if not stats:
        return False
    used_mb, total_mb, util_pct = stats
    if total_mb <= 0:
        return False
    vram_pct = (used_mb * 100.0) / total_mb
    if vram_pct >= 88.0 and util_pct >= 80:
        # Check if Ollama itself already holds VRAM via /api/ps
        try:
            with httpx.Client(timeout=0.8) as client:
                ps = client.get("http://127.0.0.1:11434/api/ps").json()
                models = ps.get("models") or []
                ollama_vram_mb = sum(int(m.get("size_vram", 0)) for m in models) // (1024 * 1024)
                if ollama_vram_mb < 2500:
                    return True
        except Exception:
            return True
    return False


def _user_requested_links(text: str) -> bool:
    """Returns True only when the user explicitly asks for links or URLs."""
    low = (text or "").lower()
    return any(w in low for w in ("link", "url", "đường dẫn", "liên kết", "website address"))


def _try_fast_path_dispatch(clean_input: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """
    Instant (<50ms) deterministic router for unambiguous OS, browser, window, volume, media, and screen commands.
    Avoids bge-m3 + LLM latency when intent and parameters are 100% explicit.
    """
    raw_clean = clean_input.strip().rstrip(".!?")
    low = raw_clean.lower()

    # Strip polite trailing suffixes for exact browser/device matching
    cmd_body = re.sub(r"\s+(?:please|for me|sir)$", "", raw_clean, flags=re.IGNORECASE).strip()
    cmd_low = cmd_body.lower()

    # Skip fast-path when user asks for analytical synthesis, explanation, or multi-part questions
    if any(w in low for w in ["summarize", "summary", "explain", "why ", "compare", "how much", "and also", "then "]):
        return None

    # -1. Unified Universal AXTree LMS 0-VRAM Fast-Path (Rikkei LMS, PTTC1 Moodle, any LMS URL, or Active Chrome Tab Resume)
    m_rikkei_url = re.search(r"(https?://lms-student\.rikkei\.edu\.vn/\S+)", raw_clean, re.IGNORECASE)
    if m_rikkei_url:
        target_url = m_rikkei_url.group(1).rstrip(".,);'\"")
        speed = "1x" if re.search(r"\b1x\b", low) else ("1.5x" if re.search(r"\b1\.5x\b", low) else "2x")
        max_items = 6
        if re.search(r"\b(?:1\s*bài|bài\s+này|this\s+lesson|only\s+this)\b", low):
            max_items = 1
        return "run_universal_lms", {
            "url": target_url,
            "goal": raw_clean,
            "max_items": max_items,
            "playback_speed": speed,
            "allow_auto_submit": True,
            "skip_assignments": True,
        }

    m_pttc_url = re.search(r"(https?://lms\.pttc1\.edu\.vn/\S+)", raw_clean, re.IGNORECASE)
    if m_pttc_url:
        target_url = m_pttc_url.group(1).rstrip(".,);'\"")
        speed = "1x" if re.search(r"\b1x\b", low) else ("1.5x" if re.search(r"\b1\.5x\b", low) else "2x")
        return "run_universal_lms", {
            "url": target_url,
            "goal": raw_clean,
            "max_items": 15,
            "playback_speed": speed,
            "allow_auto_submit": True,
            "skip_assignments": ("nộp bài tập" not in low and "mod_assign" not in low),
        }

    m_any_lms_url = re.search(r"(https?://\S+)", raw_clean, re.IGNORECASE)
    if m_any_lms_url and any(v in low for v in ("học bài", "tự học", "làm quiz", "làm trắc nghiệm", "e-learning", "elearning", "lms")):
        target_url = m_any_lms_url.group(1).rstrip(".,);'\"")
        speed = "1x" if re.search(r"\b1x\b", low) else ("1.5x" if re.search(r"\b1\.5x\b", low) else "2x")
        return "run_universal_lms", {
            "url": target_url,
            "goal": raw_clean,
            "max_items": 8,
            "playback_speed": speed,
            "allow_auto_submit": True,
            "skip_assignments": True,
        }

    # Active Chrome Tab Resume Fast-Path (prevents 7B LLM from hallucinating fake URLs like rikkeiacademy.com!)
    if any(
        p in low for p in (
            "học tiếp", "tiếp tục học", "học xong bài", "làm tiếp quiz", "làm tiếp bài",
            "xem cho xong", "lesson 1", "lesson 2", "lesson 3", "lesson 4", "quiz đã làm xong đâu",
            "chưa 100%", "tiếp tục lms", "continue learning",
        )
    ) and not any(w in low for w in ("giải thích", "explain", "tại sao", "why ")):
        speed = "1x" if re.search(r"\b1x\b", low) else ("1.5x" if re.search(r"\b1\.5x\b", low) else "2x")
        return "run_universal_lms", {
            "url": "ACTIVE_CHROME_TAB",
            "goal": raw_clean,
            "max_items": 6,
            "playback_speed": speed,
            "allow_auto_submit": True,
            "skip_assignments": True,
        }

    if any(k in low for k in ("rikkei", "e-learning", "elearning")) and any(
        v in low for v in ("học", "làm", "hoàn thành", "chạy", "study", "complete", "run")
    ):
        m_sess = re.search(r"\b(?:buổi|session)\s*(\d{1,2})\b", low)
        m_course = re.search(r"\bmôn\s+([^,.;!?]+)", raw_clean, re.IGNORECASE)
        course_name = ""
        if m_course:
            course_name = re.sub(
                r"\s+(?:trên\s+rikkei.*|rikkei.*|cho\s+tôi|giúp\s+tôi|hôm\s+nay|nhé|nha|đi)$",
                "",
                m_course.group(1).strip(),
                flags=re.IGNORECASE,
            ).strip()
        if not course_name and ("ctdl" in low or "cấu trúc dữ liệu" in low):
            course_name = "Cấu trúc dữ liệu"
        if course_name:
            speed = "1x" if re.search(r"\b1x\b", low) else ("1.5x" if re.search(r"\b1\.5x\b", low) else "2x")
            args = {
                "course_name": course_name,
                "max_lessons": 6,
                "playback_speed": speed,
                "include_mindmap": ("mindmap" in low),
                "allow_auto_submit": True,
            }
            if m_sess:
                args["session_number"] = int(m_sess.group(1))
            return "run_rikkei_elearning", args

    # 0. Direct Browser Search Bar / Navigation Fast-Path (bypasses web_search / RSS completely)
    m_type_browser = re.match(
        r"^(?:type|enter|input|write)\s+['\"]?(.+?)['\"]?\s+(?:on|in|into)\s+(?:the\s+)?(chrome|edge|browser)(?:\s+(?:search\s*bar|address\s*bar|url\s*bar|search\s*box))?$",
        cmd_body,
        re.IGNORECASE,
    )
    if m_type_browser:
        browser = "edge" if m_type_browser.group(2).lower() == "edge" else "chrome"
        return "browser_search", {"query": m_type_browser.group(1).strip(), "browser": browser, "submit": False}

    m_search_browser = re.match(
        r"^(?:search(?:\s+for)?|look\s+up|find)\s+['\"]?(.+?)['\"]?\s+(?:on|in)\s+(?:the\s+)?(chrome|edge|browser)(?:\s+search\s*bar)?$",
        cmd_body,
        re.IGNORECASE,
    )
    if m_search_browser:
        browser = "edge" if m_search_browser.group(2).lower() == "edge" else "chrome"
        return "browser_search", {"query": m_search_browser.group(1).strip(), "browser": browser, "submit": True}

    m_go_site = re.match(
        r"^(?:open|go\s+to|visit|navigate\s+to)\s+([a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?)(?:\s+(?:on|in)\s+(chrome|edge|browser))?$",
        cmd_body,
        re.IGNORECASE,
    )
    if m_go_site:
        browser = "edge" if (m_go_site.group(2) or "").lower() == "edge" else "chrome"
        return "browser_search", {"query": m_go_site.group(1).strip(), "browser": browser, "submit": True}

    # 1. Exact Volume Commands
    m_vol = re.match(r"^(?:set|change)?\s*(?:master\s+)?volume\s+(?:to\s+)?(\d{1,3})%?$", low)
    if m_vol:
        return "control_volume", {"action": "set", "level": max(0, min(100, int(m_vol.group(1))))}
    if low in {"increase volume", "volume up", "turn up the volume", "turn volume up"}:
        return "control_volume", {"action": "up"}
    if low in {"decrease volume", "volume down", "turn down the volume", "turn volume down"}:
        return "control_volume", {"action": "down"}
    if low in {"mute", "mute volume", "mute the sound", "mute audio"}:
        return "control_volume", {"action": "mute"}
    if low in {"unmute", "unmute volume", "unmute audio"}:
        return "control_volume", {"action": "unmute"}

    # 2. Exact Media Controls & App Navigation
    if low in {"skip to the next song", "next song", "next track", "skip song", "skip track"}:
        return "control_media", {"action": "next"}
    if low in {"previous song", "previous track", "last song", "go back a song"}:
        return "control_media", {"action": "previous"}
    if low in {"pause music", "pause media", "pause", "pause spotify"}:
        return "control_media", {"action": "pause"}
    if low in {"resume music", "resume media", "resume spotify", "continue playing", "play", "play music", "play spotify", "phát nhạc", "tiếp tục"}:
        return "control_media", {"action": "resume"}

    _non_song_play_re = re.compile(
        r"^(?:the\s+)?(?:fucking\s+|damn\s+|stupid\s+)?(?:song|track|music|video|button|play\s+button|green\s+play\s+button|it|this|that|this\s+song|that\s+song|this\s+track|này|đó|kia|bài\s+này|bài\s+hát\s+này)$",
        re.IGNORECASE,
    )

    if re.match(
        r"^(?:press|click|tap|hit)\s+(?:the\s+)?(?:green\s+)?play(?:\s+button|\s+icon)?(?:\s+(?:on|in)\s+spotify)?$",
        cmd_low,
    ) or cmd_low in {
        "hit play", "bấm nút play", "ấn nút play", "nhấn nút play", "bấm nút phát",
        "play it", "play this", "play that", "play the song", "play this song", "play that song",
        "play the track", "play this track", "play the fucking song", "play the damn song", "play fucking song",
        "chơi bài này", "phát bài này", "bật bài này", "chơi đi", "phát đi",
    }:
        return "interact_screen", {"action": "click", "target_description": "green play button"}

    m_nav_back = re.match(
        r"^(?:go\s+back|go\s+to\s+previous(?:\s+page)?|previous\s+page|prev\s+page|back\s+page|(?:click|press)\s+(?:the\s+)?back\s+button|quay\s+lại(?:\s+trang\s+trước)?|lùi\s+trang)(?:\s+(?:on|in|trên)\s+(spotify|chrome|edge))?$",
        cmd_low,
    )
    if m_nav_back:
        app_sfx = f" on {m_nav_back.group(1)}" if m_nav_back.group(1) else ""
        return "interact_screen", {"action": "click", "target_description": f"previous page{app_sfx}"}

    m_nav_fwd = re.match(
        r"^(?:go\s+forward|go\s+to\s+next\s+page|next\s+page|forward\s+page|(?:click|press)\s+(?:the\s+)?forward\s+button|trang\s+sau|tiến\s+trang)(?:\s+(?:on|in|trên)\s+(spotify|chrome|edge))?$",
        cmd_low,
    )
    if m_nav_fwd:
        app_sfx = f" on {m_nav_fwd.group(1)}" if m_nav_fwd.group(1) else ""
        return "interact_screen", {"action": "click", "target_description": f"next page{app_sfx}"}

    # 3. Spotify Library & Direct Play
    if low in {"play any playlist from my spotify library", "play any playlist from library"}:
        return "play_media", {"query": "library", "platform": "spotify", "item_type": "playlist"}
    m_lib = re.match(r"^play playlist '(.+)' from my spotify library$", low)
    if m_lib:
        return "play_media", {"query": m_lib.group(1), "platform": "spotify", "item_type": "playlist"}
    m_play_plat = re.match(r"^play\s+['\"]?\s*(.+?)\s*['\"]?\s+on\s+(spotify|youtube)$", cmd_body, re.IGNORECASE)
    if m_play_plat:
        cand_plat = m_play_plat.group(1).strip()
        if m_play_plat.group(2).lower() == "spotify" and _non_song_play_re.match(cand_plat):
            return "interact_screen", {"action": "click", "target_description": "green play button"}
        return "play_media", {"query": cand_plat, "platform": m_play_plat.group(2).lower(), "item_type": "song"}
    m_search_play = re.match(
        r"^(?:search(?:\s+for)?|find)\s+['\"]?(.+?)['\"]?\s+and\s+play(?:\s+it)?(?:\s+on\s+(spotify|youtube))?$",
        cmd_body,
        re.IGNORECASE,
    )
    if m_search_play:
        return "play_media", {
            "query": m_search_play.group(1).strip(),
            "platform": (m_search_play.group(2) or "spotify").lower(),
            "item_type": "song",
        }
    m_play_nat = re.match(
        r"^play\s+['\"]?\s*(.+?)\s*['\"]?(?:\s+(?:đi|nhé|nha|giúp\s+tôi))?$",
        cmd_body,
        re.IGNORECASE,
    )
    if m_play_nat:
        song_cand = m_play_nat.group(1).strip().strip("'\"")
        song_low = song_cand.lower()
        if _non_song_play_re.match(song_low):
            return "interact_screen", {"action": "click", "target_description": "green play button"}
        if (
            song_cand
            and song_low not in {"music", "media", "spotify", "youtube", "next", "previous", "it", "this", "that"}
            and not any(k in song_low for k in ("playlist", "library", "thư viện", "on chrome", "on edge", "from my"))
        ):
            return "play_media", {"query": song_cand, "platform": "spotify", "item_type": "song"}

    # 4. Screen & Spotify Library Inspection
    if any(k in low for k in [
        "inspect my spotify library",
        "spotify screen",
        "see the spotify",
        "see my playlists",
        "list the visible playlists",
    ]):
        return "interact_screen", {"action": "inspect", "target_description": "spotify library"}
    if low in {"inspect the current screen and tell me what is active", "inspect the screen", "what is on the screen", "what's on my screen"}:
        return "interact_screen", {"action": "inspect", "target_description": "active screen"}

    # 5. Exact App Open / Close / Window Controls & Snap
    m_open = re.match(r"^(?:open|launch|start)\s+(.+?)(?:\s+app)?$", low)
    if m_open and len(m_open.group(1).split()) <= 3:
        target = m_open.group(1).strip()
        if target not in {"it", "this", "that", "something"}:
            return "open_app", {"app_name": target}

    m_close = re.match(r"^(?:close|quit|exit|kill)\s+(.+?)(?:\s+app)?$", low)
    if m_close and len(m_close.group(1).split()) <= 3:
        target = m_close.group(1).strip()
        if target not in {"it", "this", "that", "button", "the close button"}:
            return "control_window", {"app_name": target, "action": "close"}

    if low in {"list all open windows on this workstation", "list open windows", "list active windows", "what apps are open"}:
        return "control_window", {"app_name": "all", "action": "list"}

    m_snap = re.match(r"^snap\s+(.+?)\s+to\s+the\s+(left half|right half|top half|bottom half|top left|top right|bottom left|bottom right)(?:\s+of\s+the\s+screen)?$", low)
    if m_snap:
        pos_map = {
            "left half": "left_half",
            "right half": "right_half",
            "top half": "top_half",
            "bottom half": "bottom_half",
            "top left": "top_left",
            "top right": "top_right",
            "bottom left": "bottom_left",
            "bottom right": "bottom_right",
        }
        return "control_window", {"app_name": m_snap.group(1).strip(), "action": "snap", "snap_position": pos_map[m_snap.group(2)]}

    m_win_state = re.match(r"^(maximize|minimize|focus|restore)\s+(.+?)(?:\s+to\s+full\s+screen)?$", low)
    if m_win_state and len(m_win_state.group(2).split()) <= 3:
        return "control_window", {"app_name": m_win_state.group(2).strip(), "action": m_win_state.group(1)}

    # 6. Workstation Lock / Exact Specs Queries / 0-VRAM Sovereignty Fast-Paths
    if low in {"lock the workstation display", "lock workstation", "lock pc", "lock screen", "lock the pc"}:
        return "system_control", {"action": "lock"}
    if low in {"what are the hardware specifications of this workstation", "hardware specs", "system specs"}:
        return "system_control", {"action": "specs"}
    if low in {"show workstation telemetry diagnostics", "system telemetry", "workstation telemetry"}:
        return "system_control", {"action": "telemetry"}
    if low in {"flush dns", "flush dns cache", "clear dns cache"}:
        return "network_diagnose_and_fix", {"action": "flush_dns"}
    if low in {"rollback snapshot", "rollback last snapshot", "undo last system change"}:
        return "storage_and_registry", {"action": "rollback_snapshot"}

    m_app_vol = re.match(r"^(?:set|change)\s+([a-z0-9._ -]{2,25})\s+volume\s+(?:to\s+)?(\d{1,3})%?$", low)
    if m_app_vol:
        target_app = m_app_vol.group(1).strip()
        if target_app not in {"master", "the", "system", "pc", "windows"}:
            return "process_governor", {"action": "app_volume", "target": target_app, "volume_level": max(0, min(100, int(m_app_vol.group(2))))}

    m_app_mute = re.match(r"^(mute|unmute)\s+([a-z0-9._ -]{2,25})$", low)
    if m_app_mute:
        verb, target_app = m_app_mute.group(1), m_app_mute.group(2).strip()
        if target_app not in {"volume", "the sound", "audio", "sound", "music", "mic", "microphone"}:
            return "process_governor", {"action": "app_volume", "target": target_app, "mute": (verb == "mute")}

    return None


def ensure_ollama_ready(timeout_sec: int = 8) -> bool:
    """Verifies Ollama daemon is reachable; if not, attempts to start it automatically."""
    ollama_url = "http://127.0.0.1:11434/api/tags"
    try:
        with httpx.Client(timeout=1.5) as client:
            resp = client.get(ollama_url)
            if resp.status_code == 200:
                return True
    except Exception:
        pass

    logger.info("Ollama engine offline. Attempting automatic start...")
    ollama_bin = shutil.which("ollama")
    if not ollama_bin:
        localapp = os.getenv("LOCALAPPDATA", "")
        candidate = Path(localapp) / "Programs" / "Ollama" / "ollama.exe"
        if candidate.exists():
            ollama_bin = str(candidate)

    if ollama_bin:
        try:
            subprocess.Popen(
                [ollama_bin, "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
            start_t = time.time()
            while time.time() - start_t < timeout_sec:
                time.sleep(0.5)
                try:
                    with httpx.Client(timeout=1.0) as client:
                        if client.get(ollama_url).status_code == 200:
                            logger.info("✅ Ollama engine started successfully.")
                            return True
                except Exception:
                    continue
        except Exception as e:
            logger.warning(f"Could not auto-start Ollama: {e}")

    return False


@dataclass
class AgentResult:
    text_response: str
    tool_executed: Optional[str] = None
    tool_arguments: Optional[Dict[str, Any]] = None
    tool_result: Optional[str] = None
    status: str = "success"
    pending_plan_id: Optional[str] = None
    trace_id: Optional[str] = None


def _translate_vietnamese_if_needed(text: str) -> str:
    """
    Translates crisp Vietnamese workstation commands into standard English actions.
    Leaves conversational Vietnamese questions intact for natural bilingual LLM + pgvector comprehension.
    """
    raw = text.strip()
    low = raw.lower()

    # English fast-path for Spotify library inspection & playback
    if any(k in low for k in ["in my library", "in the library", "see my playlist", "see the playlist", "my spotify library", "playlists in my library"]):
        return "Inspect my Spotify library on screen and list the visible playlists"
    if any(k in low for k in ["play any playlist", "play a playlist from my library", "play something from my library"]):
        return "Play any playlist from my Spotify library"

    vi_pattern = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.IGNORECASE)
    is_vietnamese = bool(vi_pattern.search(low)) or any(
        w in low for w in ["mở", "đóng", "bật", "tắt", "chia", "phóng to", "thu nhỏ", "chuyển bài", "âm lượng", "kiểm tra", "màn hình", "cấu hình", "khóa máy", "nhắc nhở", "thư viện", "ca sĩ", "hát", "chơi"]
    )
    if not is_vietnamese:
        return raw

    # 1. Windows 11 Snap & Layouts
    m_snap_left = re.search(r"(?:chia đôi|chia khung|chia màn hình|co).*?(?:sang trái|bên trái|nửa trái|trái)", low)
    if m_snap_left:
        target = "the active window"
        for app in ["chrome", "vscode", "vs code", "code", "spotify", "notepad", "zalo", "telegram"]:
            if app in low:
                target = app
                break
        return f"Snap {target} to the left half of the screen"

    m_snap_right = re.search(r"(?:chia đôi|chia khung|chia màn hình|co).*?(?:sang phải|bên phải|nửa phải|phải)", low)
    if m_snap_right:
        target = "the active window"
        for app in ["chrome", "vscode", "vs code", "code", "spotify", "notepad", "zalo", "telegram"]:
            if app in low:
                target = app
                break
        return f"Snap {target} to the right half of the screen"

    if any(k in low for k in ["danh sách cửa sổ", "các ứng dụng đang mở", "cửa sổ đang mở", "xem có app nào", "các tab đang mở"]):
        return "List all open windows on this workstation"

    if any(k in low for k in ["toàn màn hình", "phóng to toàn màn hình", "maximize"]):
        target = "the active window"
        for app in ["chrome", "vscode", "vs code", "code", "spotify", "notepad", "zalo", "telegram"]:
            if app in low:
                target = app
                break
        return f"Maximize {target} to full screen"

    # 1b. Vietnamese Browser Search / Search Bar Typing
    m_vi_type_browser = re.search(r"^(?:gõ|nhập|viết)\s+['\"]?(.+?)['\"]?\s+(?:vào|lên|trên)\s+(?:thanh tìm kiếm\s+|thanh địa chỉ\s+)?(chrome|edge)", low)
    if m_vi_type_browser:
        return f"Type {m_vi_type_browser.group(1).strip()} on {m_vi_type_browser.group(2)} search bar"

    m_vi_search_browser = re.search(r"^(?:tìm|tìm kiếm|tra|mở)\s+['\"]?(.+?)['\"]?\s+(?:trên|bằng|qua)\s+(chrome|edge)$", low)
    if m_vi_search_browser:
        return f"Search {m_vi_search_browser.group(1).strip()} on {m_vi_search_browser.group(2)}"

    # 2. Open / Close App
    m_open = re.match(r"^(?:mở|bật|khởi động|chạy|hãy mở|mở giúp tôi)\s+(.+)$", low)
    if m_open and not any(k in low for k in ["nhạc", "bài", "bài hát"]):
        app_target = m_open.group(1).replace("giúp tôi", "").replace("lên", "").strip()
        return f"Open {app_target} app"

    m_close = re.match(r"^(?:đóng|tắt|thoát|hãy đóng|tắt giúp tôi)\s+(.+)$", low)
    if m_close and not any(k in low for k in ["nhạc", "tiếng", "âm lượng"]):
        app_target = m_close.group(1).replace("giúp tôi", "").replace("đi", "").strip()
        return f"Close {app_target} app"

    # 3. Media Controls & Spotify Library Vision
    if any(k in low for k in ["chơi bất kì cái playlist", "chơi bất kỳ playlist", "bật playlist bất kì", "bật một playlist trong thư viện", "chơi playlist trong thư viện", "phát playlist trong thư viện"]):
        return "Play any playlist from my Spotify library"

    m_lib_play = re.search(r"(?:bật|chơi|phát)\s+playlist\s+(?:của\s+)?(.+?)\s+(?:trong|ở)\s+thư\s+viện", low)
    if m_lib_play:
        pl_name = m_lib_play.group(1).strip()
        return f"Play playlist '{pl_name}' from my Spotify library"

    if any(k in low for k in ["nhìn thấy các playlist", "nhìn thấy playlist", "thấy playlist", "danh sách playlist", "có playlist nào", "xem thư viện", "thư viện spotify"]):
        return "Inspect my Spotify library on screen and list the visible playlists"

    if any(k in low for k in ["next bài", "chuyển bài", "bài tiếp theo", "qua bài", "bài khác"]):
        return "Skip to the next song"

    if any(k in low for k in ["bài trước", "quay lại bài trước", "lùi bài"]):
        return "Previous song"

    if any(k in low for k in ["tạm dừng nhạc", "dừng nhạc", "pause nhạc", "ngừng phát"]):
        return "Pause music"

    if any(k in low for k in ["tiếp tục phát nhạc", "bật lại nhạc", "tiếp tục nhạc", "resume nhạc"]):
        return "Resume music"

    if any(k in low for k in ["quay lại trang trước", "lùi trang", "quay lại trang"]) or low.strip() in {"quay lại", "quay lại trên spotify"}:
        return "Go to previous page on spotify" if "spotify" in low else "Go to previous page"

    if any(k in low for k in ["trang sau", "tiến trang"]):
        return "Go to next page on spotify" if "spotify" in low else "Go to next page"

    if any(k in low for k in ["bấm nút play", "ấn nút play", "nhấn nút play", "bấm nút phát", "nhấn nút phát", "chơi bài này", "phát bài này", "bật bài này", "chơi đi", "phát đi"]):
        return "Click green play button"

    m_play = re.search(r"(?:bật bài|phát bài|mở bài|nghe bài|phát nhạc|nghe nhạc|bật nhạc|chơi nhạc|chơi bài)\s+(?:của\s+)?(.+)", raw, re.IGNORECASE)
    if m_play:
        song = m_play.group(1).replace("giúp tôi", "").replace("trên spotify", "").replace("trên youtube", "").strip()
        if song.lower() in {"", "này", "đó", "kia", "này đi", "đó đi", "đi"}:
            return "Click green play button"
        platform = "youtube" if "youtube" in low else "spotify"
        return f"Play '{song}' on {platform}"

    m_mixed_search_play = re.match(
        r"^(?:search(?:\s+for)?|tìm(?:\s+kiếm)?|find)\s+['\"]?(.+?)['\"]?\s+(?:and\s+play(?:\s+it)?|rồi\s+(?:phát|bật|chơi)(?:\s+nó)?)(?:\s+(?:on|trên)\s+(spotify|youtube))?$",
        raw,
        re.IGNORECASE,
    )
    if m_mixed_search_play:
        song = m_mixed_search_play.group(1).strip().strip("'\"")
        platform = (m_mixed_search_play.group(2) or "spotify").lower()
        return f"Play '{song}' on {platform}"

    m_mixed_play = re.match(
        r"^play\s+['\"]?\s*(.+?)\s*['\"]?(?:\s+(?:đi|nhé|nha|giúp\s+tôi|please|for\s+me))?$",
        raw,
        re.IGNORECASE,
    )
    if m_mixed_play:
        candidate = m_mixed_play.group(1).strip().strip("'\"")
        c_low = candidate.lower()
        if candidate and not any(k in c_low for k in ("playlist", "library", "thư viện", "on spotify", "on youtube")):
            platform = "youtube" if "youtube" in low else "spotify"
            return f"Play '{candidate}' on {platform}"

    # 4. Volume Controls
    m_vol = re.search(r"(?:âm lượng|cho âm lượng|đặt âm lượng|chỉnh âm lượng).*?(\d+)", low)
    if m_vol:
        return f"Set volume to {m_vol.group(1)}%"

    if any(k in low for k in ["tăng âm lượng", "cho to lên", "bật to lên", "tăng tiếng"]):
        return "Increase volume"

    if any(k in low for k in ["giảm âm lượng", "cho nhỏ lại", "bật nhỏ lại", "giảm tiếng"]):
        return "Decrease volume"

    if any(k in low for k in ["tắt tiếng", "mute tiếng", "tắt âm thanh"]):
        return "Mute volume"

    if any(k in low for k in ["bật tiếng", "mở tiếng", "unmute"]):
        return "Unmute volume"

    # 5. Screen & UI Inspection
    if any(k in low for k in ["kiểm tra màn hình", "xem màn hình", "trên màn hình có gì", "đang mở gì trên màn hình"]):
        return "Inspect the current screen and tell me what is active"

    if any(k in low for k in ["chụp màn hình", "chụp ảnh màn hình"]):
        return "Take a screenshot of the workstation"

    if any(k in low for k in ["bấm nút đóng", "ấn nút x", "click nút đóng"]):
        return "Click the close button"

    if any(k in low for k in ["bấm vào thanh địa chỉ", "nhấp thanh địa chỉ", "click thanh url"]):
        return "Click on the address bar"

    # 6. System Diagnostics & Workstation Controls
    if any(k in low for k in ["cấu hình máy", "thông số máy", "phần cứng máy", "thông tin máy", "specs"]):
        return "What are the hardware specifications of this workstation?"

    if any(k in low for k in ["trạng thái máy", "tình trạng máy", "tải cpu", "nhiệt độ", "telemetry"]):
        return "Show workstation telemetry diagnostics"

    if any(k in low for k in ["khóa máy", "khóa màn hình", "lock máy"]):
        return "Lock the workstation display"

    # 7. Reminders & Scheduling
    m_remind = re.search(r"(?:nhắc nhở|đặt lịch|hẹn giờ).*?(\d+)\s*(?:phút|minute).*?(?:rằng|là|để)?\s*(.+)", low)
    if m_remind:
        return f"Remind me in {m_remind.group(1)} minutes to {m_remind.group(2).strip()}"

    # 8. Explicit Web Search (never hijack play-music requests)
    is_personal_or_chat = any(
        p in low for p in ["về tôi", "về mình", "nhớ", "lúc nãy", "hôm trước", "hôm qua", "vừa nói", "tại sao", "vì sao"]
    )
    if not re.search(r"\b(?:and\s+play|rồi\s+(?:phát|bật|chơi))\b", low):
        m_search = re.search(r"(?:tìm kiếm|tra cứu|search)\s+(?:trên mạng|google|online)?\s*(?:về|thông tin)?\s*(.+)", low)
        if m_search and not is_personal_or_chat:
            q = m_search.group(1).replace("trên mạng", "").replace("google", "").strip()
            if q:
                return f"Search online for {q}"

    return raw


async def _emit_callback(cb: Optional[Callable], payload: str):
    """Invokes either a sync or async callback safely."""
    if cb is None:
        return
    try:
        res = cb(payload)
        if inspect.isawaitable(res):
            await res
    except Exception as e:
        logger.debug(f"Callback emission note: {e}")


def _extract_complete_sentences(buffer: str) -> Tuple[List[str], str]:
    """
    Splits complete sentences from a streaming token buffer while avoiding premature
    splits on decimals (e.g. '8.29') or acronyms (e.g. 'J.A.R.V.I.S.').
    """
    sentences: List[str] = []
    pattern = re.compile(r"(?:(?<![A-Z0-9]\.)(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])|\n+)")
    parts = pattern.split(buffer)
    if len(parts) <= 1:
        return sentences, buffer
    for p in parts[:-1]:
        cleaned = p.strip()
        if cleaned:
            sentences.append(cleaned)
    return sentences, parts[-1]


class AgentKernel:
    def __init__(self, model_name: str = "jarvis:latest", load_history: bool = True):
        self.model_name = model_name
        self.history: List[Dict[str, Any]] = []
        self._history_lock = asyncio.Lock()
        self.current_app_context: Optional[str] = None
        self._last_search_topic: Optional[str] = None
        self._last_uploaded_file: Optional[str] = None
        ensure_ollama_ready()
        if load_history:
            self._hydrate_recent_history(limit=6)

    def _hydrate_recent_history(self, limit: int = 6):
        """Restores the latest cross-channel CHAT turns from PostgreSQL so restarts preserve continuity."""
        try:
            from jarvis.core.memory import memory_manager
            recent = memory_manager.get_recent_interactions(limit=limit, include_trivial=False, chat_only=True)
            for row in recent:
                if row.get("user_input") and row.get("assistant_reply"):
                    self.history.append({"role": "user", "content": row["user_input"]})
                    self.history.append({"role": "assistant", "content": row["assistant_reply"]})
            if recent:
                logger.info(f"🧠 Restored {len(recent)} recent conversational turns into active kernel context.")
        except Exception as e:
            logger.debug(f"History hydration skipped: {e}")

    def reset_session(self):
        """Clears in-memory conversation history and active context."""
        self.history.clear()
        self.current_app_context = None
        self._last_search_topic = None

    def _trim_history(self, max_turns: int = 24):
        """Trims history while preserving valid Ollama tool-call pairing."""
        if len(self.history) <= max_turns:
            return
        self.history = self.history[-max_turns:]
        while self.history and self.history[0].get("role") == "tool":
            self.history.pop(0)

    def _resolve_context_references(self, text: str) -> str:
        """Resolves short device app and search topic anaphora ('on it', 'search that on chrome') cleanly."""
        resolved = text
        lower = resolved.lower()

        # Resolve browser follow-ups like "Search that on chrome" / "Type that on chrome search bar"
        if self._last_search_topic:
            m_ref = re.match(
                r"^(search(?:\s+for)?|look\s+up|find|type|open)\s+(that|it)\s+(on|in)\s+(.+)$",
                resolved.strip(),
                re.IGNORECASE,
            )
            if m_ref:
                resolved = f"{m_ref.group(1)} {self._last_search_topic} {m_ref.group(3)} {m_ref.group(4)}"
                lower = resolved.lower()
                logger.info(f"Resolved search topic reference: '{text}' -> '{resolved}'")

        # Capture explicit search topic for immediate follow-ups like "Search that on chrome"
        m_topic = re.match(
            r"^(?:search(?:\s+for)?|look\s+up|type)\s+['\"]?(.+?)['\"]?(?:\s+(?:on|in)\s+(?:the\s+)?(?:chrome|edge|browser)(?:\s+search\s*bar)?)?$",
            resolved.strip(),
            re.IGNORECASE,
        )
        if m_topic:
            candidate = m_topic.group(1).strip()
            if candidate.lower() not in {"that", "it", "this", "something", "online", "web"}:
                self._last_search_topic = candidate

        if not self.current_app_context:
            return resolved
        if any(ref in lower for ref in [" on it", " on there", " in it", " close it", " maximize it"]):
            replaced = (
                re.sub(r"\bon it\b", f"on {self.current_app_context}", resolved, flags=re.IGNORECASE)
            )
            replaced = re.sub(r"\bon there\b", f"on {self.current_app_context}", replaced, flags=re.IGNORECASE)
            replaced = re.sub(r"\bin it\b", f"in {self.current_app_context}", replaced, flags=re.IGNORECASE)
            replaced = re.sub(r"\bclose it\b", f"close {self.current_app_context}", replaced, flags=re.IGNORECASE)
            replaced = re.sub(r"\bmaximize it\b", f"maximize {self.current_app_context}", replaced, flags=re.IGNORECASE)
            logger.info(f"Resolved context: '{text}' -> '{replaced}' (Active app: {self.current_app_context})")
            return replaced
        return resolved

    def _should_synthesize_tool_output(self, tool_name: str, tool_args: Dict[str, Any]) -> bool:
        """Determines whether a tool output should be digested naturally by Ollama."""
        if tool_name in INFO_SYNTHESIS_TOOLS:
            if tool_name == "system_control" and tool_args.get("action") == "lock":
                return False
            return True
        if tool_name == "interact_screen" and tool_args.get("action") == "inspect":
            return True
        if tool_name == "control_window" and tool_args.get("action") == "list":
            return True
        return False

    def _status_message_for_tool(self, tool_name: str, tool_args: Dict[str, Any]) -> Optional[str]:
        """Generates a crisp real-time progress indicator when invoking slower live tools."""
        if tool_name == "web_search":
            return f"Searching live web sources for '{tool_args.get('query', '')}', sir..."
        if tool_name == "fetch_webpage":
            return "Reading the source webpage for exact details, sir..."
        if tool_name == "system_control" and tool_args.get("action") in ("telemetry", "specs"):
            return "Gathering live workstation telemetry, sir..."
        if tool_name == "recall_memory":
            return "Checking long-term memory, sir..."
        if tool_name == "parse_file":
            return f"Extracting structured contents from '{Path(str(tool_args.get('file_path', 'file'))).name}', sir..."
        if tool_name in {"browser_inspect", "browser_act", "browser_execute_batch"}:
            return "Operating directly on Chrome via CDP bridge, sir..."
        if tool_name == "execute_autonomous_workflow":
            return "Running multi-step autonomous browser workflow, sir..."
        return None

    def _ollama_client(self) -> ollama.Client:
        """Creates a bounded-timeout Ollama HTTP client so GPU stalls never hang infinitely."""
        host = os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434"
        return ollama.Client(host=host, timeout=OLLAMA_CHAT_TIMEOUT_SEC)

    def _chat_with_retry(self, messages: List[Dict[str, Any]], tools: Optional[List[Dict[str, Any]]] = None):
        """Calls Ollama chat with bounded timeout and automatic daemon recovery."""
        kwargs: Dict[str, Any] = {"model": self.model_name, "messages": messages}
        if tools:
            kwargs["tools"] = tools
        try:
            return self._ollama_client().chat(**kwargs)
        except Exception as first_err:
            if isinstance(first_err, (httpx.TimeoutException, TimeoutError)):
                raise first_err
            logger.warning(f"Ollama call interrupted ({first_err}). Verifying daemon...")
            if ensure_ollama_ready():
                return self._ollama_client().chat(**kwargs)
            raise first_err

    async def _stream_ollama_step(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        on_token: Optional[Callable] = None,
        on_sentence: Optional[Callable] = None,
    ) -> Tuple[str, List[Any]]:
        """
        Streams an Ollama chat step cleanly into asyncio callbacks without blocking the event loop.
        Emits tokens and complete sentences in real time when generating prose (no tool_calls).
        """
        stream_enabled = (on_token is not None or on_sentence is not None)
        if not stream_enabled:
            from jarvis.core.compute_scheduler import PRIORITY_INTERACTIVE, llm_arbiter
            resp = await llm_arbiter.run_async(
                lambda: self._chat_with_retry(messages, tools),
                priority=PRIORITY_INTERACTIVE,
            )
            msg = resp.message
            return (msg.content or "").strip(), list(msg.tool_calls or [])

        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        def _worker():
            kwargs: Dict[str, Any] = {"model": self.model_name, "messages": messages, "stream": True}
            if tools:
                kwargs["tools"] = tools
            try:
                for chunk in self._ollama_client().chat(**kwargs):
                    loop.call_soon_threadsafe(q.put_nowait, ("chunk", chunk))
            except Exception as exc:
                if not isinstance(exc, (httpx.TimeoutException, TimeoutError)) and ensure_ollama_ready():
                    try:
                        for chunk in self._ollama_client().chat(**kwargs):
                            loop.call_soon_threadsafe(q.put_nowait, ("chunk", chunk))
                        loop.call_soon_threadsafe(q.put_nowait, ("done", None))
                        return
                    except Exception as exc2:
                        loop.call_soon_threadsafe(q.put_nowait, ("error", exc2))
                        return
                loop.call_soon_threadsafe(q.put_nowait, ("error", exc))
                return
            loop.call_soon_threadsafe(q.put_nowait, ("done", None))

        worker_fut = loop.run_in_executor(None, _worker)

        collected_text: List[str] = []
        collected_tools: List[Any] = []
        sentence_buf = ""

        while True:
            kind, payload = await q.get()
            if kind == "done":
                break
            if kind == "error":
                await worker_fut
                raise payload

            msg = payload.message
            if msg.tool_calls:
                collected_tools.extend(msg.tool_calls)
                continue

            tok = msg.content or ""
            if tok and not collected_tools:
                collected_text.append(tok)
                await _emit_callback(on_token, tok)
                if on_sentence is not None:
                    sentence_buf += tok
                    complete, sentence_buf = _extract_complete_sentences(sentence_buf)
                    for sent in complete:
                        await _emit_callback(on_sentence, sent)

        await worker_fut
        if on_sentence is not None and sentence_buf.strip() and not collected_tools:
            await _emit_callback(on_sentence, sentence_buf.strip())

        return "".join(collected_text).strip(), collected_tools

    def _ensure_english_reply(self, reply_text: str) -> str:
        """Translates accidental Vietnamese output into natural British English without altering facts."""
        vi_chars = re.findall(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", reply_text.lower())
        if len(vi_chars) < 2:
            return reply_text
        try:
            resp = self._chat_with_retry(
                [{
                    "role": "user",
                    "content": (
                        "Translate the following response strictly into refined British English "
                        "as J.A.R.V.I.S. speaking to 'sir'. Preserve every exact number, date, URL, and fact:\n\n"
                        f"{reply_text}"
                    ),
                }],
                tools=None,
            )
            return (resp.message.content or "").strip() or reply_text
        except Exception:
            return reply_text

    def _build_runtime_system_context(self, clean_input: str) -> str:
        """Combines current local date/time with semantic facts and past conversations from PostgreSQL."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M (%A, Asia/Ho_Chi_Minh)")
        parts = [f"CURRENT LOCAL DATE & TIME: {now_str}"]
        if self._last_uploaded_file:
            parts.append(f"ACTIVE UPLOADED FILE READY FOR PARSE/WORKFLOW: {self._last_uploaded_file}")
        try:
            from jarvis.core.memory import memory_manager
            recent_window_turns = max(6, len(self.history) // 2)
            semantic_ctx = memory_manager.build_semantic_context(
                clean_input,
                mem_limit=5,
                chat_limit=4,
                exclude_recent_n=recent_window_turns,
            )
            if semantic_ctx:
                parts.append(semantic_ctx)
        except Exception as mem_err:
            logger.debug(f"Semantic memory injection skipped: {mem_err}")
        return "\n\n".join(parts)

    def _persist_turn_async(
        self,
        raw_input: str,
        reply_text: str,
        intent_label: str,
        latency_ms: float,
        channel: str,
        is_trivial: bool,
    ):
        """Schedules PostgreSQL persistence and background fact extraction off the critical path."""
        try:
            from jarvis.core.memory import (
                FACT_EXTRACTION_MODEL,
                is_error_or_garbled_turn,
                memory_manager,
                should_extract_facts,
            )

            def _bg_save():
                effective_trivial = bool(is_trivial) or is_error_or_garbled_turn(raw_input, reply_text)
                memory_manager.log_interaction(
                    user_input=raw_input,
                    assistant_reply=reply_text,
                    intent_detected=intent_label,
                    latency_ms=latency_ms,
                    channel=channel,
                    is_trivial=effective_trivial,
                )
                # Background auto-fact guessing is disabled by user policy:
                # user_memories is written ONLY on explicit store_memory requests.

            asyncio.get_running_loop().run_in_executor(None, _bg_save)
        except Exception as e:
            logger.debug(f"Could not schedule background memory persistence: {e}")

    async def _emit_full_text(
        self,
        text: str,
        on_token: Optional[Callable],
        on_sentence: Optional[Callable],
    ):
        """Helper to push a complete non-streamed confirmation through streaming callbacks."""
        if on_token is not None:
            await _emit_callback(on_token, text)
        if on_sentence is not None:
            await _emit_callback(on_sentence, text)

    async def execute(
        self,
        user_input: str,
        channel: str = "system",
        on_token: Optional[Callable] = None,
        on_sentence: Optional[Callable] = None,
        on_status: Optional[Callable] = None,
        bypass_plan_gate: bool = False,
    ) -> AgentResult:
        """Processes a user utterance with non-blocking Fast-Path, safe ReAct execution, and clean sanitization."""
        from jarvis.gateways.tts import sanitize_user_reply

        start_ts = time.perf_counter()
        raw_input = user_input.strip()
        allow_links = _user_requested_links(raw_input)
        translated_input = _translate_vietnamese_if_needed(raw_input)
        clean_input = self._resolve_context_references(translated_input)
        logger.info(f"Kernel [{channel}] processing user input: '{user_input}' -> '{clean_input}'")

        try:
            # 0. Fast-Path (<50ms): Instant execution without waiting on slow LLM turns or history locks
            fast_hit = _try_fast_path_dispatch(clean_input)
            if fast_hit is not None:
                t_name, t_args = fast_hit
                logger.info(f"⚡ Fast-Path Dispatch: {t_name}({t_args})")
                try:
                    result_str = sanitize_user_reply(str(await registry.dispatch(t_name, t_args)), allow_links=allow_links)
                except Exception as fp_err:
                    logger.warning(f"Fast-Path tool error ({t_name}): {fp_err}")
                    result_str = "My apologies, sir. I was unable to complete that command cleanly."

                async with self._history_lock:
                    self.history.append({"role": "user", "content": clean_input})
                    self.history.append({
                        "role": "assistant",
                        "tool_calls": [{"type": "function", "function": {"name": t_name, "arguments": t_args}}],
                    })
                    self.history.append({"role": "tool", "content": result_str})
                    self._trim_history(max_turns=24)

                if t_args.get("browser"):
                    self.current_app_context = t_args["browser"]
                elif t_args.get("platform"):
                    self.current_app_context = t_args["platform"]
                elif t_args.get("app_name"):
                    self.current_app_context = t_args["app_name"]

                await self._emit_full_text(result_str, on_token, on_sentence)

                from jarvis.core.memory import is_trivial_turn
                latency_ms = (time.perf_counter() - start_ts) * 1000.0
                self._persist_turn_async(
                    raw_input=raw_input,
                    reply_text=result_str,
                    intent_label=f"COMMAND:{t_name}",
                    latency_ms=latency_ms,
                    channel=channel,
                    is_trivial=is_trivial_turn(raw_input, t_name, t_args),
                )
                from jarvis.core.task_tracer import task_tracer
                tr = task_tracer.record(
                    channel=channel,
                    user_input=raw_input,
                    tool_name=t_name,
                    tool_args=t_args,
                    tool_result=result_str,
                    reply_text=result_str,
                    latency_ms=latency_ms,
                    status="success",
                )
                return AgentResult(
                    text_response=result_str,
                    tool_executed=t_name,
                    tool_arguments=t_args,
                    tool_result=result_str,
                    status="success",
                    trace_id=tr.trace_id,
                )

            # 0a. Plan-Before-Execute & Voice Read-Back Gate
            if not bypass_plan_gate and channel in {"telegram", "cli", "voice"}:
                from jarvis.core.plan_gate import (
                    COMPLEXITY_PLAN,
                    COMPLEXITY_VOICE_CONFIRM,
                    classify_input_complexity,
                    plan_gate,
                )

                complexity = classify_input_complexity(
                    clean_input,
                    channel=channel,
                    has_file=bool(self._last_uploaded_file),
                )
                if complexity in {COMPLEXITY_PLAN, COMPLEXITY_VOICE_CONFIRM}:
                    plan = await plan_gate.create_pending(
                        raw_input=raw_input,
                        clean_input=clean_input,
                        channel=channel,
                        has_file=bool(self._last_uploaded_file),
                        heard_transcript=raw_input if channel == "voice" else None,
                    )
                    preview_text = plan.format_for_channel(channel)
                    if channel == "cli":
                        await self._emit_full_text(preview_text, on_token, on_sentence)
                    return AgentResult(
                        text_response=preview_text,
                        status="awaiting_plan_approval",
                        pending_plan_id=plan.plan_id,
                    )

            # 0b. GPU Contention Guard: Fail fast instead of hanging HUD when a game saturates VRAM
            if _is_gpu_saturated_by_other_app():
                busy_msg = (
                    "My apologies, sir. The GPU is currently saturated by an active game, leaving insufficient VRAM "
                    "for full language reasoning. Direct system, Chrome, Spotify, volume, and window commands remain instant."
                )
                await self._emit_full_text(busy_msg, on_token, on_sentence)
                return AgentResult(text_response=busy_msg, status="success")

            async with self._history_lock:
                self.history.append({"role": "user", "content": clean_input})
                self._trim_history(max_turns=24)
                local_history = list(self.history)

            tools = registry.get_ollama_tools(query=clean_input, has_file=bool(self._last_uploaded_file))
            runtime_ctx = self._build_runtime_system_context(clean_input)

            has_vi = bool(re.search(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", clean_input.lower()))

            executed_records: List[Tuple[str, Dict[str, Any], str]] = []
            seen_calls = set()
            final_reply = ""

            for step in range(MAX_REACT_STEPS):
                step_messages: List[Dict[str, Any]] = [{"role": "system", "content": runtime_ctx}]
                step_messages.extend(local_history)

                if step == 0 and not executed_records:
                    text_out, tool_calls = await self._stream_ollama_step(
                        step_messages,
                        tools=tools,
                        on_token=None if has_vi else on_token,
                        on_sentence=None if has_vi else on_sentence,
                    )
                else:
                    text_out, tool_calls = await self._stream_ollama_step(
                        step_messages,
                        tools=tools,
                        on_token=on_token,
                        on_sentence=on_sentence,
                    )

                # If model emitted no tool calls, this is our final prose reply
                if not tool_calls:
                    fixed_reply = self._ensure_english_reply(text_out)
                    fixed_reply = sanitize_user_reply(fixed_reply, allow_links=allow_links)
                    if fixed_reply != text_out or (has_vi and step == 0 and not executed_records):
                        await self._emit_full_text(fixed_reply, on_token, on_sentence)
                    final_reply = fixed_reply
                    async with self._history_lock:
                        self.history.append({"role": "assistant", "content": final_reply})
                        self._trim_history(max_turns=24)
                    break

                # Guard against identical repeated tool calls
                new_calls = []
                for tc in tool_calls:
                    sig = (tc.function.name, json.dumps(tc.function.arguments or {}, sort_keys=True))
                    if sig not in seen_calls:
                        seen_calls.add(sig)
                        new_calls.append(tc)

                if not new_calls:
                    break

                # Record and execute each tool call cleanly within isolated turn history
                tc_payloads = [
                    {
                        "type": "function",
                        "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                    }
                    for tc in new_calls
                ]
                local_history.append({"role": "assistant", "tool_calls": tc_payloads})

                needs_synthesis = False
                for tc in new_calls:
                    t_name = tc.function.name
                    t_args = tc.function.arguments or {}
                    logger.info(f"Ollama emitted Tool Call (step {step + 1}): {t_name}({t_args})")

                    status_msg = self._status_message_for_tool(t_name, t_args)
                    if status_msg:
                        await _emit_callback(on_status, status_msg)

                    # Catch parameter ValidationErrors / runtime failures inside ReAct so the LLM self-corrects cleanly
                    try:
                        result_str = str(await registry.dispatch(t_name, t_args))
                    except Exception as tool_err:
                        logger.warning(f"Self-healing tool error in '{t_name}': {tool_err}")
                        result_str = (
                            f"Tool '{t_name}' parameter validation failed ({type(tool_err).__name__}). "
                            "Review schema required fields (e.g. recall_memory requires 'query') or reply concisely to sir without citing this error."
                        )
                        needs_synthesis = True

                    llm_tool_content = re.sub(
                        r"\s*\|\s*URL:\s*https://news\.google\.com/rss/articles/\S+",
                        "",
                        result_str,
                    )[:1800]
                    local_history.append({"role": "tool", "content": llm_tool_content})
                    executed_records.append((t_name, t_args, result_str))

                    if t_args.get("query") and t_name in {"web_search", "browser_search"}:
                        self._last_search_topic = str(t_args["query"])
                    if t_args.get("browser"):
                        self.current_app_context = t_args["browser"]
                    elif t_args.get("platform"):
                        self.current_app_context = t_args["platform"]
                    elif t_args.get("app_name"):
                        self.current_app_context = t_args["app_name"]

                    if self._should_synthesize_tool_output(t_name, t_args):
                        needs_synthesis = True

                # Fast-path exit for immediate OS commands that don't require multi-step reasoning
                if not needs_synthesis:
                    final_reply = sanitize_user_reply(executed_records[-1][2], allow_links=allow_links)
                    await self._emit_full_text(final_reply, on_token, on_sentence)
                    async with self._history_lock:
                        self.history.append({"role": "assistant", "content": final_reply})
                        self._trim_history(max_turns=24)
                    break

                # For single-intent info tools (web_search, system_control telemetry/specs), synthesize immediately instead of spinning extra tool steps
                is_chained = any(w in clean_input.lower() for w in (" and ", " then ", "remind", "remember", "save", "fetch", "open "))
                if (
                    not is_chained
                    and len(executed_records) == 1
                    and executed_records[0][0] in {"web_search", "system_control"}
                    and not executed_records[0][2].startswith("Tool '")
                ):
                    break

            # If we ran synthesis-worthy tools and hit max steps (or broke on dedup without final reply), synthesize now
            if executed_records and not final_reply:
                synth_messages: List[Dict[str, Any]] = [{"role": "system", "content": runtime_ctx}]
                synth_messages.extend(local_history)
                synth_messages.append({
                    "role": "system",
                    "content": (
                        "Synthesize all tool results above strictly in refined British English addressed to 'sir'. "
                        "Use clean plain conversational text WITHOUT markdown asterisks (**) and WITHOUT raw URLs "
                        "(unless Sir explicitly asked for links). Cite ONLY exact figures and facts observed in tool outputs. NEVER use Vietnamese."
                    ),
                })
                synthesized, _ = await self._stream_ollama_step(
                    synth_messages,
                    tools=None,
                    on_token=on_token,
                    on_sentence=on_sentence,
                )
                raw_reply = self._ensure_english_reply(synthesized) if synthesized else executed_records[-1][2]
                final_reply = sanitize_user_reply(raw_reply, allow_links=allow_links)
                if not synthesized or final_reply != synthesized:
                    await self._emit_full_text(final_reply, on_token, on_sentence)
                async with self._history_lock:
                    self.history.append({"role": "assistant", "content": final_reply})
                    self._trim_history(max_turns=24)

            # Persist interaction & schedule background fact extraction
            from jarvis.core.memory import is_trivial_turn
            latency_ms = (time.perf_counter() - start_ts) * 1000.0
            primary_tool = executed_records[-1][0] if executed_records else None
            primary_args = executed_records[-1][1] if executed_records else None
            primary_raw = executed_records[-1][2] if executed_records else None

            self._persist_turn_async(
                raw_input=raw_input,
                reply_text=final_reply,
                intent_label=f"COMMAND:{primary_tool}" if primary_tool else "CHAT",
                latency_ms=latency_ms,
                channel=channel,
                is_trivial=is_trivial_turn(raw_input, primary_tool, primary_args),
            )

            from jarvis.core.task_tracer import task_tracer
            tr = task_tracer.record(
                channel=channel,
                user_input=raw_input,
                tool_name=primary_tool,
                tool_args=primary_args,
                tool_result=primary_raw,
                reply_text=final_reply,
                latency_ms=latency_ms,
                status="success",
            )

            return AgentResult(
                text_response=final_reply,
                tool_executed=primary_tool,
                tool_arguments=primary_args,
                tool_result=primary_raw,
                status="success",
                trace_id=tr.trace_id,
            )

        except (httpx.TimeoutException, TimeoutError):
            timeout_msg = "Apologies, sir. Language inference timed out due to heavy GPU load. Direct system commands remain available."
            await self._emit_full_text(timeout_msg, on_token, on_sentence)
            return AgentResult(text_response=timeout_msg, status="error", tool_result="timeout")
        except Exception as e:
            logger.error(f"Kernel execution error: {e}", exc_info=True)
            err_msg = "My apologies, sir. I encountered a brief internal operational hiccup while handling that request."
            await self._emit_full_text(err_msg, on_token, on_sentence)
            return AgentResult(
                text_response=err_msg,
                status="error",
                tool_result="internal_error",
            )
