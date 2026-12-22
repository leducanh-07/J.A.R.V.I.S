"""
100% Offline Verification Suite for Rikkei LMS E-Learning Runner & Question Solver:
- Local Python HTTPServer on 127.0.0.1 + headless Playwright Chromium
- NEVER connects to real lms-student.rikkei.edu.vn, external web, or real Telegram
- Runnable directly via: .\\venv\\Scripts\\python.exe tests\\test_rikkei_lms_runner.py

Tests:
1. test_1_happy_path_full_lesson
2. test_2_login_and_captcha_boundary_guard
3. test_3_quiz_last_attempt_guard_and_strict_audit
4. test_4_pause_resume_and_kill_switch
5. test_5_memory_scoping_and_solver_quality_loop
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import jarvis.tools  # noqa: F401  # import first so COM/pycaw initializes before pygame/playwright
from jarvis.browser.cdp_bridge import BrowserSessionManager
from jarvis.browser.rikkei_lms_runner import RikkeiLMSRunner, TeamMemory, WeeklyReviewer
from jarvis.core.model_router import ModelRouter
from jarvis.core.procedural_memory import ProceduralMemoryManager
from jarvis.core.task_engine import AutonomousTaskEngine
from jarvis.core.tool_registry import registry
from jarvis.modules.lms_question_solver import (
    ContextAndWebResearcher,
    LMSQuestionSolver,
    QualityAuditChecker,
)
from jarvis.schemas.lms import RikkeiELearningSchema


# ---------------------------------------------------------------------------
# Mock Local Rikkei LMS HTML/JS Templates (100% Offline on 127.0.0.1)
# ---------------------------------------------------------------------------

COURSES_HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head><meta charset="utf-8"><title>Rikkei LMS - Khóa học của tôi</title></head>
<body>
  <h1>Khóa học của tôi</h1>
  <div class="course-list">
    <a class="course-card" href="/courses/ctdl">
      <h2>[IT301A-KS25] Cấu trúc dữ liệu &amp; giải thuật</h2>
      <span>Tiến độ: 25%</span>
    </a>
    <a class="course-card" href="/courses/web">
      <h2>Lập trình Web Frontend</h2>
    </a>
  </div>
</body>
</html>"""

COURSE_DETAIL_HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head><meta charset="utf-8"><title>Cấu trúc dữ liệu &amp; giải thuật</title></head>
<body>
  <h1>[IT301A-KS25] Cấu trúc dữ liệu &amp; giải thuật</h1>
  <div class="session-block">
    <button id="session-10-btn" onclick="document.getElementById('session-10-body').style.display='block'">
      Buổi 10 - Ngăn xếp &amp; Hàng đợi (0/4)
    </button>
    <div id="session-10-body" style="display:none; margin-top:12px;">
      <section data-section="truoc-buoi-hoc">
        <h3>Trước buổi học</h3>
        <ul>
          <li><a href="/lessons/lesson-01">Lesson 01 - Ngăn xếp (Stack)</a></li>
          <li><a href="/lessons/lesson-02">Lesson 02 - Ứng dụng của Stack</a></li>
          <li><a href="/lessons/mindmap-10">Mindmap Buổi 10</a></li>
        </ul>
      </section>
      <section data-section="trong-buoi-hoc">
        <h3>Trong buổi học</h3>
        <ul><li><a href="/lessons/in-class-quiz">Quiz trên lớp</a></li></ul>
      </section>
      <section data-section="sau-buoi-hoc">
        <h3>Sau buổi học</h3>
        <ul><li><a href="/lessons/btvn-10">Bài tập về nhà (BTVN)</a></li></ul>
      </section>
    </div>
  </div>
</body>
</html>"""

YOUTUBE_EMBED_HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head><meta charset="utf-8"><title>Mock YouTube Player</title></head>
<body>
  <div id="player">
    <button id="play-btn" aria-label="Play video" onclick="startPlay()">Play video</button>
    <button id="settings-btn" aria-label="Playback Settings" onclick="openSettings()">Playback Settings</button>
    <div id="time-display">0:00 / 0:04</div>
    <div id="speed-display">1x</div>
    <div id="settings-dialog" role="dialog" style="display:none;">
      <button onclick="setSpeed(0.5, '0.5x')">0.5x</button>
      <button onclick="setSpeed(1.0, '1x')">1x</button>
      <button onclick="setSpeed(1.25, '1.25x')">1.25x</button>
      <button onclick="setSpeed(1.5, '1.5x')">1.5x</button>
      <button onclick="setSpeed(1.75, '1.75x')">1.75x</button>
      <button onclick="setSpeed(2.0, '2x')">2x</button>
      <button onclick="closeSettings()">Close</button>
    </div>
  </div>
  <script>
    const params = new URLSearchParams(location.search);
    const slowMode = params.get('slow') === '1';
    const noPopup = params.get('nopopup') === '1';
    let playing = false;
    let pausedForPopup = false;
    let popupShown = noPopup;
    let speed = 1.0;
    let currentTime = 0.0;
    const duration = slowMode ? 120.0 : (noPopup ? 0.25 : 1.2);

    function startPlay() {
      playing = true;
      pausedForPopup = false;
      window.parent.postMessage({ type: 'video_playing', speed }, '*');
    }
    function openSettings() {
      document.getElementById('settings-dialog').style.display = 'block';
    }
    function closeSettings() {
      document.getElementById('settings-dialog').style.display = 'none';
    }
    function setSpeed(val, label) {
      speed = val;
      document.getElementById('speed-display').textContent = label;
      closeSettings();
      window.parent.postMessage({ type: 'speed_changed', speed: label }, '*');
    }
    window.addEventListener('message', (ev) => {
      if (ev.data && ev.data.type === 'resume_video') {
        pausedForPopup = false;
        playing = true;
      }
    });

    setInterval(() => {
      if (!playing || pausedForPopup) return;
      currentTime += 0.15 * speed;
      document.getElementById('time-display').textContent =
        currentTime.toFixed(1) + 's / ' + duration.toFixed(1) + 's';
      window.parent.postMessage({ type: 'video_tick', currentTime, duration }, '*');
      if (!slowMode && !popupShown && currentTime >= 0.35) {
        popupShown = true;
        pausedForPopup = true;
        window.parent.postMessage({ type: 'show_popup' }, '*');
      }
      if (!slowMode && currentTime >= duration) {
        playing = false;
        window.parent.postMessage({ type: 'video_complete' }, '*');
      }
    }, 100);
  </script>
</body>
</html>"""


def _build_lesson_html(
    lesson_title: str = "Lesson 01 - Ngăn xếp (Stack)",
    initial_stage: str = "video",
    attempts_left: int = 3,
    slow_video: bool = False,
    fast_to_quiz: bool = False,
) -> str:
    qs = []
    if slow_video:
        qs.append("slow=1")
    if fast_to_quiz:
        qs.append("nopopup=1")
    iframe_src = "/youtube_embed?v=mock_stack" + (("&" + "&".join(qs)) if qs else "")
    reading_first_pass = "true" if fast_to_quiz else "false"
    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <title>{lesson_title}</title>
  <style>
    body {{ font-family: sans-serif; margin: 0; padding: 16px; }}
    .stage {{ display: none; }}
    .stage.active {{ display: block; }}
    #reading-scroll-box {{
      height: 360px;
      overflow-y: auto;
      border: 1px solid #ccc;
      padding: 12px;
    }}
    .filler-block {{ height: 220px; padding: 8px; border-bottom: 1px dashed #eee; }}
    [contenteditable="true"] {{
      min-height: 70px;
      border: 1px solid #444;
      padding: 8px;
      margin: 8px 0;
    }}
    #video-popup, #complete-modal {{
      display: none;
      border: 2px solid #222;
      background: #fff;
      padding: 16px;
      margin-top: 12px;
    }}
    .selected {{ background: #cce5ff; font-weight: bold; }}
  </style>
</head>
<body>
  <header>
    <h1>{lesson_title}</h1>
    <nav class="stage-tabs">
      <button id="tab-video" role="tab" onclick="switchStage('video')">Video</button>
      <button id="tab-reading" role="tab" onclick="switchStage('reading')">Bài đọc</button>
      <button id="tab-quiz" role="tab" onclick="switchStage('quiz')">Trắc nghiệm</button>
    </nav>
  </header>

  <!-- STAGE 1: VIDEO -->
  <section id="stage-video" class="stage">
    <p>Video không cho tua tới đoạn chưa xem — hãy xem lần lượt để hoàn thành bài học.</p>
    <iframe src="{iframe_src}" width="560" height="220"></iframe>
    <div id="video-status">Đang chờ phát video...</div>

    <div id="video-popup" role="dialog" aria-label="Câu hỏi giữa video">
      <div class="popup-question">Khi gọi pop() trên ngăn xếp rỗng thì chuyện gì xảy ra?</div>
      <div class="popup-options">
        <button class="popup-option" onclick="selectPopupOption(this, 'Trang chủ')">Trang chủ</button>
        <button class="popup-option" onclick="selectPopupOption(this, 'Khóa học')">Khóa học</button>
        <button class="popup-option" onclick="selectPopupOption(this, 'Báo lỗi vì ngăn xếp rỗng')">Báo lỗi vì ngăn xếp rỗng</button>
        <button class="popup-option" onclick="selectPopupOption(this, 'Thêm phần tử mới')">Thêm phần tử mới</button>
      </div>
      <div id="popup-feedback"></div>
      <button id="popup-submit" disabled onclick="submitPopup()">Nộp đáp án</button>
    </div>
  </section>

  <!-- STAGE 2: BAI DOC -->
  <section id="stage-reading" class="stage">
    <div id="reading-banner">Đã đọc 0% · đọc tới 90% bài để mở câu hỏi</div>
    <div id="reading-scroll-box" onscroll="onReadingScroll()">
      <h2>1. Khái niệm Ngăn xếp (Stack)</h2>
      <div class="filler-block">
        Ngăn xếp (Stack) là cấu trúc dữ liệu tuyến tính hoạt động theo nguyên lý LIFO (Last In First Out - vào sau ra trước).
        Các thao tác cơ bản gồm push(x), pop(), peek()/top() đều có độ phức tạp O(1).
      </div>
      <h2>2. Bảng 3.3 - So sánh độ phức tạp thao tác</h2>
      <div class="filler-block">
        <table>
          <tr><th>Thao tác</th><th>Độ phức tạp thời gian</th><th>Ghi chú</th></tr>
          <tr><td>push</td><td>O(1)</td><td>Thêm vào đỉnh ngăn xếp</td></tr>
          <tr><td>pop</td><td>O(1)</td><td>Lấy và xóa phần tử đỉnh; rỗng thì báo lỗi Underflow</td></tr>
          <tr><td>peek</td><td>O(1)</td><td>Xem phần tử đỉnh không xóa</td></tr>
        </table>
      </div>
      <h2>2.4 Mô phỏng ngăn xếp từng bước</h2>
      <div class="filler-block">
        <p>Thực hiện lần lượt: push(10), push(20), push(30), peek().</p>
        <button id="sim-check-btn" onclick="runSimulation()">Kiểm tra đáp án</button>
        <div id="sim-result"></div>
      </div>
      <h2>3. Ứng dụng thực tế của Stack</h2>
      <div class="filler-block">
        Stack được dùng trong lời gọi hàm (Call Stack), kiểm tra dấu ngoặc hợp lệ, hoàn tác (Undo/Redo), và duyệt DFS.
      </div>
      <div class="filler-block">
        Kết thúc bài đọc Ngăn xếp. Hãy kiểm tra phần câu hỏi bên dưới sau khi đọc đủ 90%.
      </div>
    </div>

    <div id="reading-qa" style="display:none; margin-top:16px; border:1px solid #090; padding:12px;">
      <h3>CÂU HỎI KIỂM TRA BÀI ĐỌC</h3>
      <button id="collapse-qa-btn" type="button">Thu gọn câu hỏi</button>
      <div id="reading-q-counter">Câu 1 / 3</div>
      <div id="reading-q-text"></div>
      <div id="reading-editor" contenteditable="true" role="textbox" oninput="onEditorInput()"></div>
      <div class="reading-nav">
        <button id="reading-prev-btn" onclick="prevReadingQ()">← Câu trước</button>
        <button id="reading-next-btn" onclick="nextReadingQ()">Câu tiếp →</button>
        <button id="reading-submit-btn" style="display:none;" disabled onclick="submitReading()">Nộp bài đọc</button>
      </div>
      <div id="reading-feedback"></div>
    </div>
  </section>

  <!-- STAGE 3: TRAC NGHIEM -->
  <section id="stage-quiz" class="stage">
    <div id="quiz-meta">
      <span id="attempts-left">Số lượt còn lại: {attempts_left}/3</span> |
      <span>09:50</span> |
      <span>Cần đạt tối thiểu 100% để hoàn thành bài kiểm tra</span>
    </div>
    <div id="quiz-progress">Câu 1 / 5 · Đã trả lời 0/5</div>
    <div id="quiz-jump-bar">
      <button class="quiz-jump" aria-label="Câu 1" title="Câu 1" onclick="gotoQuizQ(0)">1</button>
      <button class="quiz-jump" aria-label="Câu 2" title="Câu 2" onclick="gotoQuizQ(1)">2</button>
      <button class="quiz-jump" aria-label="Câu 3" title="Câu 3" onclick="gotoQuizQ(2)">3</button>
      <button class="quiz-jump" aria-label="Câu 4" title="Câu 4" onclick="gotoQuizQ(3)">4</button>
      <button class="quiz-jump" aria-label="Câu 5" title="Câu 5" onclick="gotoQuizQ(4)">5</button>
    </div>
    <div id="quiz-question-box">
      <p id="quiz-question-text" style="margin:10px 0; font-weight:bold;"></p>
      <pre id="quiz-code-block" style="display:none; background:#f5f5f5; padding:8px;"></pre>
      <div id="quiz-options"></div>
    </div>
    <div class="quiz-actions" style="margin-top:10px;">
      <button id="quiz-prev-btn" onclick="gotoQuizQ(Math.max(0, quizIdx - 1))">Câu trước</button>
      <button id="quiz-next-btn" onclick="gotoQuizQ(Math.min(4, quizIdx + 1))">Câu sau</button>
      <button id="quiz-submit-btn" style="display:none;" onclick="submitQuiz()">Nộp đáp án</button>
    </div>
    <div id="quiz-feedback" style="margin-top:10px;"></div>
  </section>

  <!-- QUIZ 100% RESULT DIALOG MODAL (matches real Rikkei LMS Step 288) -->
  <div id="quiz-result-modal" role="dialog" aria-label="Kết quả trắc nghiệm" style="display:none; border:2px solid #090; background:#fff; padding:16px; margin-top:12px;">
    <div>100%</div>
    <div>Đúng 5/5 câu</div>
    <div>Đạt</div>
    <button id="dialog-complete-lesson-btn" onclick="openCompleteModal()">Hoàn thành bài học</button>
    <button onclick="document.getElementById('quiz-result-modal').style.display='none'">Đóng</button>
  </div>

  <!-- COMPLETION MODAL -->
  <div id="complete-modal" role="dialog" aria-label="Qua màn!">
    <h2>Qua màn!</h2>
    <p>Bạn đã chinh phục {lesson_title}</p>
    <p>3 / 3 Step hoàn thành</p>
    <button onclick="location.href='/courses/ctdl'">Về bản đồ</button>
    <button id="next-lesson-btn" onclick="location.href='/lessons/lesson-02'">Bài tiếp theo →</button>
  </div>

  <!-- GLOBAL LESSON FOOTER -->
  <footer role="contentinfo" style="margin-top:20px; border-top:1px solid #999; padding-top:10px;">
    <span id="lesson-progress">Tiến độ bài học: 0%</span>
    <button id="advance-stage-btn" disabled onclick="advanceStage()">Hoàn thành chặng →</button>
    <button id="complete-lesson-btn" style="display:none;" disabled onclick="openCompleteModal()">Hoàn thành bài học 🎉</button>
  </footer>

  <script>
    let currentStage = "{initial_stage}";
    let videoDone = false;
    let readingDone = false;
    let quizDone = false;

    // --- Video Popup state ---
    let selectedPopupChoice = "";
    function selectPopupOption(btn, val) {{
      selectedPopupChoice = val;
      document.querySelectorAll('.popup-option').forEach(b => b.classList.remove('selected'));
      btn.classList.add('selected');
      document.getElementById('popup-submit').disabled = false;
    }}
    function submitPopup() {{
      const fb = document.getElementById('popup-feedback');
      if (selectedPopupChoice === 'Báo lỗi vì ngăn xếp rỗng') {{
        fb.textContent = 'Chính xác!';
        document.getElementById('video-popup').style.display = 'none';
        const ifr = document.querySelector('iframe');
        if (ifr && ifr.contentWindow) {{
          ifr.contentWindow.postMessage({{ type: 'resume_video' }}, '*');
        }}
      }} else {{
        fb.textContent = 'Chưa chính xác — hãy chọn lại đáp án khác.';
        selectedPopupChoice = '';
        document.querySelectorAll('.popup-option').forEach(b => b.classList.remove('selected'));
        document.getElementById('popup-submit').disabled = true;
      }}
    }}
    window.addEventListener('message', (ev) => {{
      if (!ev.data) return;
      if (ev.data.type === 'show_popup') {{
        document.getElementById('video-popup').style.display = 'block';
      }} else if (ev.data.type === 'video_tick') {{
        document.getElementById('video-status').textContent =
          'Đang phát: ' + ev.data.currentTime.toFixed(1) + 's / ' + ev.data.duration.toFixed(1) + 's';
      }} else if (ev.data.type === 'video_complete') {{
        videoDone = true;
        document.getElementById('video-status').textContent = 'Đã xem xong video!';
        document.getElementById('lesson-progress').textContent = 'Tiến độ bài học: 33%';
        document.getElementById('advance-stage-btn').disabled = false;
      }}
    }});

    // --- Reading Stage state ---
    const readingQuestions = [
      "Câu 1: Sau mô phỏng mục 2.4 (push 10, 20, 30), giá trị top bằng bao nhiêu và nguyên lý của Stack là gì?",
      "Câu 2: Độ phức tạp thời gian của push và pop trong Bảng 3.3 là bao nhiêu?",
      "Câu 3: Nêu ít nhất 2 ứng dụng thực tế của cấu trúc dữ liệu Ngăn xếp."
    ];
    let readingAnswers = ["", "", ""];
    let readingQIdx = 0;
    let readingSubmitCount = 0;
    let readingUnlocked = false;

    function runSimulation() {{
      document.getElementById('sim-result').textContent = 'Kết quả mô phỏng: top = 30, size = 3';
    }}
    function onReadingScroll() {{
      const box = document.getElementById('reading-scroll-box');
      const maxScroll = Math.max(1, box.scrollHeight - box.clientHeight);
      const pct = Math.min(100, Math.round((box.scrollTop / maxScroll) * 100));
      updateReadingPct(pct);
    }}
    window.addEventListener('scroll', () => {{
      if (currentStage !== 'reading') return;
      const docMax = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
      const pct = Math.min(100, Math.round((window.scrollY / docMax) * 100));
      if (pct > 0) updateReadingPct(pct);
    }});
    function updateReadingPct(pct) {{
      const banner = document.getElementById('reading-banner');
      if (pct >= 90) {{
        banner.textContent = 'Đã đọc ' + pct + '% · Đã mở khóa câu hỏi kiểm tra';
        if (!readingUnlocked) {{
          readingUnlocked = true;
          document.getElementById('reading-qa').style.display = 'block';
          renderReadingQ();
        }}
      }} else {{
        banner.textContent = 'Đã đọc ' + pct + '% · đọc tới 90% bài để mở câu hỏi';
      }}
    }}
    function renderReadingQ() {{
      document.getElementById('reading-q-counter').textContent = 'Câu ' + (readingQIdx + 1) + ' / 3';
      document.getElementById('reading-q-text').textContent = readingQuestions[readingQIdx];
      const ed = document.getElementById('reading-editor');
      ed.innerText = readingAnswers[readingQIdx] || '';
      document.getElementById('reading-next-btn').style.display = readingQIdx < 2 ? 'inline-block' : 'none';
      document.getElementById('reading-submit-btn').style.display = readingQIdx === 2 ? 'inline-block' : 'none';
      updateReadingSubmitEnabled();
    }}
    function onEditorInput() {{
      const ed = document.getElementById('reading-editor');
      readingAnswers[readingQIdx] = (ed.innerText || ed.textContent || '').trim();
      updateReadingSubmitEnabled();
    }}
    function updateReadingSubmitEnabled() {{
      const allFilled = readingAnswers.every(a => a.trim().length > 0);
      document.getElementById('reading-submit-btn').disabled = !allFilled;
    }}
    function prevReadingQ() {{
      onEditorInput();
      if (readingQIdx > 0) {{ readingQIdx--; renderReadingQ(); }}
    }}
    function nextReadingQ() {{
      onEditorInput();
      if (readingQIdx < 2) {{ readingQIdx++; renderReadingQ(); }}
    }}
    function submitReading() {{
      onEditorInput();
      readingSubmitCount++;
      const fb = document.getElementById('reading-feedback');
      if (readingSubmitCount === 1 && !{reading_first_pass}) {{
        fb.innerHTML =
          '<div>Điểm 60/100 — Chưa đạt</div>' +
          '<div>Nhận xét: Câu 1 thiếu dẫn chứng định lượng top = 30 từ mục mô phỏng 2.4.</div>' +
          '<div>Gợi ý đáp án: Nêu rõ kết quả mô phỏng top = 30, size = 3 và nguyên lý LIFO.</div>';
      }} else {{
        readingDone = true;
        fb.innerHTML =
          '<div>Điểm 95/100 — Đã đạt — không cần nộp lại</div>' +
          '<div>Đã nộp bài đọc! Bấm Hoàn thành chặng để tiếp tục nhé.</div>';
        document.getElementById('lesson-progress').textContent = 'Tiến độ bài học: 67%';
        document.getElementById('advance-stage-btn').disabled = false;
      }}
    }}

    // --- Quiz Stage state ---
    const quizData = [
      {{
        q: "Câu 1: Ngăn xếp (Stack) hoạt động theo nguyên lý nào?",
        opts: ["A FIFO", "B LIFO (Vào sau ra trước)", "C Truy cập ngẫu nhiên", "D Cây nhị phân"],
        ans: "B"
      }},
      {{
        q: "Câu 2: Độ phức tạp thời gian của thao tác push() trên Stack là?",
        opts: ["A O(1)", "B O(n)", "C O(log n)", "D O(n^2)"],
        ans: "A"
      }},
      {{
        q: "Câu 3: Thao tác xem phần tử đỉnh mà không xóa khỏi Stack gọi là gì?",
        opts: ["A pop", "B enqueue", "C peek", "D dequeue"],
        ans: "C"
      }},
      {{
        q: "Câu 4: Khi gọi pop() trên Stack rỗng sẽ xảy ra hiện tượng gì?",
        opts: ["A Stack Overflow", "B Trả về 0", "C Tự thêm phần tử", "D Stack Underflow"],
        ans: "D"
      }},
      {{
        q: "Câu 5: Ứng dụng nào sau đây sử dụng Stack?",
        opts: ["A Hàng đợi in ấn", "B Undo/Redo và Call Stack", "C Lập lịch Round-Robin", "D Bảng băm"],
        ans: "B"
      }}
    ];
    let quizIdx = 0;
    let quizAnswers = ["", "", "", "", ""];
    let quizAttemptsLeft = {attempts_left};

    function renderQuizQ() {{
      const item = quizData[quizIdx];
      document.getElementById('quiz-question-text').textContent = item.q;
      const codeEl = document.getElementById('quiz-code-block');
      if (quizIdx === 1) {{
        codeEl.style.display = 'block';
        codeEl.textContent = 's = ArrayStack()\\ns.push(10)';
      }} else {{
        codeEl.style.display = 'none';
        codeEl.textContent = '';
      }}
      const box = document.getElementById('quiz-options');
      box.innerHTML = '';
      item.opts.forEach(optText => {{
        const letter = optText.trim().charAt(0);
        const btn = document.createElement('button');
        btn.className = 'quiz-option' + (quizAnswers[quizIdx] === letter ? ' selected' : '');
        btn.textContent = optText;
        btn.onclick = () => {{
          quizAnswers[quizIdx] = letter;
          renderQuizQ();
        }};
        box.appendChild(btn);
      }});
      const answered = quizAnswers.filter(x => x).length;
      document.getElementById('quiz-progress').textContent =
        'Câu ' + (quizIdx + 1) + ' / 5 · Đã trả lời ' + answered + '/5';
      document.getElementById('quiz-prev-btn').disabled = (quizIdx === 0);
      document.getElementById('quiz-next-btn').style.display = quizIdx < 4 ? 'inline-block' : 'none';
      document.getElementById('quiz-submit-btn').style.display = quizIdx === 4 ? 'inline-block' : 'none';
    }}
    function gotoQuizQ(i) {{
      quizIdx = i;
      renderQuizQ();
    }}
    async function submitQuiz() {{
      await fetch('/api/quiz_submit', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ answers: quizAnswers }})
      }});
      let correct = 0;
      const wrongQs = [];
      quizData.forEach((item, idx) => {{
        if (quizAnswers[idx] === item.ans) correct++;
        else wrongQs.push('Câu ' + (idx + 1) + ': Sai (đã chọn ' + (quizAnswers[idx] || 'trống') + ')');
      }});
      const fb = document.getElementById('quiz-feedback');
      if (correct === 5) {{
        quizDone = true;
        fb.textContent = 'Đạt yêu cầu! Bấm Hoàn thành bài học để kết thúc nhé. (100% - 5/5)';
        document.getElementById('lesson-progress').textContent = 'Tiến độ bài học: 67%';
        const doneBtn = document.getElementById('complete-lesson-btn');
        doneBtn.style.display = 'inline-block';
        doneBtn.disabled = false;
        document.getElementById('quiz-result-modal').style.display = 'block';
      }} else {{
        quizAttemptsLeft = Math.max(0, quizAttemptsLeft - 1);
        document.getElementById('attempts-left').textContent = 'Số lượt còn lại: ' + quizAttemptsLeft + '/3';
        fb.textContent = 'Chưa đạt 100% (' + correct + '/5). ' + wrongQs.join('; ');
      }}
    }}

    // --- Stage Transitions (mimic React SPA unmounting inactive stages) ---
    function switchStage(stage) {{
      currentStage = stage;
      ['video', 'reading', 'quiz'].forEach(s => {{
        const el = document.getElementById('stage-' + s);
        if (!el) return;
        if (s === stage) {{
          el.classList.add('active');
        }} else {{
          el.classList.remove('active');
          if ((stage === 'reading' && s === 'video') || (stage === 'quiz' && s !== 'quiz')) {{
            el.remove();
          }}
        }}
      }});
      if (stage === 'quiz') {{
        renderQuizQ();
        document.getElementById('advance-stage-btn').style.display = 'none';
      }} else {{
        document.getElementById('advance-stage-btn').style.display = 'inline-block';
      }}
    }}
    function advanceStage() {{
      if (currentStage === 'video' && videoDone) {{
        document.getElementById('advance-stage-btn').disabled = true;
        switchStage('reading');
      }} else if (currentStage === 'reading' && readingDone) {{
        document.getElementById('advance-stage-btn').disabled = true;
        switchStage('quiz');
      }}
    }}
    function openCompleteModal() {{
      document.getElementById('quiz-result-modal').style.display = 'none';
      document.getElementById('lesson-progress').textContent = 'Tiến độ bài học: 100%';
      document.getElementById('complete-modal').style.display = 'block';
    }}

    switchStage(currentStage);
  </script>
</body>
</html>"""


LOGIN_HTML = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>Đăng nhập Rikkei LMS</title></head>
<body>
  <h1>Đăng nhập tài khoản</h1>
  <form>
    <input type="text" name="email" placeholder="Email"/>
    <input type="password" name="password" placeholder="Mật khẩu"/>
    <button type="submit">Đăng nhập</button>
  </form>
</body></html>"""

CAPTCHA_HTML = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>Security Check</title></head>
<body>
  <div class="cf-turnstile">Please verify you are human to continue.</div>
</body></html>"""


# ---------------------------------------------------------------------------
# Local Mock HTTP Server Helper
# ---------------------------------------------------------------------------

def _start_mock_lms_server():
    state = {"quiz_submits": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send_html(self, html: str, status: int = 200):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/courses"):
                self._send_html(COURSES_HTML)
            elif path == "/courses/ctdl":
                self._send_html(COURSE_DETAIL_HTML)
            elif path == "/youtube_embed":
                self._send_html(YOUTUBE_EMBED_HTML)
            elif path == "/lessons/lesson-01":
                self._send_html(_build_lesson_html("Lesson 01 - Ngăn xếp (Stack)", initial_stage="video", attempts_left=3))
            elif path == "/lessons/lesson-02":
                self._send_html(_build_lesson_html("Lesson 02 - Ứng dụng của Stack", initial_stage="video", attempts_left=3, fast_to_quiz=True))
            elif path == "/lessons/quiz-last-attempt":
                self._send_html(_build_lesson_html("Lesson 01 - Ngăn xếp (Stack)", initial_stage="video", attempts_left=1, fast_to_quiz=True))
            elif path == "/lessons/long-video":
                self._send_html(_build_lesson_html("Lesson 01 - Long Video", initial_stage="video", attempts_left=3, slow_video=True))
            elif path == "/login":
                self._send_html(LOGIN_HTML)
            elif path == "/captcha":
                self._send_html(CAPTCHA_HTML)
            else:
                self._send_html("<h1>Not Found</h1>", status=404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", errors="ignore") if length else "{}"
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"raw": raw}
            if self.path.startswith("/api/quiz_submit"):
                state["quiz_submits"].append(payload)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, port, state


async def _create_headless_bridge(temp_profile: Path):
    from playwright.async_api import async_playwright

    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
    except Exception:
        browser = await pw.chromium.launch(headless=True)
    ctx = await browser.new_context(viewport={"width": 1280, "height": 800})
    page = await ctx.new_page()

    bridge = BrowserSessionManager(cdp_url="http://127.0.0.1:1", profile_dir=temp_profile)
    bridge._pw = pw
    bridge._browser = browser
    bridge._context = ctx
    bridge._active_page = page
    bridge._wire_page_observers(page)
    return pw, browser, bridge


# ---------------------------------------------------------------------------
# Deterministic Mock Solver for Tests 1-4
# ---------------------------------------------------------------------------

class FakeLMSSolver:
    """Deterministic offline solver simulating retries, wrong_history, and strict_audit tracking."""

    def __init__(self, fail_first_popup: bool = True, fail_first_quiz_q3: bool = True):
        self.fail_first_popup = fail_first_popup
        self.fail_first_quiz_q3 = fail_first_quiz_q3
        self.popup_calls: List[Dict[str, Any]] = []
        self.reading_calls: List[Dict[str, Any]] = []
        self.mcq_calls: List[Dict[str, Any]] = []

    async def solve_video_popup(
        self,
        question: str,
        options: List[str],
        lesson_title: str,
        screenshot_bytes: Optional[bytes] = None,
        wrong_options: Optional[List[str]] = None,
    ) -> int:
        wrong = set(wrong_options or [])
        self.popup_calls.append({"question": question, "options": list(options), "wrong_options": list(wrong)})
        if self.fail_first_popup and not wrong:
            return 0  # Intentionally pick wrong "Trang chủ" on try 1
        for idx, opt in enumerate(options):
            if "ngăn xếp rỗng" in opt.lower() and opt not in wrong:
                return idx
        for idx, opt in enumerate(options):
            if opt not in wrong:
                return idx
        return 0

    async def solve_reading_open_ended(
        self,
        question: str,
        reading_context: str,
        feedback: Optional[str] = None,
        hint: Optional[str] = None,
    ) -> str:
        self.reading_calls.append({"question": question, "feedback": feedback, "hint": hint, "ctx_len": len(reading_context)})
        if feedback or hint:
            return (
                "Theo mục mô phỏng 2.4, kết quả là top = 30, size = 3; "
                "Stack hoạt động theo nguyên lý LIFO với push/pop O(1) theo Bảng 3.3."
            )
        return "Stack hoạt động theo nguyên lý LIFO và có độ phức tạp O(1) cho push/pop."

    async def solve_mcq_quiz(
        self,
        question: str,
        options: List[str],
        reading_context: str,
        wrong_history: Optional[List[str]] = None,
        strict_audit: bool = False,
    ) -> Dict[str, Any]:
        wrong = set(wrong_history or [])
        self.mcq_calls.append(
            {"question": question, "wrong_history": list(wrong), "strict_audit": strict_audit}
        )
        q_low = question.lower()
        if "nguyên lý" in q_low:
            choice = "B"
        elif "push()" in q_low:
            choice = "A"
        elif "không xóa" in q_low or "đỉnh" in q_low:
            # Fail Q3 on attempt 1 so runner updates wrong_history and passes 100% on attempt 2
            if self.fail_first_quiz_q3 and "A" not in wrong and len(wrong) == 0:
                choice = "A"
            else:
                choice = "C"
        elif "rỗng" in q_low:
            choice = "D"
        else:
            choice = "B"

        return {
            "choice": choice,
            "confidence": "high",
            "reason": "Grounded in Stack reading context",
            "used_web_search": bool(strict_audit),
            "quality_rounds": 1,
        }


# ---------------------------------------------------------------------------
# TEST 1: Happy Path Full Lesson
# ---------------------------------------------------------------------------

async def test_1_happy_path_full_lesson():
    print("\n=== TEST 1: Happy Path Full Lesson (Course -> Video -> Reading -> Quiz -> Next) ===")
    srv, port, state = _start_mock_lms_server()
    temp_dir = ROOT / "temp" / "test_rikkei_t1"
    temp_dir.mkdir(parents=True, exist_ok=True)
    mem_path = temp_dir / "rikkei_team_memory.md"
    log_path = temp_dir / "rikkei_lms_team_runs.jsonl"

    pw, browser, bridge = await _create_headless_bridge(temp_dir / "profile")
    try:
        solver = FakeLMSSolver(fail_first_popup=True, fail_first_quiz_q3=True)
        engine = AutonomousTaskEngine()
        runner = RikkeiLMSRunner(
            solver=solver,
            bridge=bridge,
            engine=engine,
            memory_path=mem_path,
            log_path=log_path,
            poll_interval_sec=0.35,
            base_url=f"http://127.0.0.1:{port}",
        )
        params = RikkeiELearningSchema(
            course_name="Cấu trúc dữ liệu",
            session_number=10,
            max_lessons=2,
            include_mindmap=False,
            playback_speed="2x",
            allow_auto_submit=True,
            stop_on_last_quiz_attempt=False,
        )
        res = await runner.run(params, task_id="rikkei_t1")
        print(f"Test 1 result: {res}")

        assert res.get("ok") is True, f"Expected ok=True, got: {res}"
        assert res.get("lessons_completed") == 2, f"Expected 2 lessons completed via 'Bài tiếp theo →', got {res}"
        assert "/lessons/lesson-02" in str(res.get("url", "")), f"Expected navigation to /lessons/lesson-02, got {res.get('url')}"
        assert len(solver.popup_calls) >= 2, f"Expected popup retry with wrong_options, got {solver.popup_calls}"
        assert any(c["wrong_options"] for c in solver.popup_calls), "Expected wrong_options on popup retry"
        assert any(c["feedback"] or c["hint"] for c in solver.reading_calls), "Expected reading retry with feedback/hint"
        assert len(state["quiz_submits"]) >= 2, f"Expected 2 quiz attempts, got {len(state['quiz_submits'])}"
        assert any(c["wrong_history"] for c in solver.mcq_calls), "Expected wrong_history on quiz retry"

        assert mem_path.is_file() and mem_path.read_text(encoding="utf-8").strip(), "TeamMemory file not updated"
        assert log_path.is_file(), "JSONL run log not created"
        log_lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(log_lines) >= 1, "Expected at least 1 JSONL run record"
    finally:
        await browser.close()
        await pw.stop()
        srv.shutdown()
        shutil.rmtree(temp_dir, ignore_errors=True)
    print("[PASS] Full lesson (navigation, 2x video + popup retry, 90% scroll reading + AI feedback retry, 100% quiz + modal, TeamMemory & JSONL) passed.")


# ---------------------------------------------------------------------------
# TEST 2: Login & CAPTCHA Boundary Guard
# ---------------------------------------------------------------------------

async def test_2_login_and_captcha_boundary_guard():
    print("\n=== TEST 2: Login & CAPTCHA Boundary Guard ===")
    srv, port, _ = _start_mock_lms_server()
    temp_dir = ROOT / "temp" / "test_rikkei_t2"
    temp_dir.mkdir(parents=True, exist_ok=True)
    pw, browser, bridge = await _create_headless_bridge(temp_dir / "profile")
    try:
        solver = FakeLMSSolver()
        engine = AutonomousTaskEngine()
        runner = RikkeiLMSRunner(
            solver=solver,
            bridge=bridge,
            engine=engine,
            memory_path=temp_dir / "mem.md",
            log_path=temp_dir / "runs.jsonl",
            poll_interval_sec=0.3,
            base_url=f"http://127.0.0.1:{port}",
        )

        res_login = await runner.run(
            RikkeiELearningSchema(lesson_url=f"http://127.0.0.1:{port}/login", max_lessons=1),
            task_id="rikkei_t2_login",
        )
        print(f"Login guard result: {res_login}")
        assert res_login.get("ok") is False
        assert res_login.get("boundary") == "login_required"

        res_captcha = await runner.run(
            RikkeiELearningSchema(lesson_url=f"http://127.0.0.1:{port}/captcha", max_lessons=1),
            task_id="rikkei_t2_captcha",
        )
        print(f"CAPTCHA guard result: {res_captcha}")
        assert res_captcha.get("ok") is False
        assert res_captcha.get("boundary") == "captcha_blocked"
    finally:
        await browser.close()
        await pw.stop()
        srv.shutdown()
        shutil.rmtree(temp_dir, ignore_errors=True)
    print("[PASS] Login and CAPTCHA boundaries halted cleanly without bypass.")


# ---------------------------------------------------------------------------
# TEST 3: Quiz Last-Attempt Guard & Strict Audit
# ---------------------------------------------------------------------------

async def test_3_quiz_last_attempt_guard_and_strict_audit():
    print("\n=== TEST 3: Quiz 1/3 Last-Attempt Guard & Full-Autonomy Strict Audit ===")
    srv, port, state = _start_mock_lms_server()
    temp_dir = ROOT / "temp" / "test_rikkei_t3"
    temp_dir.mkdir(parents=True, exist_ok=True)
    pw, browser, bridge = await _create_headless_bridge(temp_dir / "profile")
    try:
        engine = AutonomousTaskEngine()
        quiz_url = f"http://127.0.0.1:{port}/lessons/quiz-last-attempt"

        # 3a. stop_on_last_quiz_attempt=True -> stops before submitting
        solver_guard = FakeLMSSolver(fail_first_popup=False, fail_first_quiz_q3=False)
        runner_guard = RikkeiLMSRunner(
            solver=solver_guard,
            bridge=bridge,
            engine=engine,
            memory_path=temp_dir / "mem_a.md",
            log_path=temp_dir / "runs_a.jsonl",
            poll_interval_sec=0.3,
            base_url=f"http://127.0.0.1:{port}",
        )
        res_stop = await runner_guard.run(
            RikkeiELearningSchema(
                lesson_url=quiz_url,
                max_lessons=1,
                allow_auto_submit=True,
                stop_on_last_quiz_attempt=True,
            ),
            task_id="rikkei_t3_stop",
        )
        print(f"Last-attempt guard result: {res_stop}")
        assert res_stop.get("awaiting_confirmation") is True
        assert len(state["quiz_submits"]) == 0, "Quiz must NOT be submitted when stop_on_last_quiz_attempt=True"

        # 3b. Full-Autonomy default (stop_on_last_quiz_attempt=False, allow_auto_submit=True) -> strict_audit=True + submit
        solver_auto = FakeLMSSolver(fail_first_popup=False, fail_first_quiz_q3=False)
        runner_auto = RikkeiLMSRunner(
            solver=solver_auto,
            bridge=bridge,
            engine=engine,
            memory_path=temp_dir / "mem_b.md",
            log_path=temp_dir / "runs_b.jsonl",
            poll_interval_sec=0.3,
            base_url=f"http://127.0.0.1:{port}",
        )
        res_auto = await runner_auto.run(
            RikkeiELearningSchema(
                lesson_url=quiz_url,
                max_lessons=1,
                allow_auto_submit=True,
                stop_on_last_quiz_attempt=False,
            ),
            task_id="rikkei_t3_auto",
        )
        print(f"Full-autonomy strict_audit result: {res_auto}")
        assert res_auto.get("ok") is True
        assert len(solver_auto.mcq_calls) >= 5
        assert all(c["strict_audit"] is True for c in solver_auto.mcq_calls), (
            f"Expected strict_audit=True on all MCQ calls at 1/3 attempts: {solver_auto.mcq_calls}"
        )
        assert len(state["quiz_submits"]) >= 1, "Expected quiz submission in Full-Autonomy mode"
    finally:
        await browser.close()
        await pw.stop()
        srv.shutdown()
        shutil.rmtree(temp_dir, ignore_errors=True)
    print("[PASS] Quiz 1/3 stop guard and Full-Autonomy strict_audit verified.")


# ---------------------------------------------------------------------------
# TEST 4: Pause / Resume & Kill-Switch
# ---------------------------------------------------------------------------

async def test_4_pause_resume_and_kill_switch():
    print("\n=== TEST 4: Pause / Resume & Kill-Switch Mid-Video ===")
    srv, port, _ = _start_mock_lms_server()
    temp_dir = ROOT / "temp" / "test_rikkei_t4"
    temp_dir.mkdir(parents=True, exist_ok=True)
    pw, browser, bridge = await _create_headless_bridge(temp_dir / "profile")
    try:
        release_calls: List[str] = []
        orig_release = bridge.release_task_page

        async def tracked_release(task_id: str, close_tab: bool = False):
            release_calls.append(task_id)
            return await orig_release(task_id, close_tab=close_tab)

        bridge.release_task_page = tracked_release

        engine = AutonomousTaskEngine()
        runner = RikkeiLMSRunner(
            solver=FakeLMSSolver(),
            bridge=bridge,
            engine=engine,
            memory_path=temp_dir / "mem.md",
            log_path=temp_dir / "runs.jsonl",
            poll_interval_sec=1.0,
            base_url=f"http://127.0.0.1:{port}",
        )
        task_id = "rikkei_t4_cancel"
        run_task = asyncio.create_task(
            runner.run(
                RikkeiELearningSchema(lesson_url=f"http://127.0.0.1:{port}/lessons/long-video", max_lessons=1),
                task_id=task_id,
            )
        )

        # Wait until task is registered and polling video
        for _ in range(40):
            if task_id in engine._active_runs:
                break
            await asyncio.sleep(0.1)
        assert task_id in engine._active_runs, "Task did not register in AutonomousTaskEngine"

        # Exercise pause -> resume -> cancel kill-switch
        assert engine.pause_task(task_id) is True
        await asyncio.sleep(0.15)
        assert engine.resume_task(task_id) is True
        await asyncio.sleep(0.15)

        t0 = time.monotonic()
        assert engine.cancel_task(task_id) is True
        res = await asyncio.wait_for(run_task, timeout=3.5)
        elapsed = time.monotonic() - t0
        print(f"Kill-switch exit in {elapsed:.2f}s: {res}")

        assert elapsed < 2.5, f"Kill-switch took too long: {elapsed:.2f}s (expected < 2.5s)"
        assert res.get("ok") is False or res.get("cancelled") is True
        assert task_id in release_calls, f"release_task_page not called for {task_id}"
    finally:
        await browser.close()
        await pw.stop()
        srv.shutdown()
        shutil.rmtree(temp_dir, ignore_errors=True)
    print("[PASS] Pause/resume and mid-video kill-switch (< 2.5s) + release_task_page verified.")


# ---------------------------------------------------------------------------
# TEST 5: Procedural Memory, WeeklyReviewer, Tool Scoping & Solver Quality Loop
# ---------------------------------------------------------------------------

async def test_5_memory_scoping_and_solver_quality_loop():
    print("\n=== TEST 5: Procedural Memory, WeeklyReviewer, Tool Scoping & Solver Quality Loop ===")
    temp_dir = ROOT / "temp" / "test_rikkei_t5"
    temp_dir.mkdir(parents=True, exist_ok=True)
    try:
        # 5a. Seeded procedural memory playbook
        proc_mem = ProceduralMemoryManager(sqlite_path=temp_dir / "proc.db")
        skill = proc_mem.find_skill("lms-student.rikkei.edu.vn", "rikkei_elearning_lesson")
        assert skill is not None, "Expected seeded rikkei_elearning_lesson playbook"
        assert skill.get("ui_framework") == "rikkei_lms_spa"
        playbook = skill.get("playbook", {})
        assert playbook.get("stages") == ["Video", "Bài đọc", "Trắc nghiệm"]
        assert playbook.get("video", {}).get("anti_seek_forbidden") is True

        # 5b. WeeklyReviewer metric, weakest agent, single approval-gated proposal (no file mutation)
        log_path = temp_dir / "runs.jsonl"
        sample_runs = [
            {
                "lessons": [
                    {"title": "Lesson 01", "completed": True, "first_pass": True, "video_retries": 0, "reading_rounds": 1, "quiz_attempts": 1},
                ],
                "agent_errors": {"Navigator": 0, "Researcher": 0, "Solver": 0, "Checker": 0},
            },
            {
                "lessons": [
                    {"title": "Lesson 02", "completed": True, "first_pass": False, "video_retries": 1, "reading_rounds": 3, "quiz_attempts": 2},
                ],
                "agent_errors": {"Navigator": 0, "Researcher": 1, "Solver": 3, "Checker": 1},
            },
            {
                "lessons": [
                    {"title": "Lesson 03", "completed": True, "first_pass": True, "video_retries": 0, "reading_rounds": 1, "quiz_attempts": 1},
                ],
                "agent_errors": {"Navigator": 0, "Researcher": 0, "Solver": 0, "Checker": 0},
            },
        ]
        raw_before = "\n".join(json.dumps(r, ensure_ascii=False) for r in sample_runs) + "\n"
        log_path.write_text(raw_before, encoding="utf-8")

        reviewer = WeeklyReviewer(log_path=log_path)
        proposal = reviewer.review()
        print(f"WeeklyReviewer proposal: {proposal}")
        assert isinstance(proposal, dict)
        assert proposal.get("requires_approval") is True
        assert proposal.get("weakest_agent") == "Solver"
        assert "proposed_change" in proposal and str(proposal["proposed_change"]).strip()
        metric_val = proposal.get("first_pass_lesson_rate", proposal.get("metric"))
        assert metric_val is not None
        assert log_path.read_text(encoding="utf-8") == raw_before, "WeeklyReviewer must not mutate files"

        # 5c. Dynamic Tool Scoping (<= 14 tools, includes run_rikkei_elearning)
        tools = registry.get_ollama_tools("học bài buổi 10 rikkei")
        tool_names = [t["function"]["name"] for t in tools]
        print(f"Scoped tools ({len(tool_names)}): {tool_names}")
        assert "run_rikkei_elearning" in tool_names, f"run_rikkei_elearning missing from {tool_names}"
        assert len(tool_names) <= 14, f"Too many tools exposed ({len(tool_names)} > 14)"

        # 5d. LMSQuestionSolver: qwen2.5:7b (never jarvis:latest), Quality Loop <= 2 rounds, web search on strict_audit/low confidence
        router = ModelRouter()
        router.has_cloud_credentials = MagicMock(return_value=False)

        researcher = ContextAndWebResearcher()
        checker = QualityAuditChecker()
        solver = LMSQuestionSolver(router=router, researcher=researcher, checker=checker)
        assert solver.local_model == "qwen2.5:7b", f"Expected qwen2.5:7b, got {solver.local_model}"
        guarded_solver = LMSQuestionSolver(local_model="jarvis:latest", router=router)
        assert guarded_solver.local_model == "qwen2.5:7b", "Solver must never allow jarvis:latest"

        ollama_models_seen: List[str] = []
        call_counter = {"n": 0}

        def fake_ollama_chat(*args, **kwargs):
            model = kwargs.get("model") or (args[0] if args else "")
            ollama_models_seen.append(model)
            call_counter["n"] += 1
            # Round 1 returns a low-confidence / invalid wrong-history draft to force Quality Loop + web search
            if call_counter["n"] == 1:
                content = json.dumps({
                    "choice": "A",
                    "confidence": "low",
                    "reason": "Chưa chắc chắn",
                }, ensure_ascii=False)
            else:
                content = json.dumps({
                    "choice": "C",
                    "confidence": "high",
                    "reason": "Theo bài đọc và tra cứu, peek() xem phần tử đỉnh không xóa.",
                }, ensure_ascii=False)
            return {"message": {"content": content}}

        fake_client_inst = MagicMock()
        fake_client_inst.chat.side_effect = fake_ollama_chat
        mock_web = AsyncMock(return_value="Stack peek() returns top element without removing it (O(1)).")

        with patch("jarvis.modules.lms_question_solver.ollama.Client", return_value=fake_client_inst), \
             patch("jarvis.modules.lms_question_solver.handle_web_search", mock_web), \
             patch("jarvis.core.kernel._is_gpu_saturated_by_other_app", return_value=False):
            mcq_res = await solver.solve_mcq_quiz(
                question="Thao tác xem phần tử đỉnh mà không xóa khỏi Stack gọi là gì?",
                options=["A pop", "B enqueue", "C peek", "D dequeue"],
                reading_context="Bảng 3.3: peek() xem phần tử đỉnh không xóa, độ phức tạp O(1).",
                wrong_history=["A"],
                strict_audit=True,
            )

        print(f"Solver MCQ result: {mcq_res}")
        assert ollama_models_seen, "Expected local ollama.chat to be called"
        assert all(m == "qwen2.5:7b" for m in ollama_models_seen), f"Invalid models used: {ollama_models_seen}"
        assert "jarvis:latest" not in ollama_models_seen
        assert mcq_res["choice"] == "C"
        assert mcq_res["choice"] not in ("A",)
        assert mcq_res.get("used_web_search") is True
        assert 1 <= int(mcq_res.get("quality_rounds", 0)) <= 2
        assert mock_web.await_count >= 1, "Expected handle_web_search to be called on strict_audit/low confidence"
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    print("[PASS] Procedural memory, WeeklyReviewer, tool scoping (<= 14), and LMSQuestionSolver quality loop verified.")


if __name__ == "__main__":
    asyncio.run(test_1_happy_path_full_lesson())
    asyncio.run(test_2_login_and_captcha_boundary_guard())
    asyncio.run(test_3_quiz_last_attempt_guard_and_strict_audit())
    asyncio.run(test_4_pause_resume_and_kill_switch())
    asyncio.run(test_5_memory_scoping_and_solver_quality_loop())
    print("\nALL 5 RIKKEI LMS E-LEARNING TESTS PASSED!")
