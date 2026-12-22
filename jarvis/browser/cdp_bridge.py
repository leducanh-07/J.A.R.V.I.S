"""
J.A.R.V.I.S. 2.0 Live Chrome CDP & Playwright Session Manager
Connects cleanly to Sir's active Chrome via CDP (http://127.0.0.1:9222) or launches
a dedicated persistent Workspace profile, indexes compact DOM/AX elements for local LLM
reasoning, executes deterministic action batches, and observes real HTTP responses.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import socket
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx

logger = logging.getLogger("jarvis.browser.cdp")

DEFAULT_CDP_URL = "http://127.0.0.1:9229"
CHROME_PROFILE_DIR = Path("data/chrome_profile")


def _find_free_local_port(start: int = 9229, end: int = 9259) -> int:
    """Finds an unbound localhost TCP port so JARVIS Chrome never collides with port 9222."""
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def _find_native_chrome_exe() -> Optional[str]:
    """Locates the installed native Google Chrome binary on Windows without Playwright automation flags."""
    candidates = [
        Path(os.getenv("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.getenv("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.getenv("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return shutil.which("chrome") or shutil.which("google-chrome")

_DOM_INDEX_JS = r"""
(maxItems) => {
    const bodyText = (document.body?.innerText || "").toLowerCase();
    const urlLow = location.href.toLowerCase();

    // 1. Detect security / auth boundaries (never attempt bypass; ignore hidden 0x0 background recaptcha badges)
    const isVisibleEl = (el, minSize = 1) => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        if (r.width < minSize || r.height < minSize || r.bottom <= 0 || r.right <= 0) return false;
        let cur = el;
        while (cur && cur !== document.body) {
            const st = window.getComputedStyle(cur);
            if (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity) === 0) {
                return false;
            }
            cur = cur.parentElement;
        }
        return true;
    };
    const captchaEls = Array.from(
        document.querySelectorAll('iframe[src*="recaptcha"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], .cf-turnstile')
    );
    const hasCaptcha = Boolean(
        captchaEls.some(el => isVisibleEl(el, 30))
        || bodyText.includes("verify you are human")
    );
    const pwEls = Array.from(document.querySelectorAll('input[type="password"]:not([disabled])'));
    const hasPasswordInput = pwEls.some(el => isVisibleEl(el, 4));
    const authState = hasCaptcha
        ? "captcha_blocked"
        : (hasPasswordInput || urlLow.includes("/login") || urlLow.includes("/signin"))
            ? "login_required"
            : "authenticated";

    // 2. Detect UI framework patterns
    let framework = "standard";
    if (document.querySelector(".react-flow__pane, .react-flow__node")) {
        framework = "react_flow";
    } else if (document.querySelector("me-tpc, map-container")) {
        framework = "mind_elixir";
    } else {
        const canvases = Array.from(document.querySelectorAll("canvas"));
        if (canvases.some(c => {
            const r = c.getBoundingClientRect();
            return r.width > window.innerWidth * 0.45 && r.height > window.innerHeight * 0.45;
        })) {
            framework = "canvas_app";
        }
    }

    // 3. Index visible interactive elements cleanly
    const selector = [
        "button",
        "a[href]",
        "input:not([type='hidden'])",
        "textarea",
        "select",
        "[role='button']",
        "[role='textbox']",
        "[role='tab']",
        "[role='menuitem']",
        "[contenteditable='true']",
        ".react-flow__node"
    ].join(",");

    const rawNodes = Array.from(document.querySelectorAll(selector));
    const elements = [];
    let idx = 1;

    for (const el of rawNodes) {
        if (elements.length >= maxItems) break;
        const rect = el.getBoundingClientRect();
        if (rect.width < 4 || rect.height < 4) continue;
        const style = window.getComputedStyle(el);
        if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") continue;

        const ref = `e${idx++}`;
        el.setAttribute("data-jarvis-ref", ref);

        const tag = el.tagName.toLowerCase();
        const role = el.getAttribute("role") || (el.classList.contains("react-flow__node") ? "flow-node" : tag);
        const text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 80);
        const aria = (el.getAttribute("aria-label") || el.getAttribute("title") || "").trim().slice(0, 60);
        const placeholder = (el.getAttribute("placeholder") || "").trim().slice(0, 50);
        const value = (tag === "input" || tag === "textarea" || tag === "select")
            ? String(el.value || "").slice(0, 50)
            : "";

        elements.push({
            ref,
            tag,
            role,
            text,
            aria,
            placeholder,
            value,
            rect: [Math.round(rect.x), Math.round(rect.y), Math.round(rect.width), Math.round(rect.height)]
        });
    }

    return {
        url: location.href,
        title: document.title || "",
        auth_state: authState,
        ui_framework: framework,
        elements
    };
}
"""


class BrowserSessionManager:
    """Thread/async-safe lifecycle manager for Chromium/Chrome Playwright CDP sessions."""

    def __init__(self, cdp_url: str = DEFAULT_CDP_URL, profile_dir: Path = CHROME_PROFILE_DIR):
        self.cdp_url = cdp_url
        self.profile_dir = profile_dir
        self._lock = asyncio.Lock()
        self._pw = None
        self._browser = None
        self._context = None
        self._active_page = None
        self._task_pages: Dict[str, Any] = {}
        self._recent_network: List[Dict[str, Any]] = []
        self._attached_page_ids: set[int] = set()

    def has_active_page(self) -> bool:
        return self._active_page is not None and not self._active_page.is_closed()

    async def acquire_task_page(self, task_id: str, url_hint: str = "", steal_focus: bool = False) -> Any:
        """
        Leases an isolated Chrome tab for a concurrent background task so multiple tasks run
        without overwriting each other's active page or hijacking Sir's foreground window.
        """
        existing = self._task_pages.get(task_id)
        if existing is not None and not existing.is_closed():
            if steal_focus:
                await existing.bring_to_front()
            return existing

        page = await self.ensure_page(url_hint=url_hint, launch_if_missing=True)
        # If another live task already owns this page, spawn a dedicated isolated tab
        in_use = any(tid != task_id and p is page and not p.is_closed() for tid, p in self._task_pages.items())
        if in_use and self._context is not None:
            page = await self._context.new_page()
            self._wire_page_observers(page)
            if url_hint and url_hint.startswith(("http://", "https://")):
                await page.goto(url_hint, wait_until="domcontentloaded", timeout=20000)

        self._task_pages[task_id] = page
        if steal_focus:
            await page.bring_to_front()
        return page

    async def release_task_page(self, task_id: str, close_tab: bool = False) -> None:
        """Releases a task's page lease after completion."""
        page = self._task_pages.pop(task_id, None)
        if close_tab and page is not None and not page.is_closed():
            try:
                await page.close()
            except Exception:
                pass

    async def is_cdp_available(self, cdp_url: Optional[str] = None) -> bool:
        target = (cdp_url or self.cdp_url).rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=0.6) as client:
                resp = await client.get(f"{target}/json/version")
                return resp.status_code == 200
        except Exception:
            return False

    def _wire_page_observers(self, page: Any) -> None:
        pid = id(page)
        if pid in self._attached_page_ids:
            return
        self._attached_page_ids.add(pid)

        def _on_response(resp):
            try:
                req = resp.request
                if req.method in ("POST", "PUT", "PATCH", "DELETE") or resp.status >= 400:
                    self._recent_network.append({
                        "method": req.method,
                        "status": resp.status,
                        "url": resp.url[:140],
                    })
                    if len(self._recent_network) > 30:
                        self._recent_network = self._recent_network[-30:]
            except Exception:
                pass

        page.on("response", _on_response)

    async def _launch_native_chrome_cdp(self, timeout_sec: float = 10.0) -> bool:
        """
        Launches genuine native chrome.exe with --remote-debugging-port on a guaranteed-free port
        and persistent --user-data-dir (no Playwright --enable-automation flag, so Google OAuth / SSO works).
        """
        parsed = urllib.parse.urlparse(self.cdp_url)
        preferred_port = parsed.port or 9229
        # Check whether preferred_port is free; if occupied (e.g. another Chrome on 9222 returning 404), pick a free port
        port = preferred_port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                port = _find_free_local_port(start=9229, end=9259)

        self.cdp_url = f"http://127.0.0.1:{port}"
        profile_abs = str(self.profile_dir.resolve())

        launched = False
        try:
            from jarvis.bridge.win_sidecar import sidecar
            if sidecar.is_alive():
                launched = bool(sidecar.launch_chrome_cdp(profile_dir=profile_abs, port=port))
        except Exception:
            pass

        if not launched:
            chrome_exe = _find_native_chrome_exe()
            if not chrome_exe:
                return False
            try:
                flags = 0
                if hasattr(subprocess, "DETACHED_PROCESS"):
                    flags |= subprocess.DETACHED_PROCESS
                if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
                    flags |= subprocess.CREATE_NEW_PROCESS_GROUP
                subprocess.Popen(
                    [
                        chrome_exe,
                        f"--remote-debugging-port={port}",
                        f"--user-data-dir={profile_abs}",
                        "--no-first-run",
                        "--no-default-browser-check",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
                launched = True
            except Exception as e:
                logger.warning(f"Native Chrome CDP launch failed: {e}")
                return False

        if not launched:
            return False

        deadline = time.monotonic() + max(1.0, timeout_sec)
        while time.monotonic() < deadline:
            if await self.is_cdp_available(self.cdp_url):
                return True
            await asyncio.sleep(0.35)
        return await self.is_cdp_available(self.cdp_url)

    async def ensure_page(self, url_hint: str = "", launch_if_missing: bool = True) -> Any:
        """Attaches to live Chrome via CDP or launches persistent workspace browser; matches tab if url_hint given."""
        async with self._lock:
            from playwright.async_api import async_playwright

            if self._pw is None:
                self._pw = await async_playwright().start()

            need_reconnect = (
                self._context is None
                or (self._browser is not None and not self._browser.is_connected())
            )
            if need_reconnect:
                if await self.is_cdp_available():
                    logger.info(f"🔌 Attaching to active Chrome via CDP at {self.cdp_url}")
                    self._browser = await self._pw.chromium.connect_over_cdp(self.cdp_url)
                    self._context = self._browser.contexts[0] if self._browser.contexts else await self._browser.new_context()
                elif launch_if_missing:
                    self.profile_dir.mkdir(parents=True, exist_ok=True)
                    logger.info(f"🚀 Launching native JARVIS Chrome Workspace at '{self.profile_dir}'")
                    if await self._launch_native_chrome_cdp():
                        logger.info(f"🔌 Connected to native Chrome via CDP at {self.cdp_url}")
                        self._browser = await self._pw.chromium.connect_over_cdp(self.cdp_url)
                        self._context = self._browser.contexts[0] if self._browser.contexts else await self._browser.new_context()
                    else:
                        logger.info("Native Chrome CDP unavailable; falling back to Playwright persistent context.")
                        try:
                            self._context = await self._pw.chromium.launch_persistent_context(
                                user_data_dir=str(self.profile_dir.resolve()),
                                channel="chrome",
                                headless=False,
                                args=[f"--remote-debugging-port=9222", "--no-first-run"],
                            )
                        except Exception:
                            # Fallback to Chromium/headless shell if Chrome channel unavailable in test env
                            self._context = await self._pw.chromium.launch_persistent_context(
                                user_data_dir=str(self.profile_dir.resolve()),
                                headless=False,
                            )
                        self._browser = self._context.browser
                else:
                    raise RuntimeError("Chrome CDP port 9222 is offline and auto-launch is disabled.")

            pages = [p for p in self._context.pages if not p.is_closed()]
            if not pages:
                page = await self._context.new_page()
            elif url_hint:
                hint_low = url_hint.lower().strip()
                matched = None
                for p in pages:
                    try:
                        title = (await p.title()).lower()
                        if hint_low in p.url.lower() or hint_low in title:
                            matched = p
                            break
                    except Exception:
                        continue
                page = matched or pages[-1]
            else:
                page = self._active_page if self.has_active_page() else pages[-1]

            self._active_page = page
            self._wire_page_observers(page)
            return page

    async def inspect_tab(
        self,
        url_hint: str = "",
        limit: int = 80,
        launch_if_missing: bool = True,
        steal_focus: bool = False,
        task_id: str = "",
    ) -> Dict[str, Any]:
        """Returns compact interactive DOM snapshot and auth/framework state for a Chrome tab."""
        try:
            if task_id:
                page = await self.acquire_task_page(task_id=task_id, url_hint=url_hint, steal_focus=steal_focus)
            else:
                page = await self.ensure_page(url_hint=url_hint, launch_if_missing=launch_if_missing)
                if steal_focus:
                    await page.bring_to_front()
            data = await page.evaluate(_DOM_INDEX_JS, limit)
            data["connected"] = True
            data["recent_network"] = self._recent_network[-8:]
            return data
        except Exception as e:
            logger.warning(f"Browser inspect failed: {e}")
            return {"connected": False, "error": str(e)}

    def _resolve_locator(self, page: Any, target: str):
        """Resolves element refs ('e12'), CSS/XPath selectors, or semantic text labels to a Playwright locator."""
        t = (target or "").strip()
        if not t:
            return None
        if t.startswith("e") and t[1:].isdigit():
            return page.locator(f'[data-jarvis-ref="{t}"]').first
        if t.startswith(("#", ".", "[", "//", "css=", "xpath=")):
            return page.locator(t).first
        # Semantic fallback: aria-label / placeholder / visible button/link/text
        return page.locator(
            f'button:has-text("{t}"), [role="button"]:has-text("{t}"), a:has-text("{t}"), '
            f'[aria-label*="{t}" i], [placeholder*="{t}" i]'
        ).first.or_(page.get_by_text(t, exact=False).first)

    async def perform_action(
        self,
        action: str,
        target: str = "",
        text: str = "",
        url_hint: str = "",
        wait_ms: int = 250,
        steal_focus: bool = False,
        task_id: str = "",
    ) -> Dict[str, Any]:
        """Executes a single semantic browser action on a leased/active tab and returns metadata."""
        if task_id:
            page = await self.acquire_task_page(task_id=task_id, url_hint=url_hint, steal_focus=steal_focus)
        else:
            page = await self.ensure_page(url_hint=url_hint)
            if steal_focus:
                await page.bring_to_front()
        net_start = len(self._recent_network)

        if action == "navigate":
            url = target if target.startswith(("http://", "https://")) else f"https://{target}"
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        elif action == "click":
            loc = self._resolve_locator(page, target)
            if loc is None:
                raise ValueError("Click action requires a target element ref, text, or selector.")
            await loc.click(timeout=6000)
        elif action == "hover":
            loc = self._resolve_locator(page, target)
            if loc is None:
                raise ValueError("Hover action requires a target.")
            await loc.hover(timeout=6000)
        elif action == "fill":
            if target:
                loc = self._resolve_locator(page, target)
                await loc.fill(text, timeout=6000)
            else:
                await page.keyboard.insert_text(text)
        elif action == "type":
            if target:
                loc = self._resolve_locator(page, target)
                await loc.click(timeout=6000)
            await page.keyboard.type(text, delay=10)
        elif action == "press":
            if target:
                loc = self._resolve_locator(page, target)
                await loc.press(text or target, timeout=6000)
            else:
                await page.keyboard.press(text or target)
        elif action == "select":
            loc = self._resolve_locator(page, target)
            await loc.select_option(text, timeout=6000)
        elif action == "scroll":
            delta = -500 if (text or target).lower() == "up" else 500
            await page.mouse.wheel(0, delta)
        elif action == "upload_file":
            file_path = str(Path(text).resolve())
            if target:
                loc = self._resolve_locator(page, target)
                await loc.set_input_files(file_path, timeout=6000)
            else:
                await page.locator('input[type="file"]').first.set_input_files(file_path, timeout=6000)
        elif action == "wait_for":
            if target:
                loc = self._resolve_locator(page, target)
                await loc.wait_for(state="visible", timeout=max(1000, wait_ms))
            else:
                await page.wait_for_timeout(max(100, wait_ms))
        else:
            raise ValueError(f"Unsupported browser action: {action}")

        if wait_ms > 0 and action != "wait_for":
            await page.wait_for_timeout(min(wait_ms, 2000))

        return {
            "ok": True,
            "action": action,
            "url": page.url,
            "title": await page.title(),
            "network_events": self._recent_network[net_start:],
        }

    async def execute_batch(
        self,
        steps: List[Dict[str, Any]],
        url_hint: str = "",
        save_trigger_text: str = "",
        stop_on_error: bool = True,
        cancel_event: Optional[asyncio.Event] = None,
        on_progress: Optional[Callable[[int, int, str], Any]] = None,
    ) -> Dict[str, Any]:
        """Executes an ordered sequence of DOM actions with kill-switch safety and network verification."""
        total = len(steps)
        completed = 0
        errors: List[str] = []
        net_start = len(self._recent_network)

        for idx, step in enumerate(steps, 1):
            if cancel_event is not None and cancel_event.is_set():
                return {
                    "ok": False,
                    "cancelled": True,
                    "completed": completed,
                    "total": total,
                    "errors": ["Workflow cancelled via kill-switch."],
                }
            act = str(step.get("action", "")).lower()
            target = str(step.get("target", ""))
            val = str(step.get("value", ""))
            delay_ms = int(step.get("delay_ms", 60))
            try:
                if act == "wait":
                    await self.perform_action("wait_for", target="", url_hint=url_hint, wait_ms=max(50, delay_ms))
                else:
                    await self.perform_action(act, target=target, text=val, url_hint=url_hint, wait_ms=delay_ms)
                completed += 1
                if on_progress and (idx % 5 == 0 or idx == total):
                    maybe = on_progress(idx, total, f"{act}:{target or val[:20]}")
                    if asyncio.iscoroutine(maybe):
                        await maybe
            except Exception as err:
                msg = f"Step {idx} ({act} {target}): {err}"
                errors.append(msg)
                logger.warning(msg)
                if stop_on_error:
                    return {
                        "ok": False,
                        "completed": completed,
                        "total": total,
                        "errors": errors,
                    }

        save_events: List[Dict[str, Any]] = []
        if save_trigger_text:
            res = await self.perform_action("click", target=save_trigger_text, url_hint=url_hint, wait_ms=900)
            save_events = res.get("network_events", [])

        return {
            "ok": len(errors) == 0,
            "completed": completed,
            "total": total,
            "errors": errors,
            "network_events": self._recent_network[net_start:],
            "save_events": save_events,
        }

    async def close(self) -> None:
        async with self._lock:
            try:
                if self._context is not None and self._browser is None:
                    await self._context.close()
                elif self._browser is not None:
                    await self._browser.close()
            except Exception:
                pass
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
            self._pw = None
            self._browser = None
            self._context = None
            self._active_page = None
            self._attached_page_ids.clear()


browser_bridge = BrowserSessionManager()
