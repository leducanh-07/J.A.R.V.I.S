from typing import List, Literal, Optional
from pydantic import BaseModel, Field


class BrowserInspectSchema(BaseModel):
    """Schema for attaching to live Chrome via CDP and capturing a compact DOM + AXTree snapshot."""
    url_hint: Optional[str] = Field(
        default="",
        description="Optional URL or page title substring to match an open tab (e.g. 'rikkei.edu.vn', 'github'). Leave empty to inspect the active tab."
    )
    limit: int = Field(
        default=80,
        ge=10,
        le=200,
        description="Maximum number of visible interactive DOM elements to index."
    )


class BrowserActSchema(BaseModel):
    """Schema for semantic interaction against a live Chrome page via Playwright CDP."""
    action: Literal[
        "navigate",
        "click",
        "fill",
        "type",
        "press",
        "hover",
        "select",
        "scroll",
        "upload_file",
        "wait_for",
    ] = Field(..., description="Browser action to execute on the active or matched Chrome tab.")
    target: Optional[str] = Field(
        default="",
        description="Element ID from browser_inspect (e.g. 'e12'), visible text/label, CSS selector, or destination URL when action='navigate'."
    )
    text: Optional[str] = Field(
        default="",
        description="Text/value to type/fill, key name for 'press' (e.g. 'Enter', 'Tab'), or file path for 'upload_file'."
    )
    url_hint: Optional[str] = Field(
        default="",
        description="Optional tab URL/title hint to focus before acting."
    )
    wait_ms: int = Field(
        default=250,
        ge=0,
        le=15000,
        description="Wait delay in milliseconds after action or timeout for 'wait_for'."
    )


class BrowserBatchStep(BaseModel):
    """Single deterministic action inside a batched browser sequence."""
    action: Literal["click", "fill", "type", "press", "hover", "select", "scroll", "wait"] = Field(...)
    target: str = Field(default="", description="Element ref (e.g. 'e12'), selector, visible text, or key.")
    value: str = Field(default="", description="Value to fill/type or option to select.")
    delay_ms: int = Field(default=60, ge=0, le=5000)


class BrowserExecuteBatchSchema(BaseModel):
    """Schema for running a deterministic sequence of DOM steps inside Chrome with progress and verification."""
    steps: List[BrowserBatchStep] = Field(..., description="Ordered deterministic browser steps to execute.")
    url_hint: str = Field(default="", description="Optional URL/title substring to select the target tab.")
    save_trigger_text: str = Field(
        default="",
        description="Optional visible Save/Submit button text to trigger after steps complete (monitoring HTTP response)."
    )
    stop_on_error: bool = Field(default=True, description="Abort remaining steps immediately on first failure.")
