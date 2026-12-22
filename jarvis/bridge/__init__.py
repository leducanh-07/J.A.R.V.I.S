"""Bridges to native Windows sidecar services."""
from .win_sidecar import sidecar, ensure_sidecar_running

__all__ = ["sidecar", "ensure_sidecar_running"]
