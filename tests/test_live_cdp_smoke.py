"""
Layer 3 Verification: 5-Second Read-Only Live Chrome CDP AXTree Smoke Test
Connects to an active JARVIS Chrome session (http://127.0.0.1:9229) without clicking or
mutating any live LMS page, and prints the compact Accessibility Tree snapshot for any open
Rikkei LMS or PTTC1 Moodle tab so we can verify real-world perception immediately.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jarvis.browser.axtree_engine import CDPAXTreeEngine


async def main() -> int:
    from playwright.async_api import async_playwright

    ax = CDPAXTreeEngine()
    async with async_playwright() as p:
        try:
            browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9229", timeout=3000)
        except Exception as e:
            print(f"[SKIP] Chrome CDP 127.0.0.1:9229 not running ({type(e).__name__}). Start JARVIS Chrome to run live smoke.")
            return 0

        lms_tabs = []
        for ctx in browser.contexts:
            for pg in ctx.pages:
                if any(dom in (pg.url or "").lower() for dom in ("rikkei.edu.vn", "pttc1.edu.vn")):
                    lms_tabs.append(pg)

        if not lms_tabs:
            print("[SKIP] Connected to Chrome 9229, but no Rikkei/PTTC1 tab is currently open.")
            return 0

        for pg in lms_tabs:
            snap = await ax.take_ax_snapshot(pg, max_nodes=80, include_iframes=True)
            print("=" * 72)
            print(snap.to_compact_text(max_chars=2400))
            print("=" * 72)
            assert snap.url and snap.interactive_count >= 1, "Expected live LMS tab to expose interactive AXTree nodes!"
            await ax.detach(pg)
    print("\nLIVE CDP AXTREE SMOKE TEST PASSED (READ-ONLY)!")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
