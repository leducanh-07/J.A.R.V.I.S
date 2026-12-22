from typing import Literal
from pydantic import BaseModel, Field


class SystemControlSchema(BaseModel):
    """Schema for workstation security, power plan, reboot/shutdown, and telemetry."""
    action: Literal[
        "lock",
        "sleep",
        "hibernate",
        "restart",
        "shutdown",
        "power_high_perf",
        "power_balanced",
        "telemetry",
        "specs",
    ] = Field(
        ...,
        description="System action: lock, sleep, hibernate, restart, shutdown, power_high_perf, power_balanced, telemetry, specs."
    )
