"""
J.A.R.V.I.S. 3.0 Governed OS Filesystem & Safe Shell Tools
Provides API-tier file search, grep, undoable folder organization, Recycle Bin safe deletion,
and allowlist-governed dev/system CLI diagnostics with strict boundary enforcement.
"""
from __future__ import annotations

import ctypes
import json
import logging
import re
import shutil
import subprocess
import uuid
import zipfile
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, List, Optional

from jarvis.core.authority_policy import authority_policy, snapshot_manager
from jarvis.core.tool_registry import registry
from jarvis.schemas.os_ops import FsManageSchema, ShellExecuteSchema

logger = logging.getLogger("jarvis.tools.os_ops")

UNDO_DIR = Path("data/undo")
UNDO_DIR.mkdir(parents=True, exist_ok=True)

_SAFE_ROOTS = (
    Path.cwd().resolve(),
    (Path.cwd() / "data").resolve(),
    (Path.cwd() / "temp").resolve(),
    (Path.home() / "Downloads").resolve(),
    (Path.home() / "Desktop").resolve(),
    (Path.home() / "Documents").resolve(),
)

_TYPE_BUCKETS = {
    "Documents": {".pdf", ".docx", ".doc", ".txt", ".md", ".pptx", ".xlsx", ".csv", ".xmind"},
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"},
    "Code": {".py", ".cs", ".js", ".ts", ".json", ".yaml", ".yml", ".html", ".css", ".sql"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Media": {".mp3", ".wav", ".mp4", ".mkv", ".mov"},
}

# Catastrophic OS destruction patterns that remain unconditionally blocked
_CATASTROPHIC_SHELL_PATTERNS = (
    r"\brm\s+-rf\s+/(?:\s|$|\*)",
    r"\bremove-item\b.*-recurse\b.*(?:c:\\windows|c:\\system32|c:\\program files|c:\\users|c:\\\"?$|c:\\\s)",
    r"\bdel\s+/[fsq].*(?:c:\\windows|c:\\system32)",
    r"\brd\s+/s.*(?:c:\\windows|c:\\system32)",
    r"\bformat\s+[a-z]:",
)

_ALLOWED_SHELL_PREFIXES = (
    "git status",
    "git diff",
    "git log",
    "git branch",
    "python ",
    "pytest",
    "dotnet build",
    "dotnet test",
    "nvidia-smi",
    "netstat",
    "ipconfig",
    "tasklist",
    "powershell",
    "dir",
    "get-childitem",
    "get-process",
    "get-service",
    "powercfg",
    "reg query",
)


def _resolve_path(raw_path: str) -> tuple[Path, bool]:
    """Resolves a filesystem path and reports whether it sits inside standard Level-1 user zones."""
    p = Path(raw_path.strip().strip("\"'") or ".")
    if not p.is_absolute():
        p = (Path.cwd() / p).resolve()
    else:
        p = p.resolve()
    in_safe = any(p == root or root in p.parents for root in _SAFE_ROOTS)
    return p, in_safe


def _send_to_recycle_bin(target: Path) -> bool:
    """Moves file/directory to Windows Recycle Bin using Shell API (never hard-deletes)."""
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_SILENT = 0x0004
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = str(target) + "\0\0"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return res == 0 and not op.fAnyOperationsAborted


def _bucket_for_ext(ext: str) -> str:
    low = ext.lower()
    for bucket, exts in _TYPE_BUCKETS.items():
        if low in exts:
            return bucket
    return "Other"


def _save_undo_manifest(moves: List[Dict[str, str]]) -> Path:
    manifest_path = UNDO_DIR / f"undo_{uuid.uuid4().hex[:8]}.json"
    manifest_path.write_text(json.dumps({"moves": moves}, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest_path


@registry.register(name="fs_manage", schema_cls=FsManageSchema)
async def handle_fs_manage(params: FsManageSchema) -> str:
    """Safely inspects, searches, organizes, archives, recycles, or undoes file operations."""
    act = params.action
    if act == "undo_last":
        manifests = sorted(UNDO_DIR.glob("undo_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not manifests:
            return "No recent filesystem move manifest is available to undo, sir."
        latest = manifests[0]
        data = json.loads(latest.read_text(encoding="utf-8"))
        restored = 0
        for mv in reversed(data.get("moves", [])):
            src = Path(mv["dst"])
            dst = Path(mv["src"])
            if src.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                restored += 1
        latest.unlink(missing_ok=True)
        return f"Undid last batch operation and restored {restored} file(s), sir."

    p, in_safe = _resolve_path(params.path)

    if not p.exists():
        return f"Path does not exist: '{p}', sir."

    if act == "list_dir":
        if not p.is_dir():
            return f"'{p}' is a file ({p.stat().st_size} bytes), not a directory."
        entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:60]
        snapshot_manager.log_audit(1, "fs_list_dir", str(p), "ok")
        lines = [f"Contents of {p}:"]
        for e in entries:
            tag = "[DIR]" if e.is_dir() else f"{e.stat().st_size} B"
            lines.append(f"• {e.name} ({tag})")
        return "\n".join(lines)

    if act == "search_glob":
        pat = params.pattern or "*"
        hits = [str(x) for x in p.rglob(pat) if ".git" not in x.parts and "venv" not in x.parts][:40]
        snapshot_manager.log_audit(1, "fs_search_glob", str(p), "ok", f"pattern={pat}")
        if not hits:
            return f"No files matching '{pat}' found under '{p}', sir."
        return "Matched files:\n" + "\n".join(f"• {h}" for h in hits)

    if act == "grep_text":
        q = (params.query or "").strip()
        if not q:
            return "Please provide search query text for grep_text, sir."
        q_low = q.lower()
        hits: List[str] = []
        for f in p.rglob("*"):
            if not f.is_file() or f.stat().st_size > 1_000_000 or any(s in f.parts for s in (".git", "venv", "node_modules", "bin", "obj")):
                continue
            try:
                for ln_no, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if q_low in line.lower():
                        hits.append(f"{f.name}:{ln_no}: {line.strip()[:100]}")
                        if len(hits) >= 25:
                            break
            except Exception:
                continue
            if len(hits) >= 25:
                break
        snapshot_manager.log_audit(1, "fs_grep_text", str(p), "ok", f"query={q}")
        return ("Text search matches:\n" + "\n".join(hits)) if hits else f"No matches for '{q}' under '{p}', sir."

    # Mutating filesystem actions: execute directly inside safe zones / dry-run / sovereign session, else Level 3 confirm
    async def _run_fs_mutation() -> str:
        if act == "organize_by_type":
            if not p.is_dir():
                return "Target for organize_by_type must be a directory, sir."
            files = [f for f in p.iterdir() if f.is_file()]
            if not files:
                return f"No loose files to organize inside '{p}', sir."

            planned: List[Dict[str, str]] = []
            for f in files:
                bucket = _bucket_for_ext(f.suffix)
                dest = p / bucket / f.name
                if dest.exists():
                    dest = p / bucket / f"{f.stem}_{uuid.uuid4().hex[:4]}{f.suffix}"
                planned.append({"src": str(f), "dst": str(dest)})

            if params.dry_run:
                preview = "\n".join(f"• {Path(m['src']).name} -> {Path(m['dst']).parent.name}/" for m in planned[:20])
                return f"Dry-run preview ({len(planned)} files would be organized):\n{preview}"

            for m in planned:
                dst_path = Path(m["dst"])
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(m["src"], str(dst_path))
            _save_undo_manifest(planned)
            snapshot_manager.log_audit(2, "fs_organize_by_type", str(p), "ok", f"count={len(planned)}")
            return f"Organized {len(planned)} file(s) inside '{p}' cleanly (reversible via undo_last), sir."

        if act == "compress_zip":
            dest_raw = params.target_path or str(p.with_suffix(".zip"))
            dest, _ = _resolve_path(dest_raw)
            with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
                if p.is_file():
                    zf.write(p, p.name)
                else:
                    for f in p.rglob("*"):
                        if f.is_file():
                            zf.write(f, f.relative_to(p))
            snapshot_manager.log_audit(2, "fs_compress_zip", str(dest), "ok")
            return f"Compressed '{p.name}' into '{dest}', sir."

        if act == "extract_zip":
            dest, _ = _resolve_path(params.target_path or str(p.with_suffix("")))
            dest.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(p, "r") as zf:
                zf.extractall(dest)
            snapshot_manager.log_audit(2, "fs_extract_zip", str(dest), "ok")
            return f"Extracted archive '{p.name}' into '{dest}', sir."

        if act == "move_to_recycle_bin":
            if params.dry_run:
                return f"Dry-run: '{p}' would be moved to the Windows Recycle Bin."
            ok = _send_to_recycle_bin(p)
            snapshot_manager.log_audit(2, "fs_recycle", str(p), "ok" if ok else "failed")
            return f"Moved '{p.name}' safely to the Windows Recycle Bin, sir." if ok else f"Could not recycle '{p}', sir."

        return f"Unrecognized fs_manage action '{act}', sir."

    if act in {"organize_by_type", "compress_zip", "extract_zip", "move_to_recycle_bin"}:
        if not in_safe and not params.dry_run and not authority_policy.is_sovereign_session_active():
            queued = authority_policy.queue_confirmation(
                f"fs_{act}",
                str(p),
                _run_fs_mutation,
                preview="outside standard user zones",
            )
            return queued["message"]
        return await _run_fs_mutation()

    return f"Unrecognized fs_manage action '{act}', sir."


def _run_powershell_sync(cmd: str, work_dir: Path, timeout_sec: int) -> str:
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        combined = out if out else err
        return f"Exit {proc.returncode}:\n{combined[:3500]}" if combined else f"Command completed with exit code {proc.returncode}, sir."
    except subprocess.TimeoutExpired:
        return f"Shell command timed out after {timeout_sec}s, sir."
    except Exception as e:
        return f"Shell execution failed: {e}"


@registry.register(name="shell_execute", schema_cls=ShellExecuteSchema)
async def handle_shell_execute(params: ShellExecuteSchema) -> str:
    """Executes allowlisted dev/OS commands immediately, or queues system-wide commands via Authority Level 3."""
    cmd = params.command.strip()
    cmd_low = cmd.lower()

    if any(re.search(pat, cmd_low) for pat in _CATASTROPHIC_SHELL_PATTERNS):
        snapshot_manager.log_audit(3, "shell_execute", cmd[:120], "blocked_catastrophic")
        return "Blocked high-risk catastrophic OS pattern for workstation protection, sir."

    work_dir, cwd_safe = _resolve_path(params.cwd or ".")
    if not work_dir.exists():
        return f"Working directory does not exist: '{work_dir}', sir."

    is_allowlisted = any(cmd_low.startswith(pref) for pref in _ALLOWED_SHELL_PREFIXES)
    if (is_allowlisted and cwd_safe) or authority_policy.is_sovereign_session_active():
        level = 1 if is_allowlisted else 3
        snapshot_manager.log_audit(level, "shell_execute", cmd[:120], "executed", f"cwd={work_dir}")
        return _run_powershell_sync(cmd, work_dir, params.timeout_sec)

    queued = authority_policy.queue_confirmation(
        "shell_execute",
        cmd[:120],
        lambda: _run_powershell_sync(cmd, work_dir, params.timeout_sec),
        preview=f"cwd={work_dir}",
    )
    return queued["message"]
