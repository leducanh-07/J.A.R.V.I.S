from typing import Literal, Optional, List
from pydantic import BaseModel, Field


class VisionInteractSchema(BaseModel):
    """Schema for visual computer-use desktop interaction (clicking, coordinates, hotkeys, dragging, typing, inspect)."""
    action: Literal[
        "click", "double_click", "right_click",
        "click_coords", "drag",
        "type", "scroll",
        "hotkey", "key",
        "inspect"
    ] = Field(
        ...,
        description="Visual interaction action: 'click' (by text/icon), 'double_click', 'right_click', 'click_coords' (by x,y), 'drag' (from x1,y1 to x2,y2), 'type' (type text), 'scroll', 'hotkey' (key combination e.g. ctrl+s), 'key' (single key e.g. enter, esc), 'inspect' (examine and describe screen state)."
    )
    target_description: Optional[str] = Field(
        default="",
        description="Natural language description of the visual element or button on screen (e.g. 'green play button', 'search bar', 'close button', 'Save button'). Optional when using coords, hotkey, or inspect."
    )
    coords: Optional[List[int]] = Field(
        default=None,
        description="Pixel coordinates: [x, y] for click_coords; or [start_x, start_y, end_x, end_y] for drag."
    )
    keys: Optional[List[str]] = Field(
        default=None,
        description="List of key names for 'hotkey' (e.g. ['ctrl', 's'], ['alt', 'tab'], ['win', 'd'], ['ctrl', 'w']) or single key for 'key' (e.g. ['enter'], ['esc'], ['tab'], ['f5'])."
    )
    text_to_type: Optional[str] = Field(
        default=None,
        description="Text content to type into the active field if action is 'type'."
    )
    scroll_direction: Optional[Literal["up", "down"]] = Field(
        default="down",
        description="Scroll direction if action is 'scroll'."
    )
