"""
J.A.R.V.I.S. 3.x Chrome DevTools Accessibility Tree (AXTree) Perception & Action Engine
Mirrors Antigravity's Chrome DevTools MCP workflow:
- Perceives any web page via CDP `Accessibility.getFullAXTree` (no fragile CSS class hacks).
- Maps every interactive & contextual element to a fresh `uid` + `backendDOMNodeId` (zero
  injected `data-*` attributes that React/Next.js re-renders wipe during async LLM calls).
- Self-recovers automatically on stale DOM nodes by re-snapshotting and matching `(role, name)`.
- Supports `<input>`, `<textarea>`, `[contenteditable='true']`, and TinyMCE iframes uniformly.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("jarvis.browser.axtree")

_INTERACTIVE_ROLES = {
    "button",
    "link",
    "textbox",
    "searchbox",
    "combobox",
    "listbox",
    "option",
    "radio",
    "checkbox",
    "tab",
    "menuitem",
    "menuitemcheckbox",
    "menuitemradio",
    "slider",
    "switch",
    "treeitem",
    "spinbutton",
}

_CONTEXT_ROLES = {
    "heading",
    "dialog",
    "alertdialog",
    "alert",
    "status",
    "code",
    "paragraph",
    "StaticText",
    "InlineTextBox",
    "listitem",
    "cell",
    "rowheader",
    "columnheader",
    "contentinfo",
    "navigation",
    "main",
    "region",
}

_AUTH_CHECK_JS = r"""
() => {
    const bodyText = (document.body?.innerText || "").toLowerCase();
    const urlLow = location.href.toLowerCase();
    const isVis = (el, minSize = 2) => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        if (r.width < minSize || r.height < minSize || r.bottom <= 0 || r.right <= 0) return false;
        let cur = el;
        while (cur && cur !== document.body) {
            const st = window.getComputedStyle(cur);
            if (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity) === 0) return false;
            cur = cur.parentElement;
        }
        return true;
    };
    const captchaEls = Array.from(
        document.querySelectorAll('iframe[src*="recaptcha"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], .cf-turnstile')
    );
    const hasCaptcha = Boolean(
        captchaEls.some(el => isVis(el, 30))
        || bodyText.includes("verify you are human")
    );
    const pwEls = Array.from(document.querySelectorAll('input[type="password"]:not([disabled])'));
    const hasPw = pwEls.some(el => isVis(el, 4));
    if (hasCaptcha) return "captcha_blocked";
    if (hasPw || urlLow.includes("/login") || urlLow.includes("/signin")) return "login_required";
    return "authenticated";
}
"""


@dataclass
class AXNode:
    uid: str
    role: str
    name: str
    description: str = ""
    value: str = ""
    backend_dom_node_id: Optional[int] = None
    frame_url: str = ""
    disabled: bool = False
    checked: Optional[bool] = None
    selected: Optional[bool] = None
    expanded: Optional[bool] = None
    focused: bool = False
    in_dialog: bool = False
    depth: int = 0

    def format_line(self) -> str:
        indent = "  " * min(4, max(0, self.depth))
        parts = [f"{indent}uid={self.uid}", self.role]
        if self.name:
            clean_name = self.name.replace("\n", "\\n")
            if len(clean_name) > 160:
                clean_name = clean_name[:157] + "..."
            parts.append(f'"{clean_name}"')
        if self.description and self.description != self.name:
            parts.append(f'desc="{self.description[:80]}"')
        if self.value and self.value != self.name:
            parts.append(f'val="{self.value[:80]}"')
        flags: List[str] = []
        if self.disabled:
            flags.append("disabled")
        if self.checked is True:
            flags.append("checked")
        if self.selected is True:
            flags.append("selected")
        if self.expanded is True:
            flags.append("expanded")
        if self.focused:
            flags.append("focused")
        if self.in_dialog:
            flags.append("IN_DIALOG")
        if flags:
            parts.append("[" + ", ".join(flags) + "]")
        return " ".join(parts)


@dataclass
class AXSnapshot:
    url: str
    title: str
    auth_state: str
    nodes: List[AXNode] = field(default_factory=list)
    uid_map: Dict[str, AXNode] = field(default_factory=dict)
    ax_hash: str = ""
    has_dialog: bool = False
    iframes: List[Dict[str, str]] = field(default_factory=list)
    youtube_state: Optional[Dict[str, Any]] = None
    reading_excerpt: str = ""

    def to_compact_text(self, max_chars: int = 7500) -> str:
        header = (
            f'[PAGE] url="{self.url}" | title="{self.title}" | '
            f'auth={self.auth_state} | dialog={self.has_dialog} | interactive={self.interactive_count}'
        )
        lines = [header]
        if self.youtube_state:
            lines.append(f"[YOUTUBE_IFRAME] {self.youtube_state}")
        if self.iframes:
            iframe_str = ", ".join(f"{f.get('kind', 'iframe')}:{f.get('src', '')[:60]}" for f in self.iframes[:4])
            lines.append(f"[IFRAMES] {iframe_str}")
        for node in self.nodes:
            lines.append(node.format_line())
        if self.reading_excerpt:
            lines.append(f"[READING_EXCERPT] {self.reading_excerpt[:900]}")
        out = "\n".join(lines)
        return out[:max_chars]

    @property
    def interactive_count(self) -> int:
        return sum(1 for n in self.nodes if n.role in _INTERACTIVE_ROLES)

    def find_nodes(
        self,
        role: Optional[str] = None,
        name_contains: Optional[str] = None,
        in_dialog: Optional[bool] = None,
        enabled_only: bool = True,
    ) -> List[AXNode]:
        needle = (name_contains or "").lower().strip()
        matches: List[AXNode] = []
        for n in self.nodes:
            if role and n.role.lower() != role.lower():
                continue
            if enabled_only and n.disabled:
                continue
            if in_dialog is not None and n.in_dialog != in_dialog:
                continue
            if needle:
                hay = f"{n.name} {n.description} {n.value}".lower()
                if needle not in hay:
                    continue
            matches.append(n)
        return matches


def _ax_prop_val(raw_node: Dict[str, Any], prop_name: str) -> Any:
    for prop in raw_node.get("properties") or []:
        if prop.get("name") == prop_name:
            val_obj = prop.get("value") or {}
            return val_obj.get("value")
    return None


def _ax_field_str(raw_node: Dict[str, Any], field_name: str) -> str:
    obj = raw_node.get(field_name)
    if isinstance(obj, dict):
        v = obj.get("value")
        if v is not None:
            return str(v).strip()
    return ""


class CDPAXTreeEngine:
    """
    Chrome DevTools Protocol Accessibility Tree perception & self-healing action engine.
    Works across any web app or LMS (React, Next.js, Moodle, Canvas, Coursera).
    """

    def __init__(self) -> None:
        self._cdp_sessions: Dict[int, Any] = {}
        self._snapshot_seq: int = 0

    async def _get_cdp(self, page: Any) -> Any:
        pid = id(page)
        cdp = self._cdp_sessions.get(pid)
        if cdp is not None:
            try:
                # Lightweight liveness check
                await cdp.send("Runtime.evaluate", {"expression": "1", "returnByValue": True})
                return cdp
            except Exception:
                self._cdp_sessions.pop(pid, None)
        cdp = await page.context.new_cdp_session(page)
        try:
            await cdp.send("Accessibility.enable")
            await cdp.send("DOM.enable")
        except Exception as e:
            logger.debug(f"CDP enable note: {e}")
        self._cdp_sessions[pid] = cdp
        return cdp

    async def detach(self, page: Any) -> None:
        cdp = self._cdp_sessions.pop(id(page), None)
        if cdp is not None:
            try:
                await cdp.detach()
            except Exception:
                pass

    async def _inspect_iframes_and_youtube(self, page: Any) -> Tuple[List[Dict[str, str]], Optional[Dict[str, Any]], str]:
        iframes: List[Dict[str, str]] = []
        yt_state: Optional[Dict[str, Any]] = None
        reading_excerpt = ""

        try:
            for fr in page.frames:
                if fr == page.main_frame:
                    continue
                furl = (fr.url or "").strip()
                if not furl or furl == "about:blank":
                    continue
                low = furl.lower()
                kind = "iframe"
                if "youtube" in low:
                    kind = "youtube"
                elif "reading-html" in low:
                    kind = "reading_html"
                elif "vimeo" in low:
                    kind = "vimeo"
                elif "tinymce" in low or "message" in low:
                    kind = "editor"
                iframes.append({"kind": kind, "src": furl[:140]})

                if kind == "reading_html" and not reading_excerpt:
                    try:
                        txt = await fr.evaluate("() => (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 1200)")
                        if txt:
                            reading_excerpt = txt
                    except Exception:
                        pass
        except Exception as e:
            logger.debug(f"Iframe inspection note: {e}")

        # Probe cross-origin YouTube player controls safely via Playwright frame_locator
        try:
            yt_loc = page.locator("iframe[src*='youtube']").first
            if await yt_loc.count() > 0 and await yt_loc.is_visible():
                yt_frame = page.frame_locator("iframe[src*='youtube']").first
                play_vis = False
                pause_vis = False
                try:
                    pb = yt_frame.locator("button[aria-label='Play video'], button[aria-label='Play'], button:has-text('Play video')").first
                    play_vis = await pb.count() > 0 and await pb.is_visible()
                except Exception:
                    pass
                try:
                    ps = yt_frame.locator("button[aria-label='Pause'], button:has-text('Pause')").first
                    pause_vis = await ps.count() > 0 and await ps.is_visible()
                except Exception:
                    pass
                yt_state = {"visible": True, "paused_or_ready": play_vis, "playing": pause_vis}
        except Exception:
            pass

        return iframes, yt_state, reading_excerpt

    async def take_ax_snapshot(
        self,
        page: Any,
        max_nodes: int = 180,
        include_iframes: bool = True,
    ) -> AXSnapshot:
        """Captures a live CDP Accessibility Tree snapshot with unique uids mapped to backendDOMNodeIds."""
        self._snapshot_seq += 1
        seq = self._snapshot_seq
        url = ""
        title = ""
        auth_state = "authenticated"

        try:
            url = page.url or ""
            title = await page.title()
            auth_state = await page.evaluate(_AUTH_CHECK_JS)
        except Exception as e:
            logger.debug(f"Page meta/auth check note: {e}")

        raw_nodes: List[Dict[str, Any]] = []
        try:
            cdp = await self._get_cdp(page)
            res = await cdp.send("Accessibility.getFullAXTree")
            raw_nodes = res.get("nodes") or []
        except Exception as e:
            logger.warning(f"CDP Accessibility.getFullAXTree fallback triggered: {e}")
            raw_nodes = []

        # Build parent->children map for clean DFS order and dialog ancestry tracking
        by_id: Dict[str, Dict[str, Any]] = {}
        root_id: Optional[str] = None
        for rn in raw_nodes:
            nid = str(rn.get("nodeId", ""))
            if not nid:
                continue
            by_id[nid] = rn
            if root_id is None:
                root_id = nid

        nodes: List[AXNode] = []
        uid_map: Dict[str, AXNode] = {}
        has_dialog = False
        seen_static_texts: set[str] = set()
        counter = 0

        def _walk(nid: str, depth: int, in_dialog: bool, inside_interactive_name: str) -> None:
            nonlocal counter, has_dialog
            if len(nodes) >= max_nodes:
                return
            rn = by_id.get(nid)
            if not rn:
                return

            ignored = bool(rn.get("ignored", False))
            role = _ax_field_str(rn, "role")
            name = _ax_field_str(rn, "name")
            desc = _ax_field_str(rn, "description")
            val = _ax_field_str(rn, "value")
            backend_id = rn.get("backendDOMNodeId")

            now_in_dialog = in_dialog or (role in ("dialog", "alertdialog") and not ignored)
            if role in ("dialog", "alertdialog") and not ignored:
                has_dialog = True

            next_interactive_name = inside_interactive_name
            emit = False
            if not ignored:
                if role in _INTERACTIVE_ROLES:
                    emit = bool(name or desc or val or role in ("textbox", "searchbox", "combobox"))
                    next_interactive_name = (name or desc or "").lower()
                elif role in ("dialog", "alertdialog", "heading", "alert", "status", "code"):
                    emit = bool(name or val)
                elif role in ("StaticText", "paragraph"):
                    # Avoid duplicating text that is already the accessible name of its parent button/link
                    clean_t = re.sub(r"\s+", " ", name).strip()
                    if (
                        len(clean_t) >= 2
                        and clean_t.lower() != inside_interactive_name
                        and clean_t.lower() not in seen_static_texts
                    ):
                        emit = True
                        seen_static_texts.add(clean_t.lower())

            if emit:
                counter += 1
                uid = f"{seq}_{counter}"
                ax_node = AXNode(
                    uid=uid,
                    role=role,
                    name=name,
                    description=desc,
                    value=val,
                    backend_dom_node_id=int(backend_id) if backend_id is not None else None,
                    frame_url=url,
                    disabled=bool(_ax_prop_val(rn, "disabled")),
                    checked=_ax_prop_val(rn, "checked") if isinstance(_ax_prop_val(rn, "checked"), bool) else None,
                    selected=_ax_prop_val(rn, "selected") if isinstance(_ax_prop_val(rn, "selected"), bool) else None,
                    expanded=_ax_prop_val(rn, "expanded") if isinstance(_ax_prop_val(rn, "expanded"), bool) else None,
                    focused=bool(_ax_prop_val(rn, "focused")),
                    in_dialog=now_in_dialog,
                    depth=min(depth, 5),
                )
                nodes.append(ax_node)
                uid_map[uid] = ax_node

            child_depth = depth + (1 if emit else 0)
            for cid in rn.get("childIds") or []:
                _walk(str(cid), child_depth, now_in_dialog, next_interactive_name)
                if len(nodes) >= max_nodes:
                    break

        if root_id:
            _walk(root_id, 0, False, "")

        # Detect same-origin TinyMCE editor iframes (e.g. Moodle forums) and expose them as synthetic textbox uids
        iframes: List[Dict[str, str]] = []
        yt_state: Optional[Dict[str, Any]] = None
        reading_excerpt = ""
        if include_iframes:
            iframes, yt_state, reading_excerpt = await self._inspect_iframes_and_youtube(page)
            try:
                mce_iframes = page.locator("iframe[id$='_ifr'], iframe.tox-edit-area__iframe")
                mce_cnt = await mce_iframes.count()
                for m_i in range(min(2, mce_cnt)):
                    cand = mce_iframes.nth(m_i)
                    if await cand.is_visible():
                        counter += 1
                        uid = f"{seq}_{counter}"
                        mce_id = await cand.get_attribute("id") or f"tinymce_{m_i}"
                        ax_node = AXNode(
                            uid=uid,
                            role="textbox",
                            name=f"TinyMCE Editor ({mce_id})",
                            description="tinymce_iframe",
                            backend_dom_node_id=None,
                            frame_url=f"tinymce://{mce_id}",
                            in_dialog=False,
                            depth=1,
                        )
                        nodes.append(ax_node)
                        uid_map[uid] = ax_node
            except Exception:
                pass

        # Compute deterministic state hash for before/after verification
        sig_payload = f"{url}|{auth_state}|{has_dialog}|" + "|".join(
            f"{n.role}:{n.name[:40]}:{n.disabled}:{n.selected}:{n.in_dialog}" for n in nodes[:80]
        )
        ax_hash = hashlib.sha1(sig_payload.encode("utf-8", errors="ignore")).hexdigest()[:12]

        return AXSnapshot(
            url=url,
            title=title,
            auth_state=auth_state,
            nodes=nodes,
            uid_map=uid_map,
            ax_hash=ax_hash,
            has_dialog=has_dialog,
            iframes=iframes,
            youtube_state=yt_state,
            reading_excerpt=reading_excerpt,
        )

    async def wait_for_stable_state(
        self,
        page: Any,
        timeout_sec: float = 10.0,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> AXSnapshot:
        """Waits for SPA hydration (Next.js/React/Moodle) until meaningful AXTree nodes appear and stabilize."""
        max_polls = max(2, int(timeout_sec / 0.35))
        prev_hash = ""
        stable_hits = 0
        last_snap = await self.take_ax_snapshot(page)

        for _ in range(max_polls):
            if cancel_event is not None and cancel_event.is_set():
                return last_snap
            if last_snap.auth_state != "authenticated":
                return last_snap
            has_content = (
                last_snap.interactive_count >= 2
                or last_snap.has_dialog
                or bool(last_snap.youtube_state)
                or len(last_snap.nodes) >= 5
            )
            if has_content:
                if last_snap.ax_hash == prev_hash:
                    stable_hits += 1
                    if stable_hits >= 1:
                        return last_snap
                else:
                    stable_hits = 0
            prev_hash = last_snap.ax_hash
            await asyncio.sleep(0.35)
            last_snap = await self.take_ax_snapshot(page)

        return last_snap

    async def _click_backend_node(self, page: Any, backend_id: int) -> bool:
        """Scrolls a backendDOMNodeId into view and performs a real CDP mouse click at its box center."""
        cdp = await self._get_cdp(page)
        try:
            await cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": backend_id})
        except Exception:
            pass
        box = await cdp.send("DOM.getBoxModel", {"backendNodeId": backend_id})
        content = (box.get("model") or {}).get("content") or []
        if len(content) >= 8:
            xs = [content[0], content[2], content[4], content[6]]
            ys = [content[1], content[3], content[5], content[7]]
            cx = (min(xs) + max(xs)) / 2.0
            cy = (min(ys) + max(ys)) / 2.0
            if (max(xs) - min(xs)) > 0 and (max(ys) - min(ys)) > 0:
                await page.mouse.click(cx, cy)
                return True
        # Fallback: JS click via Runtime.callFunctionOn on the resolved node
        resolved = await cdp.send("DOM.resolveNode", {"backendNodeId": backend_id})
        obj_id = (resolved.get("object") or {}).get("objectId")
        if obj_id:
            await cdp.send(
                "Runtime.callFunctionOn",
                {
                    "objectId": obj_id,
                    "functionDeclaration": "function() { this.scrollIntoView({block:'center'}); this.click(); }",
                },
            )
            return True
        return False

    async def _semantic_click_fallback(self, page: Any, target: AXNode) -> bool:
        """Self-healing click when React/Next.js re-rendered and replaced the original backendDOMNodeId."""
        # 1) Take a fresh AXTree snapshot and match by (role, name, description, in_dialog)
        fresh = await self.take_ax_snapshot(page, include_iframes=False)
        candidates = fresh.find_nodes(
            role=target.role,
            name_contains=target.name or target.description,
            in_dialog=target.in_dialog if target.in_dialog else None,
            enabled_only=True,
        )
        for cand in candidates:
            if cand.backend_dom_node_id is not None:
                try:
                    if await self._click_backend_node(page, cand.backend_dom_node_id):
                        return True
                except Exception:
                    continue

        # 2) Direct Playwright semantic role + accessible name locator
        if target.name:
            try:
                scope = page.locator("[role='dialog']").first if target.in_dialog else page
                loc = scope.get_by_role(target.role, name=target.name).first
                if await loc.count() > 0 and await loc.is_visible():
                    await loc.click(timeout=3500)
                    return True
            except Exception:
                pass
            try:
                loc2 = page.get_by_text(target.name, exact=False).first
                if await loc2.count() > 0 and await loc2.is_visible():
                    await loc2.click(timeout=3500)
                    return True
            except Exception:
                pass
        return False

    async def click_uid(self, page: Any, uid: str, snapshot: AXSnapshot) -> Dict[str, Any]:
        """Clicks an element by snapshot uid with automatic stale-node self-recovery."""
        node = snapshot.uid_map.get(uid)
        if not node:
            return {"ok": False, "error": f"Unknown uid '{uid}' in current snapshot."}

        if node.backend_dom_node_id is not None:
            try:
                if await self._click_backend_node(page, node.backend_dom_node_id):
                    return {"ok": True, "uid": uid, "method": "cdp_backend_node", "recovered": False}
            except Exception as e:
                logger.debug(f"Stale backendDOMNodeId for uid={uid} ({node.role} '{node.name[:40]}'), self-healing: {e}")

        if await self._semantic_click_fallback(page, node):
            return {"ok": True, "uid": uid, "method": "ax_semantic_recovery", "recovered": True}
        return {"ok": False, "error": f"Could not click uid={uid} ({node.role} '{node.name[:60]}')."}

    async def _insert_paced_text(
        self,
        page: Any,
        text: str,
        human_pace: bool = False,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> bool:
        """Inserts text in natural human phrase chunks when human_pace=True; returns False if cancelled."""
        content = str(text or "")
        if not human_pace or len(content) <= 80:
            await page.keyboard.insert_text(content)
            return True

        words = content.split(" ")
        chunks: List[str] = []
        buf: List[str] = []
        buf_len = 0
        for w in words:
            buf.append(w)
            buf_len += len(w) + 1
            if buf_len >= 60 or w.endswith((".", ";", ":", "\n")):
                chunks.append(" ".join(buf))
                buf = []
                buf_len = 0
        if buf:
            chunks.append(" ".join(buf))

        for i, chunk in enumerate(chunks):
            if cancel_event is not None and cancel_event.is_set():
                return False
            piece = chunk if i == len(chunks) - 1 else (chunk + " ")
            await page.keyboard.insert_text(piece)
            await asyncio.sleep(0.32)
        return True

    async def type_uid(
        self,
        page: Any,
        uid: str,
        text: str,
        snapshot: AXSnapshot,
        clear_first: bool = True,
        human_pace: bool = False,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> Dict[str, Any]:
        """Types text cleanly into <input>, <textarea>, [contenteditable='true'], or TinyMCE iframe."""
        node = snapshot.uid_map.get(uid)
        if not node:
            return {"ok": False, "error": f"Unknown uid '{uid}' in current snapshot."}

        # Special handling for TinyMCE iframe editors (e.g. Moodle forums)
        if node.description == "tinymce_iframe" or node.frame_url.startswith("tinymce://"):
            mce_id = node.frame_url.replace("tinymce://", "").strip()
            try:
                frame_sel = f"iframe#{mce_id}" if mce_id and not mce_id.startswith("tinymce_") else "iframe[id$='_ifr'], iframe.tox-edit-area__iframe"
                body_loc = page.frame_locator(frame_sel).first.locator("body#tinymce, body[contenteditable='true'], body").first
                await body_loc.click(timeout=4000)
                if clear_first:
                    await page.keyboard.press("Control+a")
                    await page.keyboard.press("Backspace")
                ok = await self._insert_paced_text(page, text, human_pace=human_pace, cancel_event=cancel_event)
                return {"ok": ok, "uid": uid, "method": "tinymce_iframe"}
            except Exception as e:
                return {"ok": False, "error": f"TinyMCE type failed for uid={uid}: {e}"}

        # Standard input / textarea / [contenteditable='true']
        click_res = await self.click_uid(page, uid, snapshot)
        if not click_res.get("ok"):
            return click_res
        await asyncio.sleep(0.08)
        if clear_first:
            await page.keyboard.press("Control+a")
            await page.keyboard.press("Backspace")
        ok = await self._insert_paced_text(page, text, human_pace=human_pace, cancel_event=cancel_event)
        return {"ok": ok, "uid": uid, "method": click_res.get("method", "cdp_backend_node")}
