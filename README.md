# J.A.R.V.I.S. 3.0 (Just A Rather Very Intelligent System)

> **Autonomous Personal AI Operating System for Windows 11**  
> Local-First (`Ollama` `jarvis:latest` + `qwen2.5:7b`) • Hybrid Cloud (`gemini-2.5-flash`) • Native C# `.NET 9` Sidecar • Isolated Chrome CDP Automation • Telegram & Voice Gateways

---

## 1. Yêu cầu hệ thống & Công cụ cần cài đặt

Để chạy đầy đủ **J.A.R.V.I.S. 3.0** trên máy Windows 11 mới, hãy cài đặt các công cụ sau trước khi clone dự án:

| Công cụ | Phiên bản khuyến nghị | Bắt buộc? | Link tải / Cài nhanh (`winget`) |
|---|---|---|---|
| **Hệ điều hành** | Windows 10 / **Windows 11 (64-bit)** | Bắt buộc | — |
| **Git** | Mới nhất | Bắt buộc | `winget install Git.Git` |
| **Python** | **3.11 hoặc 3.12** (64-bit) | Bắt buộc | `winget install Python.Python.3.12` |
| **Ollama** | Mới nhất | Bắt buộc | https://ollama.com/download hoặc `winget install Ollama.Ollama` |
| **Google Chrome** | Bản ổn định mới nhất | Bắt buộc (cho tự động hóa trình duyệt) | https://www.google.com/chrome/ |
| **.NET 9 SDK** | **9.0+** | Khuyến nghị (build C# Sidecar UIA/Audio/HUD) | `winget install Microsoft.DotNet.SDK.9` |
| **PostgreSQL + pgvector** | PostgreSQL 16–18 | Tùy chọn (tự fallback sang SQLite nếu chưa cài) | https://www.postgresql.org/download/windows/ |

> **Khuyến nghị phần cứng:** GPU NVIDIA có **>= 6 GB VRAM** (ví dụ RTX 3050 6 GB) để chạy mượt model local `7B` (`num_ctx = 3072`) cùng `bge-m3`. Máy không có GPU vẫn chạy được nhưng inference local sẽ chậm hơn (nên bật Hybrid `GEMINI_API_KEY`).

---

## 2. Hướng dẫn cài đặt từng bước (Trên máy mới)

### Bước 1: Clone repository
```powershell
git clone https://github.com/leducanh-07/J.A.R.V.I.S.git
cd J.A.R.V.I.S
```

### Bước 2: Tạo môi trường ảo Python & cài thư viện
```powershell
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

> **Lưu ý nếu `PyAudio` báo lỗi build trên Windows:** cài nhanh bằng `.\venv\Scripts\python.exe -m pip install pipwin` hoặc tải wheel tương ứng cho Python 3.12. Nếu không dùng micro trực tiếp, có thể tạm bỏ qua `PyAudio` và điều khiển qua CLI / Telegram.

### Bước 3: Cài đặt Playwright (cho tự động hóa trình duyệt Chrome CDP)
J.A.R.V.I.S. ưu tiên dùng trực tiếp **Google Chrome cài sẵn trên máy** qua CDP cổng riêng (`9229..9259`) để giữ nguyên phiên đăng nhập. Để chạy đầy đủ bộ test offline headless, chạy thêm:
```powershell
.\venv\Scripts\playwright.exe install chromium
```

### Bước 4: Tải các mô hình AI cục bộ trên Ollama & tạo `jarvis:latest`
Mở **Ollama** (đảm bảo Ollama đang chạy ở `http://127.0.0.1:11434`), sau đó chạy lần lượt:
```powershell
# 1. Mô hình nền 7B (dùng cho cả JARVIS và giải bài học thuật tiếng Việt offline)
ollama pull qwen2.5:7b

# 2. Mô hình nhúng vector cho trí nhớ dài hạn (Semantic Memory)
ollama pull bge-m3

# 3. Đóng gói mô hình nhân cách J.A.R.V.I.S. từ Modelfile (num_ctx = 3072)
ollama create jarvis -f Modelfile
```
Kiểm tra lại bằng `ollama list` — phải thấy đủ `jarvis:latest`, `qwen2.5:7b`, và `bge-m3`.

### Bước 5: Build Native C# `.NET 9` Sidecar (`Jarvis.WindowsAgent`) *(Khuyến nghị)*
Sidecar C# cung cấp điều khiển âm lượng từng ứng dụng (WASAPI), đọc cây UI Automation siêu nhanh, phát hiện ứng dụng treo và hiển thị HUD nổi:
```powershell
dotnet build native\Jarvis.WindowsAgent\Jarvis.WindowsAgent.csproj -c Release
```
*(Nếu chưa cài .NET 9 SDK, J.A.R.V.I.S. vẫn khởi động được và tự hạ cấp an toàn sang nhánh Python fallback.)*

### Bước 6: Tạo file cấu hình `.env`
Sao chép file mẫu [.env.example](.env.example) thành `.env` rồi điền khóa của riêng bạn:
```powershell
Copy-Item .env.example .env
```
Các biến quan trọng trong `.env`:
- **`GEMINI_API_KEY`** *(Khuyến nghị)*: Lấy tại [Google AI Studio](https://aistudio.google.com/apikey) để bật tầng Hybrid Cloud (`gemini-2.5-flash`) cho các tác vụ suy luận & lập kế hoạch phức tạp. Nếu để trống, hệ thống tự chạy 100% local qua `qwen2.5:7b`.
- **`TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID`** *(Tùy chọn)*: Tạo bot qua `@BotFather` để điều khiển PC và nhận báo cáo từ xa qua Telegram.
- **`DB_HOST / DB_NAME / DB_USER / DB_PASS`** *(Tùy chọn)*: Kết nối PostgreSQL 18 + `pgvector`. Nếu máy chưa cài PostgreSQL, J.A.R.V.I.S. tự động fallback sang **SQLite** nội bộ trong thư mục `data/`.

---

## 3. Khởi chạy & Kiểm thử

### Khởi chạy J.A.R.V.I.S.
```powershell
.\venv\Scripts\python.exe main.py
```
Hoặc dùng các script tiện ích:
- `run_jarvis.bat` — Tự bật Ollama và khởi động J.A.R.V.I.S. trong cửa sổ terminal.
- `run_jarvis_silent.vbs` — Khởi chạy ẩn hoàn toàn dưới nền Windows.
- `stop_jarvis.bat` — Dừng sạch toàn bộ tiến trình J.A.R.V.I.S.

### Chạy bộ kiểm thử tự động (Offline)
```powershell
.\venv\Scripts\python.exe tests\test_fast_path_and_vram.py
.\venv\Scripts\python.exe tests\test_hybrid_model_router.py
.\venv\Scripts\python.exe tests\test_autonomous_os.py
```

---

## 4. Các tính năng nổi bật

- **0-VRAM Fast-Path (`< 50 ms`)**: Xử lý tức thì các lệnh âm lượng, Spotify/Media, cửa sổ Windows, mở trình duyệt mà không cần chờ nạp LLM lên GPU.
- **GPU Contention Guard & Game Autopilot**: Tự nhận biết khi máy đang chơi game nặng (tránh đứng máy / tràn VRAM 6 GB), tự tối ưu nguồn điện và trả lại trạng thái cũ khi thoát game.
- **Tự động hóa trình duyệt cô lập (Chrome CDP)**: Mở tab tự động hóa riêng không cướp focus cửa sổ, tự dừng an toàn khi gặp màn hình đăng nhập hoặc CAPTCHA.
- **Native C# `.NET 9` Sidecar & WPF HUD**: Điều khiển âm lượng từng ứng dụng (WASAPI), đọc UI Automation tốc độ cao, phát hiện cửa sổ treo và hiển thị trạng thái trực tiếp trên HUD.
- **Ma trận quyền hạn 3 cấp & Rollback 1 lệnh**: Tự động tạo snapshot `.bak` / `.reg` trước khi can thiệp hệ thống và yêu cầu xác nhận (`/confirm`) cho các lệnh cấp quản trị.

---

## 5. Mục lục tài liệu kỹ thuật

- **[AGENTS.md](AGENTS.md)**: Kiến trúc J.A.R.V.I.S. 3.0, ma trận quyền hạn 3 cấp và **9 Guardrails kỹ thuật bắt buộc**.
- **`docs/architecture/`**: Kiến trúc luồng dữ liệu (`ARCHITECTURE.md`), bối cảnh (`CONTEXT.md`), nhân vật (`PERSONA.md`) và lộ trình (`ROADMAP.md`, `personal_agent_roadmap.md`).
- **`docs/agent/`**: Bản đồ mã nguồn cho các AI Agent (`CODEBASE_MAP.md`), sổ tay lỗi cần tránh (`KNOWN_PITFALLS.md`) và quy trình phối hợp nhóm (`ai_team_workflow.md`).

---

## 6. Lưu ý bảo mật khi chia sẻ mã nguồn

File `.gitignore` đã được cấu hình sẵn để **tự động loại trừ** toàn bộ:
- File `.env` chứa API key / Telegram token / mật khẩu DB.
- Thư mục `venv/`, `logs/`, `data/` (gồm SQLite DB, snapshot hệ thống, hồ sơ trình duyệt Chrome), `temp/`.
- File build C# (`native/**/bin/`, `native/**/obj/`), ảnh chụp màn hình, file ghi âm và các model AI dung lượng lớn.
