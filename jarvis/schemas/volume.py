from typing import Literal, Optional
from pydantic import BaseModel, Field


class VolumeControlSchema(BaseModel):
    """Schema for controlling system audio volume and mute state."""
    action: Literal["set", "up", "down", "mute", "unmute"] = Field(
        ...,
        description="Volume action to perform. 'set' sets volume to specific level (0-100); 'up' increases volume; 'down' decreases volume; 'mute' silences audio; 'unmute' restores audio."
    )
    level: Optional[int] = Field(
        default=None,
        ge=0,
        le=100,
        description="Target volume level from 0 to 100. Required when action is 'set'."
    )
