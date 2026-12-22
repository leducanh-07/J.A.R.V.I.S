"""
J.A.R.V.I.S. System Sovereignty — Dynamic Authority Matrix, Transactional Snapshots & Audit Log
Provides:
- Level 1 (Autonomous Safe): instant execution + JSONL audit logging
- Level 2 (Reversible Intervention): automatic .bak / .reg snapshot before edits + 1-command rollback
- Level 3 (Sovereign Admin Gate): interactive confirmation queue (/confirm sys_...) + optional 15m sovereign session
- Official Windows privilege inspection & interactive UAC prompt wrapper (never bypasses OS security)
"""
from __future__ import annotations

import ctypes
import inspect
import json
import logging
import os
import shutil
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("jarvis.core.authority")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def is_admin() -> bool:
    """Returns True if the current process holds Windows Administrator privileges."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _normalize_reg_key(raw_key: str) -> str:
    """Normalizes registry root prefixes into standard reg.exe syntax (HKCU\\..., HKLM\\...)."""
    cleaned = raw_key.strip().strip("\"'")
    replacements = (
        ("HKEY_CURRENT_USER\\", "HKCU\\"),
        ("HKEY_LOCAL_MACHINE\\", "HKLM\\"),
        ("HKEY_CLASSES_ROOT\\", "HKCR\\"),
        ("HKEY_USERS\\", "HKU\\"),
        ("HKEY_CURRENT_CONFIG\\", "HKCC\\"),
    )
    upper = cleaned.upper()
    for long_prefix, short_prefix in replacements:
        if upper.startswith(long_prefix):
            return short_prefix + cleaned[len(long_prefix):]
    return cleaned


class SystemSnapshotManager:
    """Manages transactional file/Registry backups and audit logs prior to system mutations."""

    def __init__(
        self,
        snapshot_dir: Optional[Path] = None,
        audit_log: Optional[Path] = None,
    ):
        self.snapshot_dir = Path(snapshot_dir or "data/system_snapshots")
        self.audit_log = Path(audit_log or "logs/system_audit.jsonl")
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self.audit_log.parent.mkdir(parents=True, exist_ok=True)

    def log_audit(
        self,
        level: int,
        action: str,
        target: str,
        status: str,
        details: str = "",
    ) -> None:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "is_admin": is_admin(),
            "level": level,
            "action": action,
            "target": target[:240],
            "status": status,
            "details": details[:400],
        }
        try:
            with self.audit_log.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.debug(f"Audit log write note: {e}")

    def backup_file(self, path: Path) -> Dict[str, Any]:
        """Creates a .bak snapshot of a file (or records non-existence) before mutation."""
        target = Path(path).resolve()
        snap_id = uuid.uuid4().hex[:8]
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        existed = target.is_file()
        backup_path: Optional[Path] = None

        if existed:
            backup_path = (self.snapshot_dir / f"{ts}_{snap_id}_{target.name}.bak").resolve()
            shutil.copy2(target, backup_path)

        manifest: Dict[str, Any] = {
            "id": snap_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "kind": "file",
            "original_path": str(target),
            "existed": existed,
            "backup_path": str(backup_path) if backup_path else None,
            "rolled_back": False,
        }
        manifest_file = self.snapshot_dir / f"snap_{snap_id}.json"
        manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        self.log_audit(2, "snapshot_file", str(target), "created", f"snap_id={snap_id}, existed={existed}")
        return manifest

    def backup_registry_key(self, reg_key: str) -> Dict[str, Any]:
        """Exports an existing Registry key to a .reg file (or marks key as newly created) before edits."""
        norm_key = _normalize_reg_key(reg_key)
        snap_id = uuid.uuid4().hex[:8]
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

        probe = subprocess.run(
            ["reg", "query", norm_key],
            capture_output=True,
            text=True,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        existed = probe.returncode == 0
        backup_path: Optional[Path] = None

        if existed:
            backup_path = (self.snapshot_dir / f"{ts}_{snap_id}.reg").resolve()
            exp = subprocess.run(
                ["reg", "export", norm_key, str(backup_path), "/y"],
                capture_output=True,
                text=True,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
            if exp.returncode != 0:
                backup_path = None
                logger.warning(f"reg export failed for {norm_key}: {exp.stderr.strip()}")

        manifest: Dict[str, Any] = {
            "id": snap_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "kind": "registry",
            "reg_key": norm_key,
            "existed": existed,
            "backup_path": str(backup_path) if backup_path else None,
            "rolled_back": False,
        }
        manifest_file = self.snapshot_dir / f"snap_{snap_id}.json"
        manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        self.log_audit(2, "snapshot_registry", norm_key, "created", f"snap_id={snap_id}, existed={existed}")
        return manifest

    def rollback_last(self, snapshot_id: Optional[str] = None) -> Dict[str, Any]:
        """Restores the specified snapshot (or most recent un-rolled-back snapshot)."""
        if snapshot_id:
            candidates = [self.snapshot_dir / f"snap_{snapshot_id.strip()}.json"]
        else:
            candidates = sorted(
                self.snapshot_dir.glob("snap_*.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )

        selected_file: Optional[Path] = None
        selected_data: Optional[Dict[str, Any]] = None
        for cand in candidates:
            if not cand.is_file():
                continue
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if not data.get("rolled_back") or snapshot_id:
                    selected_file = cand
                    selected_data = data
                    break
            except Exception:
                continue

        if not selected_file or not selected_data:
            return {"ok": False, "id": None, "summary": "No active system snapshot is available to roll back, sir."}

        snap_id = selected_data.get("id")
        kind = selected_data.get("kind")

        try:
            if kind == "file":
                orig = Path(selected_data["original_path"])
                if selected_data.get("existed"):
                    bak = Path(selected_data["backup_path"])
                    if not bak.is_file():
                        return {"ok": False, "id": snap_id, "summary": f"Backup file missing for snapshot {snap_id}."}
                    orig.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(bak, orig)
                    summary = f"Restored file '{orig}' from snapshot {snap_id}."
                else:
                    if orig.is_file():
                        orig.unlink()
                    summary = f"Removed newly created file '{orig}' per snapshot {snap_id}."

            elif kind == "registry":
                reg_key = selected_data["reg_key"]
                if selected_data.get("existed"):
                    bak_reg = selected_data.get("backup_path")
                    if not bak_reg or not Path(bak_reg).is_file():
                        return {"ok": False, "id": snap_id, "summary": f"Registry backup missing for snapshot {snap_id}."}
                    # Delete and re-import ensures newly added values under the key do not linger
                    subprocess.run(["reg", "delete", reg_key, "/f"], capture_output=True, creationflags=_CREATE_NO_WINDOW, check=False)
                    imp = subprocess.run(
                        ["reg", "import", bak_reg],
                        capture_output=True,
                        text=True,
                        creationflags=_CREATE_NO_WINDOW,
                        check=False,
                    )
                    if imp.returncode != 0:
                        return {"ok": False, "id": snap_id, "summary": f"Registry import failed: {imp.stderr.strip()}"}
                    summary = f"Restored Registry key '{reg_key}' from snapshot {snap_id}."
                else:
                    del_res = subprocess.run(
                        ["reg", "delete", reg_key, "/f"],
                        capture_output=True,
                        text=True,
                        creationflags=_CREATE_NO_WINDOW,
                        check=False,
                    )
                    if del_res.returncode not in (0, 1):
                        return {"ok": False, "id": snap_id, "summary": f"Registry cleanup failed: {del_res.stderr.strip()}"}
                    summary = f"Removed newly created Registry key '{reg_key}' per snapshot {snap_id}."
            else:
                return {"ok": False, "id": snap_id, "summary": f"Unsupported snapshot kind '{kind}'."}

            selected_data["rolled_back"] = True
            selected_data["rolled_back_at"] = datetime.now(timezone.utc).isoformat()
            selected_file.write_text(json.dumps(selected_data, ensure_ascii=False, indent=2), encoding="utf-8")
            self.log_audit(2, "rollback", str(snap_id), "restored", summary)
            return {"ok": True, "id": snap_id, "summary": summary}

        except Exception as e:
            self.log_audit(2, "rollback", str(snap_id), "error", str(e))
            return {"ok": False, "id": snap_id, "summary": f"Rollback failed: {e}"}


class AuthorityPolicy:
    """3-Tier dynamic governance policy replacing blind permanent blocks with reversible/confirmable actions."""

    def __init__(self, snapshots: SystemSnapshotManager):
        self.snapshots = snapshots
        self._sovereign_until: float = 0.0
        self._pending: Dict[str, Dict[str, Any]] = {}

    def grant_sovereign_session(self, minutes: int = 15) -> float:
        clamped = max(1, min(120, int(minutes)))
        self._sovereign_until = time.monotonic() + (clamped * 60)
        self.snapshots.log_audit(3, "sovereign_session", f"{clamped}m", "granted", "Temporary Level-3 unlock")
        return self._sovereign_until

    def revoke_sovereign_session(self) -> None:
        self._sovereign_until = 0.0
        self.snapshots.log_audit(3, "sovereign_session", "0m", "revoked", "Session locked back to standard policy")

    def is_sovereign_session_active(self) -> bool:
        return time.monotonic() < self._sovereign_until

    def queue_confirmation(
        self,
        action: str,
        target: str,
        handler: Callable[[], Any],
        preview: str = "",
    ) -> Dict[str, str]:
        cid = f"sys_{uuid.uuid4().hex[:6]}"
        self._pending[cid] = {
            "id": cid,
            "action": action,
            "target": target,
            "handler": handler,
            "preview": preview,
            "created_at": time.monotonic(),
        }
        self.snapshots.log_audit(3, action, target, "queued_confirmation", f"id={cid}; {preview}")
        preview_note = f" ({preview})" if preview else ""
        msg = (
            f"Authority Level 3 confirmation required [{cid}] for {action} on '{target}'{preview_note}. "
            f"Reply '/confirm {cid}' (or '/sovereign 15' to unlock Level-3 operations for 15 minutes) to proceed, sir."
        )
        return {"id": cid, "message": msg}

    async def execute_confirmed(self, cid: str) -> Optional[str]:
        item = self._pending.pop(cid, None)
        if not item:
            return None
        handler = item["handler"]
        try:
            if inspect.iscoroutinefunction(handler):
                res = await handler()
            else:
                res = handler()
                if inspect.isawaitable(res):
                    res = await res
            out = str(res) if res is not None else "Done."
            self.snapshots.log_audit(3, item["action"], item["target"], "confirmed_executed", out[:240])
            return out
        except Exception as e:
            self.snapshots.log_audit(3, item["action"], item["target"], "confirmed_error", str(e))
            return f"Confirmed action [{cid}] encountered an error: {e}"

    def cancel_confirmed(self, cid: str) -> bool:
        item = self._pending.pop(cid, None)
        if not item:
            return False
        self.snapshots.log_audit(3, item["action"], item["target"], "cancelled", f"id={cid}")
        return True

    def list_pending(self) -> List[Dict[str, Any]]:
        now = time.monotonic()
        # Expire confirmations older than 15 minutes
        expired = [k for k, v in self._pending.items() if (now - v["created_at"]) > 900]
        for k in expired:
            self._pending.pop(k, None)
        return [
            {"id": v["id"], "action": v["action"], "target": v["target"], "preview": v["preview"]}
            for v in self._pending.values()
        ]

    @staticmethod
    def request_uac_elevation(executable: str, args: str = "", cwd: Optional[str] = None) -> bool:
        """Triggers the official Windows UAC Consent UI ('runas') for interactive user approval."""
        try:
            work_dir = cwd or str(Path.cwd())
            ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, args, work_dir, 1)
            return int(ret) > 32
        except Exception as e:
            logger.warning(f"UAC elevation prompt could not be launched: {e}")
            return False


snapshot_manager = SystemSnapshotManager()
authority_policy = AuthorityPolicy(snapshot_manager)
