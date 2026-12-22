from typing import Literal, Optional
from pydantic import BaseModel, Field


class FsManageSchema(BaseModel):
    """Schema for safe, reversible local filesystem inspection, search, organization, archiving, and Recycle Bin ops."""
    action: Literal[
        "list_dir",
        "search_glob",
        "grep_text",
        "organize_by_type",
        "compress_zip",
        "extract_zip",
        "move_to_recycle_bin",
        "undo_last",
    ] = Field(..., description="Filesystem operation to execute.")
    path: str = Field(default=".", description="Target directory or file path (Workspace, data/, Downloads, Desktop, temp).")
    target_path: Optional[str] = Field(default="", description="Optional destination path for zip/extract.")
    pattern: Optional[str] = Field(default="*", description="Glob pattern for search_glob (e.g. '*.py', '*.xmind').")
    query: Optional[str] = Field(default="", description="Substring/text to search inside files when action='grep_text'.")
    dry_run: bool = Field(default=False, description="When True, previews file moves without modifying disk.")


class ShellExecuteSchema(BaseModel):
    """Schema for executing governed local OS/Dev read-only or workspace build commands."""
    command: str = Field(..., description="PowerShell/CLI command within allowed read-only or dev-build policy.")
    cwd: Optional[str] = Field(default=".", description="Working directory inside safe root zones.")
    timeout_sec: int = Field(default=20, ge=2, le=90, description="Execution timeout in seconds.")
