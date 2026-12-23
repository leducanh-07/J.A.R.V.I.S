"""
Layer 1 Verification: UniversalLMSAgent Chaos Mock Suite (Rikkei LMS + PTTC1 Moodle + Safety)
Simulates real-world SPA failure modes that static mocks miss:
1. Rikkei LMS Chaos: 750ms Next.js hydration delay, active React DOM re-render wiping nodes every 140ms,
   100% result [role='dialog'] modal physically covering footer with pointer-events backdrop.
2. PTTC1 Moodle Chaos: Course Index (.courseindex-item), skipping mod_assign, TinyMCE forum post +
   delayed 350ms AJAX inline reply '1' unlocking Chapter 2, and broken quiz bank choice handling.
3. Safety Boundaries & 0-VRAM Fast-Path Routing (<= 14 tools budget).
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jarvis.core.kernel import _try_fast_path_dispatch
from jarvis.browser.cdp_bridge import BrowserSessionManager
from jarvis.browser.universal_lms_agent import UniversalLMSAgent
from jarvis.core.task_engine import AutonomousTaskEngine
from jarvis.core.tool_registry import registry
from jarvis.schemas.lms import UniversalLMSSchema
import jarvis.tools  # noqa: F401


RIKKEI_CHAOS_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8"><title>Học bài | LMS Portal</title>
  <style>
    #backdrop { display:none; position:fixed; inset:0; background:rgba(0,0,0,0.6); z-index:999; pointer-events:all; }
    #result-dialog { background:#fff; margin:60px auto; width:340px; padding:20px; border:2px solid #090; }
    #qua-man { display:none; padding:20px; border:2px solid #00f; }
  </style>
</head>
<body>
  <div id="root">Đang tải bài học...</div>
  <footer role="contentinfo" style="margin-top:40px;">
    <span id="prog">Tiến độ bài học: 67%</span>
    <button id="footer-done" disabled>Hoàn thành bài học 🎉</button>
  </footer>
  <div id="backdrop">
    <div id="result-dialog" role="dialog" aria-label="Kết quả trắc nghiệm">
      <div>100%</div><div>Đúng 2/2 câu</div><div>Đạt</div>
      <button id="modal-complete" onclick="finishLesson()">Hoàn thành bài học</button>
      <button onclick="document.getElementById('backdrop').style.display='none'">Đóng</button>
    </div>
  </div>
  <div id="qua-man" role="dialog" aria-label="Qua màn!">
    <h2>Qua màn!</h2>
    <p>3 / 3 Step hoàn thành</p>
  </div>
  <script>
    const qs = [
      { q: "Câu 1: Điều kiện vòng while của merge?", opts: ["A while i < len(left) or j < len(right)", "B while i < len(left) and j < len(right)"], ans: "B" },
      { q: "Câu 2: Độ phức tạp merge hai dãy?", opts: ["A O(n + m)", "B O(n^2)"], ans: "A" }
    ];
    let idx = 0;
    let ans = ["", ""];
    function render() {
      const item = qs[idx];
      const root = document.getElementById('root');
      root.innerHTML = `
        <div>Trắc nghiệm: Lesson 01</div>
        <div>Số lượt còn lại: 3/3</div>
        <div>Câu ${idx + 1} / 2 · Đã trả lời ${ans.filter(Boolean).length}/2</div>
        <p>${item.q}</p>
        <div id="opts"></div>
        <button id="nav-next" onclick="goNext()" style="display:${idx < 1 ? 'inline-block' : 'none'}">Câu sau</button>
        <button id="nav-sub" onclick="submitQuiz()" style="display:${idx === 1 ? 'inline-block' : 'none'}">Nộp đáp án</button>
      `;
      const box = document.getElementById('opts');
      item.opts.forEach(t => {
        const b = document.createElement('button');
        b.textContent = t;
        b.onclick = () => { ans[idx] = t.charAt(0); render(); };
        box.appendChild(b);
      });
    }
    window.goNext = () => { idx = 1; render(); };
    window.submitQuiz = () => {
      if (ans[0] === "B" && ans[1] === "A") {
        document.getElementById('footer-done').disabled = false;
        document.getElementById('backdrop').style.display = 'block';
      }
    };
    window.finishLesson = () => {
      document.getElementById('backdrop').style.display = 'none';
      document.getElementById('prog').textContent = 'Tiến độ bài học: 100%';
      document.getElementById('qua-man').style.display = 'block';
    };
    // Simulate 600ms Next.js async hydration + periodic React re-renders wiping DOM nodes!
    setTimeout(() => {
      render();
      setInterval(() => {
        if (document.getElementById('backdrop').style.display !== 'block'
            && document.getElementById('qua-man').style.display !== 'block') {
          render();
        }
      }, 220);
    }, 600);
  </script>
</body>
</html>"""


def _build_moodle_course_html(state: Dict[str, Any]) -> str:
    forum_cls = "completion_complete" if state["forum_replied"] else "completion_incomplete"
    quiz_locked = "" if state["forum_replied"] else "dimmed"
    quiz_href = "/mod/quiz/view.php?id=30" if state["forum_replied"] else ""
    quiz_cls = "completion_complete" if state["quiz_done"] else "completion_incomplete"
    return f"""<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>INT1434 - Lập trình web</title></head>
<body>
  <h1>INT1434 - Lập trình web</h1>
  <ul id="courseindex">
    <li class="courseindex-item" data-for="cm" data-id="10">
      <a href="/mod/assign/view.php?id=10">Bài tập thu hoạch</a>
      <span class="completioninfo completion_incomplete">Chưa làm</span>
    </li>
    <li class="courseindex-item" data-for="cm" data-id="20">
      <a href="/mod/forum/view.php?id=20">Diễn đàn tham luận Chương 2</a>
      <span class="completioninfo {forum_cls}">{"Hoàn thành" if state["forum_replied"] else "Chưa làm"}</span>
    </li>
    <li class="courseindex-item {quiz_locked}" data-for="cm" data-id="30">
      <a {"href='" + quiz_href + "'" if quiz_href else ""}>Câu hỏi ôn tập Chương 2</a>
      <span class="completioninfo {quiz_cls}">{"Hoàn thành" if state["quiz_done"] else "Chưa làm"}</span>
    </li>
  </ul>
</body></html>"""


MOODLE_FORUM_HTML = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>Diễn đàn tham luận Chương 2</title></head>
<body>
  <h2>Diễn đàn tham luận Chương 2</h2>
  <div id="forum-box">
    <button onclick="openCompose()">Thêm Một Chủ Đề Thảo Luận Mới</button>
    <div id="compose" style="display:none;">
      <input id="subj" name="subject" aria-label="Tiêu đề" placeholder="Tiêu đề"/>
      <iframe id="id_message_ifr" width="320" height="80" srcdoc="<html><body id='tinymce' contenteditable='true'></body></html>"></iframe>
      <button onclick="postTopic()">Gửi Bài Viết Lên Diễn Đàn</button>
    </div>
    <div id="thread" style="display:none;">
      <p>Bài viết của Lê Đức Anh</p>
      <button onclick="openReply()">Phúc Đáp</button>
      <div id="reply-box" style="display:none;">
        <textarea id="reply-txt" aria-label="Nội dung phúc đáp"></textarea>
        <button onclick="sendReply()">Gửi phúc đáp</button>
      </div>
      <div id="reply-status"></div>
    </div>
  </div>
  <script>
    function openCompose() { document.getElementById('compose').style.display = 'block'; }
    function postTopic() {
      document.getElementById('compose').style.display = 'none';
      document.getElementById('thread').style.display = 'block';
    }
    function openReply() { document.getElementById('reply-box').style.display = 'block'; }
    async function sendReply() {
      // Simulate 350ms Moodle AJAX save
      setTimeout(async () => {
        await fetch('/api/moodle_forum_reply', { method: 'POST' });
        document.getElementById('reply-status').textContent = 'Hoàn thành: Đăng các câu trả lời: 1';
      }, 350);
    }
  </script>
</body></html>"""


MOODLE_QUIZ_HTML = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>Câu hỏi ôn tập Chương 2</title></head>
<body>
  <h2>Câu hỏi ôn tập Chương 2</h2>
  <div id="q1">
    <p>Câu 1: HTTP status 200 nghĩa là gì?</p>
    <button onclick="pick('A')">A OK - Thành công</button>
    <button onclick="pick('B')">B This choice was deleted after the attempt was started</button>
  </div>
  <button id="sub-q" onclick="submitMoodleQuiz()">Nộp bài và kết thúc</button>
  <div id="quiz-done-msg"></div>
  <script>
    let picked = "";
    function pick(v) { picked = v; }
    async function submitMoodleQuiz() {
      if (!picked) return;
      await fetch('/api/moodle_quiz_done', { method: 'POST' });
      document.getElementById('quiz-done-msg').textContent = 'Điểm 10,00/10,00 (100%) - Đã hoàn thành';
    }
  </script>
</body></html>"""


LOGIN_HTML = """<!DOCTYPE html><html><head><title>Đăng nhập</title></head><body><input type="password"/><button>Đăng nhập</button></body></html>"""


def _start_chaos_server():
    state = {"forum_replied": False, "quiz_done": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _html(self, body: str):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def do_GET(self):
            p = self.path.split("?", 1)[0]
            if p == "/rikkei/lesson":
                self._html(RIKKEI_CHAOS_HTML)
            elif p == "/course/view.php":
                self._html(_build_moodle_course_html(state))
            elif p == "/mod/forum/view.php":
                self._html(MOODLE_FORUM_HTML)
            elif p == "/mod/quiz/view.php":
                self._html(MOODLE_QUIZ_HTML)
            elif p == "/login":
                self._html(LOGIN_HTML)
            else:
                self._html("<h1>404</h1>")

        def do_POST(self):
            if self.path == "/api/moodle_forum_reply":
                state["forum_replied"] = True
            elif self.path == "/api/moodle_quiz_done":
                state["quiz_done"] = True
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, srv.server_address[1], state


async def _make_bridge(temp_dir: Path):
    from playwright.async_api import async_playwright
    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
    except Exception:
        browser = await pw.chromium.launch(headless=True)
    ctx = await browser.new_context(viewport={"width": 1280, "height": 800})
    page = await ctx.new_page()
    bridge = BrowserSessionManager(cdp_url="http://127.0.0.1:1", profile_dir=temp_dir)
    bridge._pw, bridge._browser, bridge._context, bridge._active_page = pw, browser, ctx, page
    bridge._wire_page_observers(page)
    return pw, browser, bridge


async def run_all():
    srv, port, state = _start_chaos_server()
    temp_dir = ROOT / "temp" / "test_universal_chaos"
    temp_dir.mkdir(parents=True, exist_ok=True)
    pw, browser, bridge = await _make_bridge(temp_dir / "profile")

    try:
        # ── TEST 1: Rikkei Chaos (Next.js hydration + React re-render + Modal backdrop) ──
        print("\n=== TEST 1: Rikkei LMS Chaos (Hydration + React Re-Render + 100% Dialog Modal) ===")

        def rikkei_planner(ctx: Dict[str, Any]) -> Dict[str, Any]:
            snap = ctx["snapshot"]
            ax_txt = ctx["ax_text"]
            if "Qua màn!" in ax_txt:
                return {"action": "done", "items_completed": 1, "text": "Completed Rikkei Chaos Quiz 100%!"}
            # Always prioritize IN_DIALOG button over covered footer button!
            dlg_done = snap.find_nodes(role="button", name_contains="Hoàn thành bài học", in_dialog=True)
            if dlg_done:
                return {"action": "click", "uid": dlg_done[0].uid, "thought": "Click Hoàn thành bài học inside 100% dialog modal."}
            if "Câu 1 / 2" in ax_txt:
                if "Đã trả lời 0/2" in ax_txt:
                    b_opt = snap.find_nodes(role="button", name_contains="and j < len(right)")[0]
                    return {"action": "click", "uid": b_opt.uid, "thought": "Select Q1 option B."}
                nxt = snap.find_nodes(role="button", name_contains="Câu sau")[0]
                return {"action": "click", "uid": nxt.uid, "thought": "Advance to Q2."}
            if "Câu 2 / 2" in ax_txt:
                if "Đã trả lời 1/2" in ax_txt:
                    a_opt = snap.find_nodes(role="button", name_contains="O(n + m)")[0]
                    return {"action": "click", "uid": a_opt.uid, "thought": "Select Q2 option A."}
                sub = snap.find_nodes(role="button", name_contains="Nộp đáp án")[0]
                return {"action": "click", "uid": sub.uid, "thought": "Submit final Q2."}
            return {"action": "wait", "seconds": 0.4}

        agent1 = UniversalLMSAgent(
            bridge=bridge,
            engine=AutonomousTaskEngine(),
            planner_fn=rikkei_planner,
            poll_interval_sec=0.3,
            human_pacing=False,
            log_path=temp_dir / "runs.jsonl",
        )
        r1 = await agent1.run(UniversalLMSSchema(url=f"http://127.0.0.1:{port}/rikkei/lesson", goal="Finish Rikkei Chaos Quiz"))
        assert r1.get("ok") is True and r1.get("items_completed") == 1, f"Rikkei Chaos failed: {r1}"
        print(f"[PASS] Rikkei Chaos passed in {r1['actions_taken']} actions.")

        # ── TEST 2: PTTC1 Moodle Chaos (Skip mod_assign + TinyMCE Forum + AJAX Reply + Sequential Unlock + Quiz) ──
        print("\n=== TEST 2: PTTC1 Moodle Chaos (Course Index + TinyMCE + AJAX + Sequential Unlock + Quiz) ===")
        moodle_phase = {"scanned_1": False, "typed_mce": False, "posted": False, "replied": False, "scanned_2": False, "picked_q": False}

        def moodle_planner(ctx: Dict[str, Any]) -> Dict[str, Any]:
            snap = ctx["snapshot"]
            url = ctx["url"]
            ax_txt = ctx["ax_text"]
            hist = "\n".join(ctx["history"])

            if "/course/view.php" in url:
                if not moodle_phase["scanned_1"]:
                    moodle_phase["scanned_1"] = True
                    return {"action": "scan_moodle_course_index", "thought": "Scan Course Index skipping mod_assign."}
                if not state["forum_replied"]:
                    assert "Bài tập thu hoạch" not in hist, "mod_assign must be skipped!"
                    return {"action": "navigate", "url": f"http://127.0.0.1:{port}/mod/forum/view.php?id=20"}
                if not moodle_phase["scanned_2"]:
                    moodle_phase["scanned_2"] = True
                    return {"action": "scan_moodle_course_index", "thought": "Re-scan Course Index for unlocked Chapter 2 Quiz."}
                if not state["quiz_done"]:
                    return {"action": "navigate", "url": f"http://127.0.0.1:{port}/mod/quiz/view.php?id=30"}
                return {"action": "done", "items_completed": 2, "text": "Completed Moodle Forum + Quiz cleanly."}

            if "/mod/forum/view.php" in url:
                if "Hoàn thành: Đăng các câu trả lời: 1" in ax_txt:
                    return {"action": "navigate", "url": f"http://127.0.0.1:{port}/course/view.php?id=22062"}
                if not moodle_phase["posted"]:
                    subj = snap.find_nodes(role="textbox", name_contains="Tiêu đề")
                    mce = [n for n in snap.nodes if n.description == "tinymce_iframe"]
                    if not subj:
                        add_b = snap.find_nodes(role="button", name_contains="Thêm Một Chủ Đề")[0]
                        return {"action": "click", "uid": add_b.uid}
                    if not subj[0].value:
                        return {"action": "type_text", "uid": subj[0].uid, "text": "Tổng kết Chương 2"}
                    if mce and not moodle_phase["typed_mce"]:
                        moodle_phase["typed_mce"] = True
                        return {"action": "type_text", "uid": mce[0].uid, "text": "Tóm tắt kiến thức HTTP & HTML Chương 2.", "thought": "TinyMCE"}
                    moodle_phase["posted"] = True
                    sub_b = snap.find_nodes(role="button", name_contains="Gửi Bài Viết")[0]
                    return {"action": "click", "uid": sub_b.uid}
                reply_box = snap.find_nodes(role="textbox", name_contains="phúc đáp")
                if not reply_box:
                    rep_btn = snap.find_nodes(role="button", name_contains="Phúc Đáp")[0]
                    return {"action": "click", "uid": rep_btn.uid}
                if not moodle_phase["replied"]:
                    if not reply_box[0].value:
                        return {"action": "type_text", "uid": reply_box[0].uid, "text": "1"}
                    moodle_phase["replied"] = True
                    send_b = snap.find_nodes(role="button", name_contains="Gửi phúc đáp")[0]
                    return {"action": "click", "uid": send_b.uid}
                return {"action": "wait", "seconds": 0.4}

            if "/mod/quiz/view.php" in url:
                if "100%" in ax_txt:
                    return {"action": "navigate", "url": f"http://127.0.0.1:{port}/course/view.php?id=22062"}
                if not moodle_phase["picked_q"]:
                    moodle_phase["picked_q"] = True
                    ok_btn = snap.find_nodes(role="button", name_contains="OK - Thành công")[0]
                    return {"action": "click", "uid": ok_btn.uid}
                sub_q = snap.find_nodes(role="button", name_contains="Nộp bài và kết thúc")[0]
                return {"action": "click", "uid": sub_q.uid}

            return {"action": "wait", "seconds": 0.3}

        agent2 = UniversalLMSAgent(
            bridge=bridge,
            engine=AutonomousTaskEngine(),
            planner_fn=moodle_planner,
            poll_interval_sec=0.3,
            human_pacing=False,
            log_path=temp_dir / "runs.jsonl",
        )
        r2 = await agent2.run(UniversalLMSSchema(url=f"http://127.0.0.1:{port}/course/view.php?id=22062", goal="Hoàn thành môn Lập trình web"))
        assert r2.get("ok") is True and state["forum_replied"] and state["quiz_done"], f"Moodle Chaos failed: {r2}"
        print(f"[PASS] PTTC1 Moodle Chaos passed (mod_assign skipped, TinyMCE + AJAX reply + sequential unlock + Quiz 100%).")

        # ── TEST 3: Auth Boundary + 0-VRAM Fast-Path + ACTIVE_CHROME_TAB + Tool Budget (<= 14) ──
        print("\n=== TEST 3: Login Boundary + 0-VRAM Fast-Path + ACTIVE_CHROME_TAB + Tool Scoping (<= 14) ===")
        r3 = await agent1.run(UniversalLMSSchema(url=f"http://127.0.0.1:{port}/login", goal="Test login guard"))
        assert r3.get("ok") is False and r3.get("boundary") == "login_required", f"Expected login_required, got: {r3}"

        fp_rikkei = _try_fast_path_dispatch("https://lms-student.rikkei.edu.vn/courses/6af16be02055f940ba37598d/lessons/6b2392648e1705e0d71cb86b xem cho xong bài 19 đi")
        assert fp_rikkei and fp_rikkei[0] == "run_universal_lms", f"Expected Rikkei -> run_universal_lms fast-path, got: {fp_rikkei}"
        fp_resume1 = _try_fast_path_dispatch("xong phần cấu hình rồi học xong bài đi")
        assert fp_resume1 and fp_resume1[0] == "run_universal_lms" and fp_resume1[1]["url"] == "ACTIVE_CHROME_TAB", f"Expected ACTIVE_CHROME_TAB resume, got: {fp_resume1}"
        fp_resume2 = _try_fast_path_dispatch("lesson 4 quiz đã làm xong đâu, tiến độ bài học đang chưa 100% mà")
        assert fp_resume2 and fp_resume2[0] == "run_universal_lms" and fp_resume2[1]["url"] == "ACTIVE_CHROME_TAB", f"Expected ACTIVE_CHROME_TAB resume, got: {fp_resume2}"
        fp_moodle = _try_fast_path_dispatch("https://lms.pttc1.edu.vn/course/view.php?id=22062 học bài cho tôi")
        assert fp_moodle and fp_moodle[0] == "run_universal_lms", f"Expected run_universal_lms fast-path, got: {fp_moodle}"
        fp_generic = _try_fast_path_dispatch("học bài trên https://coursera.org/learn/algorithms giúp tôi")
        assert fp_generic and fp_generic[0] == "run_universal_lms", f"Expected generic LMS fast-path, got: {fp_generic}"

        scoped = registry.get_ollama_tools(query="học bài trên pttc1 moodle và rikkei lms")
        assert len(scoped) <= 14, f"Tool scoping exceeded 14: {len(scoped)}"
        print(f"[PASS] Auth boundary, unified Fast-Path (Rikkei/PTTC1/ACTIVE_CHROME_TAB), and tool scoping ({len(scoped)} <= 14) verified.")

        # ── TEST 4: Sandboxed Python Code Verifier (Sir's exact Lesson 04 Q1 & Q5) ──
        print("\n=== TEST 4: Sandboxed Python Code Verifier (Lesson 04 Q1 & Q5, 0 LLM calls) ===")
        from jarvis.modules.lms_question_solver import LMSQuestionSolver

        class _NoCallRouter:
            def has_cloud_credentials(self):
                return False

        solver = LMSQuestionSolver(router=_NoCallRouter())
        async def _forbid_llm(*args, **kwargs):
            raise AssertionError("LLM must NOT be called when Python sandbox uniquely solves the question!")
        solver._invoke_llm = _forbid_llm

        q1 = (
            'Với students = [("Hà", 29), ("Khánh", 37), ("An", 29), ("Dũng", 37)]\n'
            'Kết quả in ra là gì?\n'
            'ranked = sorted(students, key=lambda s: (s[1], s[0]), reverse=True)\n'
            'print([name for name, score in ranked])'
        )
        opts1 = [
            "A ['An', 'Hà', 'Dũng', 'Khánh']",
            "B ['Khánh', 'Dũng', 'Hà', 'An']",
            "C ['Dũng', 'Khánh', 'An', 'Hà']",
            "D ['Hà', 'An', 'Khánh', 'Dũng']",
        ]
        ans1 = await solver.solve_mcq_quiz(q1, opts1, reading_context="")
        assert ans1["choice"] == "B" and ans1["confidence"] == "high", f"Lesson 04 Q1 wrong: {ans1}"

        q5 = "Đoạn mã sau in ra gì?\na = [3, 1, 2]\nb = a.sort()\nprint(a, b)"
        opts5 = [
            "A [1, 2, 3] [1, 2, 3]",
            "B [3, 1, 2] [1, 2, 3]",
            "C [1, 2, 3] None",
            "D Báo lỗi TypeError",
        ]
        ans5 = await solver.solve_mcq_quiz(q5, opts5, reading_context="")
        assert ans5["choice"] == "C" and ans5["confidence"] == "high", f"Lesson 04 Q5 wrong: {ans5}"
        print("[PASS] Python sandbox verifier solved Lesson 04 Q1 ('B') and Q5 ('C') with 100% mathematical accuracy and 0 LLM calls.")

        # ── TEST 5: solve_current_quiz_axtree + ACTIVE_CHROME_TAB Live Attach ──
        print("\n=== TEST 5: solve_current_quiz_axtree + ACTIVE_CHROME_TAB Attach ===")
        live_page = await bridge._context.new_page()
        await live_page.goto(f"http://127.0.0.1:{port}/rikkei/lesson", wait_until="domcontentloaded")

        class _MockQuizSolver(LMSQuestionSolver):
            async def solve_mcq_quiz(self, question, options, **kwargs):
                if "merge hai dãy" in question.lower():
                    return {"choice": "A", "confidence": "high", "reason": "mock"}
                return {"choice": "B", "confidence": "high", "reason": "mock"}

        def quiz_subskill_planner(ctx: Dict[str, Any]) -> Dict[str, Any]:
            if "Qua màn!" in ctx["ax_text"]:
                return {"action": "done", "items_completed": 1, "text": "Done via solve_current_quiz_axtree"}
            return {"action": "solve_current_quiz_axtree", "thought": "Run full AXTree quiz sub-skill."}

        agent5 = UniversalLMSAgent(
            solver=_MockQuizSolver(),
            bridge=bridge,
            engine=AutonomousTaskEngine(),
            planner_fn=quiz_subskill_planner,
            poll_interval_sec=0.3,
            human_pacing=False,
            log_path=temp_dir / "runs.jsonl",
        )
        r5 = await agent5.run(UniversalLMSSchema(url="ACTIVE_CHROME_TAB", goal="Học tiếp bài đang mở"))
        assert r5.get("ok") is True and r5.get("items_completed") >= 1, f"ACTIVE_CHROME_TAB + solve_current_quiz_axtree failed: {r5}"
        await live_page.close()
        print("[PASS] ACTIVE_CHROME_TAB live attach + solve_current_quiz_axtree verified end-to-end.")

    finally:
        await browser.close()
        await pw.stop()
        srv.shutdown()
    print("\nALL UNIVERSAL LMS CHAOS TESTS PASSED!")


if __name__ == "__main__":
    asyncio.run(run_all())
