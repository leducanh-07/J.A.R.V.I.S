"""
J.A.R.V.I.S. 2.0 General-Purpose Chrome Browser Tools (CDP / Playwright)
Exposes compact DOM inspection, semantic action execution, and deterministic batching.
"""
from __future__ import annotations

import logging
from typing import List

from jarvis.browser.cdp_bridge import browser_bridge
from jarvis.core.tool_registry import registry
from jarvis.perception.world_state import capture_world_snapshot
from jarvis.schemas.browser import BrowserActSchema, BrowserExecuteBatchSchema, BrowserInspectSchema

logger = logging.getLogger("jarvis.tools.browser")


@registry.register(name="browser_inspect", schema_cls=BrowserInspectSchema)
async def handle_browser_inspect(params: BrowserInspectSchema) -> str:
    """Inspects the active Chrome tab (or matching URL/title tab) via CDP into a compact DOM element map."""
    snap = await capture_world_snapshot(url_hint=params.url_hint or "", element_limit=params.limit, try_browser=True)
    if not snap.browser_connected:
        return "Chrome CDP session is not connected yet, sir. Open Chrome Workspace or navigate to a URL first."
    if snap.auth_state == "login_required":
        return (
            f"PAGE_BOUNDARY: LOGIN_REQUIRED on {snap.active_tab_title} ({snap.active_tab_url}). "
            "Please sign in directly in Chrome before continuing."
        )
    if snap.auth_state == "captcha_blocked":
        return (
            f"PAGE_BOUNDARY: CAPTCHA_BLOCKED on {snap.active_tab_title} ({snap.active_tab_url}). "
            "Human verification is required in Chrome."
        )
    return snap.to_compact_prompt(max_elements=params.limit)


@registry.register(name="browser_act", schema_cls=BrowserActSchema)
async def handle_browser_act(params: BrowserActSchema) -> str:
    """Performs a semantic DOM action (click, fill, type, press, select, navigate, upload_file) on Chrome."""
    res = await browser_bridge.perform_action(
        action=params.action,
        target=params.target or "",
        text=params.text or "",
        url_hint=params.url_hint or "",
        wait_ms=params.wait_ms,
    )
    net_summary = ""
    events: List[dict] = res.get("network_events") or []
    if events:
        last = events[-1]
        net_summary = f" | Network: {last['method']} {last['status']}"
    return f"Executed browser '{params.action}' on '{res.get('title', 'Chrome')}' ({res.get('url', '')}){net_summary}, sir."


@registry.register(name="browser_execute_batch", schema_cls=BrowserExecuteBatchSchema)
async def handle_browser_execute_batch(params: BrowserExecuteBatchSchema) -> str:
    """Executes a deterministic batch of DOM steps inside Chrome with optional network-verified save."""
    steps = [s.model_dump() for s in params.steps]
    res = await browser_bridge.execute_batch(
        steps=steps,
        url_hint=params.url_hint,
        save_trigger_text=params.save_trigger_text,
        stop_on_error=params.stop_on_error,
    )
    if not res.get("ok"):
        err_preview = "; ".join(res.get("errors", [])[:2])
        return f"Batch halted at step {res.get('completed')}/{res.get('total')}: {err_preview}"

    save_note = ""
    if res.get("save_events"):
        statuses = ", ".join(f"{e['method']} {e['status']}" for e in res["save_events"][-3:])
        save_note = f" | Save responses: [{statuses}]"
    return f"Completed {res.get('completed')}/{res.get('total')} browser steps cleanly{save_note}, sir."
