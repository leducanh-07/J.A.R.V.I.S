"""
J.A.R.V.I.S. System Sovereignty Pydantic Tool Schemas
Concise schemas preserving small-VRAM context headroom (num_ctx = 3072).
"""
from typing import Literal, Optional
from pydantic import BaseModel, Field


class ProcessGovernorSchema(BaseModel):
    """Controls processes, hung windows, CPU priority, Standby RAM, and per-app audio mixer."""
    action: Literal[
        "list_heavy",
        "check_hung",
        "set_priority",
        "terminate",
        "purge_standby_ram",
        "app_volume",
        "list_app_audio",
    ] = Field(..., description="Process or per-app audio control action.")
    target: Optional[str] = Field(None, description="Process name, PID string, or app audio name.")
    priority: Optional[Literal["low", "below_normal", "normal", "above_normal", "high"]] = Field(
        None, description="CPU priority level for set_priority."
    )
    volume_level: Optional[int] = Field(None, ge=0, le=100, description="App volume percentage (0-100).")
    mute: Optional[bool] = Field(None, description="Mute state for app_volume.")


class ServiceStartupSchema(BaseModel):
    """Manages Windows Services, startup programs, and winget software packages."""
    action: Literal[
        "list_services",
        "start_service",
        "stop_service",
        "restart_service",
        "list_startup",
        "winget_search",
        "winget_install",
        "winget_upgrade",
    ] = Field(..., description="Service, startup, or package action.")
    target: Optional[str] = Field(None, description="Service name or winget package ID/query.")


class NetworkToolSchema(BaseModel):
    """Diagnoses local/ISP latency, owns/frees network ports, and resets DNS or adapters."""
    action: Literal[
        "port_owner",
        "free_port",
        "ping_diagnostics",
        "flush_dns",
        "reset_adapter",
    ] = Field(..., description="Network diagnostic or remediation action.")
    port: Optional[int] = Field(None, ge=1, le=65535, description="TCP/UDP port number.")
    target: Optional[str] = Field(None, description="Optional adapter name or host target.")


class StorageRegistrySchema(BaseModel):
    """Scans bloat, cleans temp/GPU shader caches, reads/writes Registry with snapshots, and rolls back."""
    action: Literal[
        "scan_bloat",
        "clean_caches",
        "reg_read",
        "reg_write",
        "rollback_snapshot",
    ] = Field(..., description="Storage cleanup, Registry, or snapshot rollback action.")
    reg_path: Optional[str] = Field(None, description="Registry key path (e.g. HKCU\\Software\\...).")
    value_name: Optional[str] = Field(None, description="Registry value name.")
    value_data: Optional[str] = Field(None, description="Registry value data string.")
    value_type: Literal["REG_SZ", "REG_DWORD", "REG_QWORD"] = Field("REG_SZ", description="Registry value type.")
    snapshot_id: Optional[str] = Field(None, description="Optional snapshot ID for rollback_snapshot.")
