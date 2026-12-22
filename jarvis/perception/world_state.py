"""
J.A.R.V.I.S. 2.0 Unified World State Perception
Merges desktop window/UIA telemetry, Chrome CDP DOM/AXTree snapshots, and active file context
into a compact prompt representation safe for small-context local reasoning.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger("jarvis.perception.world_state")


@dataclass
class WorldSnapshot:
    """Compact snapshot of the user's workstation and active browser environment."""
    foreground_app: str = "unknown"
    foreground_title: str = ""
    browser_connected: bool = False
    active_tab_url: str = ""
    active_tab_title: str = ""
    auth_state: str = "unknown"  # authenticated | login_required | captcha_blocked | unknown
    ui_framework: str = "standard"
    interactive_elements: List[Dict[str, Any]] = field(default_factory=list)
    desktop_controls: List[Dict[str, Any]] = field(default_factory=list)
    active_file_hint: Optional[str] = None
    notes: List[str] = field(default_factory=list)

    def to_compact_prompt(self, max_elements: int = 50) -> str:
        """Formats the world snapshot into concise structured text under ~900 tokens."""
        lines = [
            f"FOREGROUND APP: {self.foreground_app} | TITLE: {self.foreground_title[:90]}",
        ]
        if self.active_file_hint:
            lines.append(f"ACTIVE CONTEXT FILE: {self.active_file_hint}")

        if self.browser_connected:
            lines.append(
                f"CHROME CDP TAB: {self.active_tab_title[:70]} ({self.active_tab_url}) "
                f"| AUTH={self.auth_state} | FRAMEWORK={self.ui_framework}"
            )
            if self.interactive_elements:
                lines.append("BROWSER INTERACTIVE ELEMENTS:")
                for el in self.interactive_elements[:max_elements]:
                    ref = el.get("ref", "?")
                    role = el.get("role", el.get("tag", "el"))
                    label = (el.get("text") or el.get("placeholder") or el.get("aria") or "").replace("\n", " ")[:60]
                    extra = f" val='{el['value'][:25]}'" if el.get("value") else ""
                    lines.append(f"  [{ref}] <{role}> \"{label}\"{extra}")
        elif self.desktop_controls:
            lines.append("DESKTOP UIA CONTROLS:")
            for idx, ctrl in enumerate(self.desktop_controls[:20], 1):
                lines.append(
                    f"  [u{idx}] <{ctrl.get('type', 'Ctrl')}> \"{ctrl.get('name', '')[:50]}\" @({ctrl.get('x')},{ctrl.get('y')})"
                )

        if self.notes:
            lines.append("NOTES: " + "; ".join(self.notes[:5]))
        return "\n".join(lines)


async def capture_world_snapshot(
    url_hint: str = "",
    active_file_hint: Optional[str] = None,
    element_limit: int = 60,
    try_browser: bool = True,
) -> WorldSnapshot:
    """Captures active Windows foreground context plus live Chrome CDP snapshot when attached."""
    from jarvis.tools.screen_inspector import get_foreground_window_details

    fg = get_foreground_window_details()
    snap = WorldSnapshot(
        foreground_app=str(fg.get("process", "unknown")),
        foreground_title=str(fg.get("title", "")),
        active_file_hint=active_file_hint,
    )

    if try_browser:
        try:
            from jarvis.browser.cdp_bridge import browser_bridge
            if await browser_bridge.is_cdp_available() or browser_bridge.has_active_page():
                dom_info = await browser_bridge.inspect_tab(url_hint=url_hint, limit=element_limit)
                if dom_info.get("connected"):
                    snap.browser_connected = True
                    snap.active_tab_url = dom_info.get("url", "")
                    snap.active_tab_title = dom_info.get("title", "")
                    snap.auth_state = dom_info.get("auth_state", "unknown")
                    snap.ui_framework = dom_info.get("ui_framework", "standard")
                    snap.interactive_elements = dom_info.get("elements", [])
        except Exception as e:
            logger.debug(f"Browser snapshot skipped: {e}")

    if not snap.browser_connected:
        try:
            from jarvis.bridge.win_sidecar import sidecar
            if sidecar.is_alive():
                controls = sidecar.call("uia.inspect_window", {"max_items": 20})
                if isinstance(controls, list):
                    snap.desktop_controls = controls
        except Exception as e:
            logger.debug(f"Desktop UIA snapshot note: {e}")

    return snap
