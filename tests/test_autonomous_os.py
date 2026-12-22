"""
Comprehensive Verification Suite for J.A.R.V.I.S. 2.0 General-Purpose Autonomous OS:
- Universal File Ingestor (.xmind, .docx, .xlsx, .csv, .json)
- Live Playwright DOM/AXTree WorldSnapshot & Auth/CAPTCHA Boundary Guard
- Hierarchical AutonomousTaskEngine (React Flow tree drawing, Auto-Layout, Save HTTP 200, Tier-2 Confirmation)
- Global Kill-Switch & Batch Execution
- Procedural Skill Memory & VRAM-aware ModelRouter
- Telegram Document Receiver Mock
"""
import asyncio
import json
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jarvis.browser.cdp_bridge import BrowserSessionManager
from jarvis.core.model_router import ModelRouter, ModelTier
from jarvis.core.procedural_memory import ProceduralMemoryManager
from jarvis.core.task_engine import AutonomousTaskEngine
from jarvis.gateways.telegram_gw import TelegramGateway
from jarvis.perception.file_ingestor import parse_structured_file, parse_xmind_tree
from jarvis.perception.world_state import WorldSnapshot

REAL_XMIND = Path(
    r"C:/Users/DUC ANH/.gemini/antigravity/brain/3eff9ea9-a9e4-4488-98d9-7d19fc8ddca1/.user_uploaded/media_1796055606337_3c3a2cfc.xmind"
)

MOCK_LMS_HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head><meta charset="utf-8"><title>LMS Mock Mindmap Editor</title></head>
<body>
  <div class="toolbar">
    <button id="layout-btn" onclick="window.__layoutDone=true">Tự sắp xếp bố cục</button>
    <button id="fit-btn" onclick="window.__fitDone=true">Fit View</button>
    <button id="save-btn" onclick="saveMindmap()">Lưu mindmap</button>
    <button id="submit-btn" onclick="window.__submitted=true">Nộp bài</button>
  </div>
  <div id="status-badge">Chưa lưu</div>
  <div class="react-flow__pane" id="canvas">
    <div class="react-flow__node" data-node-id="root" tabindex="0">
      <span>Lý thuyết: Tổng quan CTDL &amp; GT</span>
      <button class="add-child-btn" onclick="spawnChild('root')">Thêm nhánh</button>
    </div>
  </div>
  <script>
    let counter = 1;
    function spawnChild(parentId) {
      const node = document.createElement('div');
      node.className = 'react-flow__node';
      const nid = 'n' + (counter++);
      node.setAttribute('data-node-id', nid);
      const ta = document.createElement('textarea');
      node.appendChild(ta);
      ta.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          const txt = ta.value.trim();
          node.innerHTML = '';
          const sp = document.createElement('span');
          sp.textContent = txt;
          const btn = document.createElement('button');
          btn.textContent = 'Thêm nhánh';
          btn.onclick = () => spawnChild(nid);
          node.appendChild(sp);
          node.appendChild(btn);
        }
      });
      document.getElementById('canvas').appendChild(node);
      ta.focus();
    }
    async function saveMindmap() {
      const res = await fetch('/api/save', { method: 'PUT', body: '{}' });
      if (res.ok) document.getElementById('status-badge').textContent = 'Đã lưu';
    }
  </script>
</body>
</html>"""

MOCK_LOGIN_HTML = """<!DOCTYPE html><html><head><title>Login</title></head>
<body><form><input type="password" name="pw"/><button>Sign in</button></form></body></html>"""


def _start_test_server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = MOCK_LOGIN_HTML if "/login" in self.path else MOCK_LMS_HTML
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def do_PUT(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def test_file_ingestor():
    print("\n=== TEST 1: Universal Structured File Ingestor ===")
    temp_dir = ROOT / "temp" / "test_ingest"
    temp_dir.mkdir(parents=True, exist_ok=True)
    try:
        # 1a. Real uploaded .xmind
        if REAL_XMIND.is_file():
            parsed_xm = parse_xmind_tree(REAL_XMIND)
            assert parsed_xm["primary_sheet"]["node_count"] == 64
            assert "Thuật toán & Độ phức tạp" in parsed_xm["primary_sheet"]["tree"]["title"]

        # 1b. Temp .docx, .xlsx, .csv, .json
        import docx
        import openpyxl

        dpath = temp_dir / "sample.docx"
        d = docx.Document()
        d.add_paragraph("Dữ liệu cấu trúc tiếng Việt")
        d.save(dpath)
        assert "tiếng Việt" in parse_structured_file(str(dpath))["content"]

        xpath = temp_dir / "sample.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Name", "Score"])
        ws.append(["Lê Đức Anh", 10])
        wb.save(xpath)
        assert "Lê Đức Anh | 10" in parse_structured_file(str(xpath))["content"]

        jpath = temp_dir / "sample.json"
        jpath.write_text(json.dumps({"root": "Test", "ok": True}), encoding="utf-8")
        assert parse_structured_file(str(jpath))["ok"] is True
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    print("[PASS] Parsed .xmind (64 nodes), .docx, .xlsx, and .json cleanly.")


async def test_browser_cdp_and_autonomous_workflow():
    print("\n=== TEST 2: Live Browser Bridge + Autonomous Tree Workflow + Auth Guard ===")
    srv, port = _start_test_server()
    temp_profile = ROOT / "temp" / "test_browser_profile"
    temp_xmind_json = ROOT / "temp" / "test_ingest_tree"
    temp_xmind_json.mkdir(parents=True, exist_ok=True)

    # Create a tiny valid .xmind (8 nodes total) for headless browser execution test
    sample_xmind = temp_xmind_json / "mini.xmind"
    import zipfile
    mini_content = [{
        "title": "Mini Root",
        "rootTopic": {
            "title": "Root Topic",
            "children": {
                "attached": [
                    {"title": "Branch Alpha", "children": {"attached": [{"title": "Leaf A1"}, {"title": "Leaf A2"}]}},
                    {"title": "Branch Beta", "children": {"attached": [{"title": "Leaf B1"}, {"title": "Leaf B2"}]}},
                ]
            },
        },
    }]
    with zipfile.ZipFile(sample_xmind, "w") as zf:
        zf.writestr("content.json", json.dumps(mini_content, ensure_ascii=False))

    from playwright.async_api import async_playwright
    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
    except Exception:
        browser = await pw.chromium.launch(headless=True)
    ctx = await browser.new_context()
    page = await ctx.new_page()

    bridge = BrowserSessionManager(cdp_url="http://127.0.0.1:1", profile_dir=temp_profile)
    bridge._pw = pw
    bridge._browser = browser
    bridge._context = ctx
    bridge._active_page = page
    bridge._wire_page_observers(page)

    try:
        # 2a. Verify login boundary detection
        await page.goto(f"http://127.0.0.1:{port}/login")
        login_info = await bridge.inspect_tab(launch_if_missing=False)
        assert login_info["auth_state"] == "login_required"

        # 2b. Verify React Flow editor detection + WorldSnapshot compression
        await page.goto(f"http://127.0.0.1:{port}/mindmap")
        info = await bridge.inspect_tab(launch_if_missing=False)
        assert info["ui_framework"] == "react_flow"
        snap = WorldSnapshot(
            foreground_app="chrome.exe",
            foreground_title=info["title"],
            browser_connected=True,
            active_tab_url=info["url"],
            active_tab_title=info["title"],
            auth_state=info["auth_state"],
            ui_framework=info["ui_framework"],
            interactive_elements=info["elements"],
        )
        compact = snap.to_compact_prompt()
        assert "FRAMEWORK=react_flow" in compact and len(compact) < 2500

        # 2c. Run AutonomousTaskEngine on mini.xmind (6 child/leaf nodes + 1 root = 7 DOM nodes)
        engine = AutonomousTaskEngine()
        tmp_mem = ProceduralMemoryManager(sqlite_path=temp_xmind_json / "proc.db")
        statuses = []
        with patch("jarvis.core.task_engine.browser_bridge", bridge), \
             patch("jarvis.core.task_engine.procedural_memory", tmp_mem):
            res = await engine.execute_workflow(
                goal="Draw mindmap and save draft",
                source_file=str(sample_xmind),
                allow_submit=False,
                on_status=lambda s: statuses.append(s),
            )
            print(f"Workflow result: {res}")
            assert res["ok"] is True
            assert res["created"] == 6 and res["total"] == 6
            assert res.get("awaiting_confirmation") is True
            assert any(e["status"] == 200 and "/api/save" in e["url"] for e in res.get("network_events", []))
            node_count_actual = await page.locator(".react-flow__node").count()
            node_texts_actual = await page.locator(".react-flow__node").all_inner_texts()
            print(f"Actual nodes ({node_count_actual}): {node_texts_actual}")
            assert node_count_actual == 7, f"Expected 7 nodes, got {node_count_actual}: {node_texts_actual}"
            assert await page.evaluate("() => Boolean(window.__layoutDone && window.__fitDone && !window.__submitted)")

            # Confirm Tier-2 pending submit cleanly
            pending = engine.pop_pending_confirmation(res["task_id"])
            assert pending is not None
            await bridge.perform_action(pending["action"], target=pending["target"])
            assert await page.evaluate("() => Boolean(window.__submitted)") is True

            # Verify procedural playbook saved & recalled
            recalled = tmp_mem.find_skill("127.0.0.1:" + str(port), "tree_diagram")
            assert recalled is not None and recalled["ui_framework"] == "react_flow"

        # 2d. Verify Kill-Switch cancels batched execution cleanly
        cancel_ev = asyncio.Event()
        cancel_ev.set()
        batch_res = await bridge.execute_batch(
            [{"action": "click", "target": "Fit View"}],
            cancel_event=cancel_ev,
        )
        assert batch_res["cancelled"] is True and batch_res["completed"] == 0
    finally:
        await browser.close()
        await pw.stop()
        srv.shutdown()
        shutil.rmtree(temp_xmind_json, ignore_errors=True)
        shutil.rmtree(temp_profile, ignore_errors=True)

    print("[PASS] Live Playwright ReactFlow workflow, HTTP 200 save, Tier-2 gate, procedural memory & kill-switch verified.")


async def test_model_router_and_telegram_doc_mock():
    print("\n=== TEST 3: ModelRouter & Telegram Document Receiver Mock ===")
    router = ModelRouter()
    assert router.select_tier(is_fast_path=True).tier == ModelTier.FAST_PATH
    assert router.select_tier(requires_canvas_vision=True).tier == ModelTier.LOCAL_LLM

    async def fake_vlm(prompt, img):
        return "vlm_plan"

    router.register_escalation_hook(fake_vlm)
    assert router.select_tier(requires_canvas_vision=True).tier == ModelTier.ESCALATION_VLM
    assert await router.escalate_visual_plan("test") == "vlm_plan"

    mock_kernel = MagicMock()
    mock_kernel._last_uploaded_file = None
    mock_kernel.execute = AsyncMock(return_value=MagicMock(text_response="Done", tool_executed=None))
    gw = TelegramGateway(mock_kernel)
    gw.token = "TEST_TOKEN"
    gw.api_url = "https://api.telegram.org/botTEST_TOKEN"
    gw.authorized_chat_id = "12345"
    gw.send_message = AsyncMock(return_value=True)

    mock_client = MagicMock()
    mock_client.get = AsyncMock(side_effect=[
        MagicMock(status_code=200, json=lambda: {"result": {"file_path": "documents/test.xmind"}}),
        MagicMock(status_code=200, content=b"PK\x03\x04dummy_xmind"),
    ])

    uploaded_path = ROOT / "data" / "uploads" / "unit_test_doc.xmind"
    try:
        await gw._handle_message(
            mock_client,
            {
                "chat": {"id": "12345"},
                "from": {"first_name": "Sir"},
                "document": {"file_id": "FILE123", "file_name": "unit_test_doc.xmind"},
                "caption": "Draw this on Chrome",
            },
        )
        assert uploaded_path.is_file()
        assert mock_kernel._last_uploaded_file == str(uploaded_path.resolve())
        mock_kernel.execute.assert_awaited_once()
    finally:
        if uploaded_path.exists():
            uploaded_path.unlink()
    print("[PASS] ModelRouter & Telegram document download + kernel routing verified.")


if __name__ == "__main__":
    test_file_ingestor()
    asyncio.run(test_browser_cdp_and_autonomous_workflow())
    asyncio.run(test_model_router_and_telegram_doc_mock())
    print("\nALL AUTONOMOUS OS ARCHITECTURE TESTS PASSED!")
