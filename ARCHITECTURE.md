# J.A.R.V.I.S. SYSTEM ARCHITECTURE & CODEBASE STANDARDS

## 1. Directory Tree & Module Boundaries

The project strictly follows a clean, decoupled Agentic architecture:

```
JARVIS/
├── core/                       # BỘ NÃO TRUNG TÂM (AI CORE & REASONING)
│   ├── brain.py                # Giao tiếp Ollama LLM, sinh hội thoại & phản hồi động 100%
│   ├── config.py               # Quản lý đường dẫn, cấu hình phần cứng, nạp biến .env
│   ├── dispatcher.py           # Bộ định tuyến hành động bất đồng bộ (Async Action Dispatcher)
│   ├── evolving_memory.py      # Động cơ tự học thói quen & nạp ngữ cảnh cá nhân hóa
│   ├── intent_router.py        # Phân loại ý định người dùng (COMMAND vs CHAT)
│   ├── logger.py               # Hệ thống ghi nhật ký tập trung (logs/jarvis.log)
│   ├── memory.py               # Dual Database Backend (PostgreSQL 18 + SQLite Fallback)
│   ├── planner.py              # Bộ lập kế hoạch hành động đa bước (Action Planner)
│   ├── prompts.py              # System Prompts định hình nhân cách J.A.R.V.I.S.
│   ├── remote_bot.py           # Telegram Remote Control & Telemetry Gateway
│   └── response_formatter.py   # Làm sạch URL/file path & chuẩn hóa phát ngôn tự nhiên
│
├── sensors/                    # GIÁC QUAN ĐẦU VÀO (INPUT SYSTEM)
│   ├── voice_listener.py       # Thu âm qua micro vật lý & nhận dạng giọng nói (STT)
│   ├── hotkey_listener.py      # Lắng nghe phím tắt khẩn cấp
│   └── meeting_listener.py     # Lắng nghe âm thanh Loopback từ Zoom qua WASAPI (Faster-Whisper)
│
├── actuators/                  # HÀNH ĐỘNG ĐẦU RA (OUTPUT SYSTEM)
│   ├── speaker.py              # Phát giọng nói Paul Bettany qua Edge-TTS (en-GB-RyanNeural)
│   └── voice_clone.py          # Giả lập giọng nói chủ nhân (F5-TTS) đưa vào mic ảo của Zoom
│
├── automations/                # KỸ NĂNG TỰ ĐỘNG HÓA PHẦN MỀM (SKILL HANDLERS)
│   ├── base.py                 # Lớp cơ sở cho các automation
│   ├── browser.py              # Điều khiển trình duyệt web (Chrome, Edge, Opera)
│   ├── game.py                 # Khởi chạy & tối ưu game (Wuthering Waves...)
│   ├── screen.py               # Chụp ảnh màn hình tốc độ cao (PyAutoGUI)
│   ├── spotify.py              # Điều khiển phát nhạc Spotify
│   ├── system.py               # Thao tác OS (Âm lượng, khóa máy, kiểm tra tài nguyên)
│   ├── vision_agent.py         # Nhận diện phần tử giao diện & click thông minh
│   ├── web_search.py           # Tra cứu thông tin thời gian thực qua DuckDuckGo Lite
│   ├── school_portal.py        # Tự động đăng nhập portal trường & vào phòng học
│   └── assignment_solver.py    # Tự động đọc đề bài, viết code & nộp bài tập
│
├── agent_loop/                 # VÒNG LẶP ĐIỀU PHỐI TÁC TỬ (AGENT LOOP)
│   ├── executor.py             # Thực thi tuần tự chuỗi hành động (Script -> Fallback Vision)
│   ├── validators.py           # Kiểm tra điều kiện hoàn thành sau mỗi bước
│   └── fallback_manager.py     # Quản lý kịch bản dự phòng khi lỗi
│
├── logs/                       # Nhật ký hoạt động hệ thống (jarvis.log)
├── temp/                       # Bộ nhớ đệm âm thanh & ảnh chụp màn hình tạm thời
├── .env                        # Biến môi trường bảo mật (Token, Password, Config)
├── .env.example                # File mẫu hướng dẫn cấu hình
├── main.py                     # Entry point - Luồng điều khiển trung tâm (Orchestrator)
├── test_system.py              # Script kiểm thử chẩn đoán toàn diện hệ thống
└── test_telegram.py            # Script kiểm thử kết nối Telegram Remote Bot
```

---

## 2. End-to-End Execution Flow

```
[Người dùng phát lệnh / Giáo viên gọi tên / Lệnh từ Telegram]
                           │
                           ▼
              ┌─────────────────────────┐
              │     Sensors System      │
              │ - Microphone STT        │
              │ - Meeting Loopback STT  │
              │ - Telegram Webhook      │
              └────────────┬────────────┘
                           │ (Văn bản nhận diện)
                           ▼
              ┌─────────────────────────┐
              │      Intent Router      │
              │ (Regex Fast-Path / LLM) │
              └────────────┬────────────┘
                           │
             ┌─────────────┴─────────────┐
             ▼                           ▼
       [Intent: CHAT]             [Intent: COMMAND]
             │                           │
             │                           ▼
             │                  ┌─────────────────┐
             │                  │ Action Planner  │
             │                  │ (Sinh kế hoạch) │
             │                  └────────┬────────┘
             │                           │
             │                           ▼
             │                  ┌─────────────────┐
             │                  │ Action Executor │
             │                  │ (Script/Vision) │
             │                  └────────┬────────┘
             │                           │ (Kết quả thực thi)
             ▼                           ▼
  ┌────────────────────────────────────────────────────────┐
  │                 Dynamic Ollama Brain                   │
  │ - Sinh phản hồi hội thoại hoặc phát ngôn xác nhận 100% │
  │ - Bơm thói quen cá nhân hóa từ PostgreSQL             │
  └───────────────────────────┬────────────────────────────┘
                              │ (Chuỗi câu thoại tự nhiên)
                              ▼
                 ┌─────────────────────────┐
                 │     Actuator System     │
                 │ - Edge-TTS (Loa ngoài)  │
                 │ - Cloned Voice (Mic)    │
                 │ - Telegram Notification │
                 └─────────────────────────┘
```

---

## 3. Database Architecture (PostgreSQL 18 + SQLite Fallback)

Cơ sở dữ liệu lưu trữ tại database `jarvis_db` trên PostgreSQL 18 Windows service:

1. **`interactions`**:
   - `id` (SERIAL PRIMARY KEY)
   - `timestamp` (TIMESTAMP WITH TIME ZONE)
   - `user_input` (TEXT)
   - `response` (TEXT)
   - `intent_label` (VARCHAR(50))
   - `latency_ms` (FLOAT)
2. **`feedback_logs`**:
   - `id` (SERIAL PRIMARY KEY)
   - `interaction_id` (INT REFERENCES interactions)
   - `feedback_score` (INT)
   - `correction_text` (TEXT)
   - `created_at` (TIMESTAMP)
3. **`learned_rules`**:
   - `id` (SERIAL PRIMARY KEY)
   - `trigger_pattern` (VARCHAR(255))
   - `action_override` (VARCHAR(255))
   - `confidence` (FLOAT)
   - `created_at` (TIMESTAMP)
4. **`user_memories`**:
   - `id` (SERIAL PRIMARY KEY)
   - `category` (VARCHAR(50)): `preference`, `habit`, `fact`, `schedule`
   - `key_phrase` (VARCHAR(255))
   - `detail` (TEXT)
   - `confidence` (FLOAT)
   - `created_at` (TIMESTAMP)
   - `updated_at` (TIMESTAMP)

---

## 4. Coding Standards & Mandatory Rules

1. **Async Isolation**:
   - Mọi handler đăng ký qua `@register` đều phải là async hoặc được dispatcher tự động wrap thành async.
   - Thao tác I/O nặng (TTS, Audio capture, Database blocking queries, Web search) PHẢI chạy trong `asyncio.to_thread` hoặc `run_in_executor`.
2. **Windows File Handle Locks**:
   - Khi phát file âm thanh tạm thời bằng `pygame.mixer`, bắt buộc phải gọi `pygame.mixer.music.unload()` trước khi cố gắng xóa tệp để tránh lỗi `[WinError 32] Sharing violation`.
   - Mỗi file audio tạm thời sinh ra phải có mã định danh ngẫu nhiên (UUID).
3. **Graceful Degradation**:
   - Nếu PostgreSQL tắt, hệ thống tự động chuyển sang SQLite nội bộ mà không làm crash ứng dụng.
   - Nếu Ollama gặp sự cố gián đoạn, phản hồi xác nhận hành động tự động lùi về hàm fallback an toàn trong `response_formatter.py`.
4. **Zero Markdown for Spoken Content**:
   - Câu thoại phát ra loa (hoặc phát vào mic của Zoom) tuyệt đối không chứa ký tự markdown (`*`, `_`, `#`, `-`), emoji hay URL thô.
