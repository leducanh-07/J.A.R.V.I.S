from typing import Literal, Optional
from pydantic import BaseModel, Field


class WindowControlSchema(BaseModel):
    """Schema for controlling desktop application windows, Windows 11 snap layouts, and listing open/background processes."""
    app_name: Optional[str] = Field(
        default="",
        description="Name or title of the target application (e.g. 'Spotify', 'Chrome', 'Visual Studio Code', 'Discord', 'Notepad', 'Telegram'). Optional when action is 'list'."
    )
    action: Literal["maximize", "minimize", "focus", "restore", "close", "snap", "list"] = Field(
        default="maximize",
        description="Window action to perform: 'maximize' (expand to full screen), 'minimize' (hide to taskbar), 'focus' (bring to front), 'restore' (restore minimized/background window), 'close' (terminate application), 'snap' (snap into Windows 11 layout), 'list' (list all open, minimized, and background windows)."
    )
    snap_position: Optional[Literal[
        "left_half", "right_half",
        "left_two_thirds", "right_one_third",
        "top_left", "top_right", "bottom_left", "bottom_right",
        "top_half", "bottom_half",
        "left_third", "center_third", "right_third"
    ]] = Field(
        default="left_half",
        description="Target Windows 11 Snap layout position when action is 'snap'. 'left_half' (50% left), 'right_half' (50% right), 'left_two_thirds' (67% left), 'right_one_third' (33% right), 'top_left', 'top_right', 'bottom_left', 'bottom_right' (4 quadrants), 'top_half', 'bottom_half'."
    )


class BrowserSearchSchema(BaseModel):
    """Schema for directly searching or navigating inside a desktop web browser (e.g. Chrome or Edge)."""
    query: str = Field(
        ...,
        description="Search query or website/URL to enter in the browser search/address bar (e.g. 'hdtoday', 'youtube.com')."
    )
    browser: Optional[str] = Field(
        default="chrome",
        description="Target browser name ('chrome' or 'edge'). Defaults to 'chrome'."
    )
    submit: bool = Field(
        default=True,
        description="Whether to press Enter after typing into the address/search bar. True for searching/opening; False to only type into the search bar."
    )
