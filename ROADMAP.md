# J.A.R.V.I.S. 3.x — LIVING CONTINUOUS UPGRADE ROADMAP

> Lộ trình phát triển liên tục cho hệ sinh thái J.A.R.V.I.S. trên Windows 11 (Intel i5-12450HX · 24 GB RAM · RTX 3050 6 GB · Ollama `jarvis:latest` `num_ctx = 3072`).
> **Quy trình vận hành chuẩn:** Sau khi hoàn tất và kiểm chứng 100% một chu kỳ nâng cấp → cập nhật `ROADMAP.md` & `walkthrough.md` → lập ngay bản `/plan` chi tiết cho chu kỳ kế tiếp.

---

## 🟢 NỀN TẢNG ĐÃ HOÀN THÀNH

- **J.A.R.V.I.S. Core Kernel & Memory (`jarvis/core/kernel.py`, `memory.py`)**: 0-VRAM Fast-Path, GPU Contention Guard, ReAct Loop tối đa 6 bước với Dynamic Tool Scoping ($\le 14$ tool/lượt), ký ức song ngữ PostgreSQL 18 + `bge-m3` trên CPU (`keep_alive=15m`), Gateway Sanitization (`sanitize_user_reply`, `capture_desktop_jpeg_if_valid`).
- **C# `.NET 9` Sidecar (`native/Jarvis.WindowsAgent/`)**: Named Pipe `\\.\pipe\jarvis_ipc` bảo mật ACL (`PipeSecurity` SID người dùng + Admin), UI Automation, Per-App WASAPI Audio Mixer, phát hiện cửa sổ treo (`IsHungAppWindow`), dọn Standby RAM có điều kiện quyền, và WPF HUD Overlay.
- **Autonomous Browser OS & Multitasking (Phases A–E)**: Cô lập tab Chrome CDP (`steal_focus=False`), ReactFlow/Form adapters, `PriorityLLMExecutor` (P1 chen P3), `GoalDAGRunner` đa worker song song, SQLite `SchedulerManager`, `FolderWatcher` + `HealthWatchdog`.
- **System Sovereignty & Auto-Remediation (Phases 1–4)**: `AuthorityPolicy` 3 cấp + `SystemSnapshotManager` (`.bak` / `.reg` `/rollback`), `process_governor` / `service_and_startup` / `network_diagnose_and_fix` / `storage_and_registry`, `AutoRemediationEngine` (**Game Autopilot** + tự dọn ổ `C:` + Event Log TDR/Crash Doctor), nâng quyền chính thống `jarvis_ctl.py install-daemon` / `elevate`.

---

## 🟢 CHU KỲ 1 (CYCLE 1): CHAT-FIRST, VOICE READ-BACK & PLAN-BEFORE-EXECUTE ✅

- [x] **`jarvis/core/plan_gate.py`**: Phân loại lệnh 4 mức (`SIMPLE_FAST_PATH`, `SIMPLE_DIRECT`, `COMPLEX_NEEDS_PLAN`, `VOICE_NEEDS_CONFIRM`); sinh bản xem trước kế hoạch **3–5 dòng** (`tools=None`, bảo toàn `num_ctx = 3072`), hỗ trợ `revise_plan`, `pop_plan`, `cancel_plan`.
- [x] **Tích hợp Kernel & Voice Read-Back (`kernel.py`, `voice_gw.py`)**: Lệnh đơn/Fast-Path chạy ngay `< 50 ms`; lệnh đa bước hoặc Voice dài đọc lại điều đã nghe (*"I heard: ..."*) + gửi nút xác nhận 1 chạm sang Telegram + hỗ trợ xác nhận/hủy bằng lời ngắn hoặc tắt/mở Voice (`/voice off|on`).
- [x] **Chat-First Gateways (`telegram_gw.py`, `cli_gw.py`, `main.py`, `jarvis_ctl.py`)**: Bổ sung nút inline `✅ Duyệt & Chạy`, `✏️ Sửa kế hoạch`, `❌ Hủy` trên Telegram; nâng cấp `cli_gw.py` với `/confirm`, `/edit`, `/cancel`, `/rollback`, `/sovereign`, `/voice`, `y`/`n`; thêm `jarvis_ctl.py chat --no-voice`.

---

## 🟢 CHU KỲ 2 (CYCLE 2): LOCAL BILINGUAL FASTER-WHISPER STT, APP GLOSSARY & PUSH-TO-TALK ✅

- [x] **`jarvis/perception/stt_engine.py`**: Động cơ STT cục bộ CPU/INT8 `faster-whisper` (lazy-load, 0 MB VRAM) kèm `initial_prompt` sinh động từ `apps_cache.json`, fallback mượt sang Google Bilingual (`vi-VN`/`en-US`), và bộ chuẩn hóa từ điển tên app Việt–Anh dùng regex ranh giới từ (`Antigravity`, `Spotify`, `Discord`, `Wuthering Waves`, `COD`, `Chrome`, `VS Code`, `Zalo`, `Rikkei`).
- [x] **Push-to-Talk Hotkey trên C# `.NET 9` Sidecar (`NativeInput.cs`, `PipeServer.cs`, `win_sidecar.py`)**: Bổ sung RPC `input.get_ptt_state` (`Ctrl+Space`, `Alt+Space`, `F8`, `F9`) giúp Voice chỉ thu âm khi giữ phím.
- [x] **Chế độ `/voice ptt` đồng bộ trên Telegram & PC CLI**: Hỗ trợ đầy đủ `/voice on | off | ptt | status`.

---

## 🟢 CHU KỲ 3 (CYCLE 3): EXECUTION TRACEABILITY, SELF-CRITIQUE & TASK REPLAY ✅

- [x] **`jarvis/core/task_tracer.py`**: Ghi nhật ký cấu trúc `logs/task_traces.jsonl` (`trace_<6hex>`, `channel`, `tool_name`, `tool_args`, `latency_ms`, `verified_ok`, `verify_note`, `summary`) tự động xoay vòng gọn dung lượng (0 MB VRAM).
- [x] **Post-Action Verifier (`verify_tool_outcome`)**: Tự phát hiện lỗi ẩn (`failed`, `access denied`, `timed out`, `requires administrator`, đầu ra rỗng) để đánh dấu cảnh báo `⚠️` trên trace.
- [x] **Lệnh `/history` & `/retry <trace_id> [chỉnh sửa]`**: Đồng bộ trên cả Telegram (kèm nút inline `🔁 Chạy lại`) và PC CLI.

---

## 🟢 CHU KỲ 4 (CYCLE 4): HYBRID MODEL ROUTER TIER-2 (OPT-IN CLOUD ESCALATION) ✅

- [x] **`jarvis/core/model_router.py`**: Nâng cấp định tuyến 3 tầng (`FAST_PATH`, `LOCAL_LLM` mặc định, `CLOUD_PLANNER` opt-in), tự động chặn gửi chuỗi nhạy cảm (`password`, `token`, `HKCU`/`HKLM`, `.env`), hỗ trợ Gemini REST & OpenAI-compatible fallback an toàn về local.
- [x] **Tích hợp vào `plan_gate.py` & lệnh `/router [local|hybrid|status]`**: Cho phép sinh kế hoạch 3–5 dòng qua Tier-2 Cloud khi RTX 3050 đang bận chơi game hoặc xử lý file dài, đồng bộ trên Telegram và PC CLI.

---

## 🔵 CHU KỲ 5 (CYCLE 5): LOCAL WEB DASHBOARD & TELEMETRY CONTROL PANEL ⏳

- [ ] Giao diện Web Dashboard nội bộ (`127.0.0.1`, read-only/token-guarded) theo dõi live telemetry (CPU/RAM/RTX 3050/ổ cứng), lịch sử `task_traces.jsonl`, danh sách snapshot rollback, trạng thái Game Autopilot & nút điều khiển nhanh.
- [ ] Chuẩn bị nền tảng kết nối mở rộng Smart Home (Home Assistant MQTT/REST) ở chu kỳ tiếp theo.
