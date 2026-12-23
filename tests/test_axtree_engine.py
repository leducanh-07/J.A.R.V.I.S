"""
Layer 2 Verification: CDPAXTreeEngine (Chrome DevTools Accessibility.getFullAXTree)
Verifies:
1. Reading aria-label/title when innerText is numeric ("1" -> button "Câu 1").
2. Automatic stale-node self-recovery when React destroys & recreates DOM nodes after snapshot.
3. Typing into both [contenteditable="true"] and TinyMCE iframe editors.
4. wait_for_stable_state() waiting cleanly through a Next.js async hydration spinner.
"""
from __future__ import annotations

import asyncio
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jarvis.browser.axtree_engine import CDPAXTreeEngine

TEST_HTML = """<!DOCTYPE html>
<html lang="vi">
<head><meta charset="utf-8"><title>AXTree Chaos Unit Page</title></head>
<body>
  <div id="app">Đang tải...</div>
  <div id="click-log"></div>
  <div id="editor-log"></div>
  <iframe id="id_message_ifr" width="320" height="90" srcdoc="<html><body id='tinymce' contenteditable='true'></body></html>"></iframe>
  <script>
    window.mountRealUI = function() {
      document.getElementById('app').innerHTML = `
        <div id="nav-bar">
          <button aria-label="Câu 1" title="Câu 1" onclick="recordClick('Q1')">1</button>
          <button aria-label="Câu 2" title="Câu 2" onclick="recordClick('Q2')">2</button>
        </div>
        <div id="react-box">
          <button onclick="recordClick('OPT_B')">B LIFO (Vào sau ra trước)</button>
        </div>
        <div id="rich-ed" contenteditable="true" role="textbox" aria-label="Ô trả lời tự luận"
             style="min-height:40px; border:1px solid #333;"
             oninput="document.getElementById('editor-log').textContent = this.innerText"></div>
      `;
    };
    window.recordClick = function(val) {
      document.getElementById('click-log').textContent = val;
    };
    window.forceReactRerender = function() {
      // Destroy and recreate DOM nodes completely so old backendDOMNodeIds become stale!
      const box = document.getElementById('react-box');
      box.innerHTML = '';
      const freshBtn = document.createElement('button');
      freshBtn.textContent = 'B LIFO (Vào sau ra trước)';
      freshBtn.onclick = () => recordClick('OPT_B_RERENDERED');
      box.appendChild(freshBtn);
    };
    // Simulate Next.js 700ms async hydration delay
    setTimeout(() => window.mountRealUI(), 700);
  </script>
</body>
</html>"""


def _start_server():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(TEST_HTML.encode("utf-8"))

    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, srv.server_address[1]


async def run_tests():
    from playwright.async_api import async_playwright

    srv, port = _start_server()
    pw = await async_playwright().start()
    try:
        try:
            browser = await pw.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(viewport={"width": 1280, "height": 800})
        page = await ctx.new_page()
        ax = CDPAXTreeEngine()

        await page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")

        # 1. Wait for async Next.js hydration spinner (700ms) -> real UI
        snap = await ax.wait_for_stable_state(page, timeout_sec=5.0)
        q1_nodes = snap.find_nodes(role="button", name_contains="Câu 1")
        assert len(q1_nodes) >= 1, f"Expected AXTree to see aria-label='Câu 1', got:\n{snap.to_compact_text()}"
        print(f"[PASS] Hydration wait + aria-label AXTree detection verified: {q1_nodes[0].format_line()}")

        # 2. Stale-node self-recovery after React destroys & recreates button DOM
        opt_b = snap.find_nodes(role="button", name_contains="LIFO")[0]
        await page.evaluate("() => window.forceReactRerender()")
        click_res = await ax.click_uid(page, opt_b.uid, snap)
        assert click_res.get("ok") is True, f"Expected self-healing click to succeed, got: {click_res}"
        clicked = await page.locator("#click-log").inner_text()
        assert clicked == "OPT_B_RERENDERED", f"Expected OPT_B_RERENDERED, got: {clicked}"
        print(f"[PASS] Stale-node React re-render self-recovery verified ({click_res})")

        # 3. Type into [contenteditable='true'] and TinyMCE iframe
        snap2 = await ax.take_ax_snapshot(page, include_iframes=True)
        ed_nodes = snap2.find_nodes(role="textbox", name_contains="Ô trả lời")
        assert ed_nodes, f"Expected contenteditable textbox in AXTree:\n{snap2.to_compact_text()}"
        t_res = await ax.type_uid(page, ed_nodes[0].uid, "Stack là cấu trúc LIFO với O(1).", snap2, human_pace=False)
        assert t_res.get("ok") is True
        ed_val = await page.locator("#editor-log").inner_text()
        assert "LIFO" in ed_val, f"Expected typed text in contenteditable, got: {ed_val}"

        mce_nodes = [n for n in snap2.nodes if n.description == "tinymce_iframe"]
        assert mce_nodes, "Expected TinyMCE iframe to be exposed as textbox uid"
        m_res = await ax.type_uid(page, mce_nodes[0].uid, "Tóm tắt chương 2 Java cơ bản.", snap2, human_pace=False)
        assert m_res.get("ok") is True
        mce_txt = await page.frame_locator("iframe#id_message_ifr").locator("body#tinymce").inner_text()
        assert "Java" in mce_txt, f"Expected text in TinyMCE iframe, got: {mce_txt}"
        print("[PASS] Contenteditable and TinyMCE iframe typing verified.")

        await ax.detach(page)
        await browser.close()
    finally:
        await pw.stop()
        srv.shutdown()
    print("\nALL AXTREE ENGINE TESTS PASSED!")


if __name__ == "__main__":
    asyncio.run(run_tests())
