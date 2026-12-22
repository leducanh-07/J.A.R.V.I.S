# J.A.R.V.I.S. CONTEXT & KNOWLEDGE BASE
> **System Name**: J.A.R.V.I.S. (Just A Rather Very Intelligent System)  
> **Creator & User**: Lê Đức Anh ("Sir")  
> **Persona Archetype**: MCU Paul Bettany (Refined British, Charismatic, Witty, Unflappable)  
> **Core Mission**: Transform from a passive voice assistant into a fully autonomous, proactive agent capable of executing complex real-world workflows on the user's workstation independently.

---

## 1. Project Background & Vision

JARVIS is built for local-first autonomy. Rather than functioning as a standard conversational chatbot (like Siri or Alexa), JARVIS is designed as an **Autonomous PC Operator & Student Proxy Agent**.

### Primary Target Scenario: Autonomous Online Student Proxy
When Sir (Đức Anh) is away from home or busy, JARVIS operates independently on his PC:
1. **Automated Attendance**: Logs into university portals (LMS/Google Classroom), retrieves meeting links (Zoom/Google Meet/MS Teams), and enters the room on schedule with camera/mic appropriately muted.
2. **Meeting Audio Loopback Monitoring**: Continuously listens to the teacher's lecture via Windows WASAPI Loopback (capturing system audio output directly without external noise).
3. **Teacher Wake Detection**: Transcribes incoming lecture audio in real-time (using GPU-accelerated Faster-Whisper); immediately triggers an alert state when Sir's name is called (*"Đức Anh"*, *"Lê Đức Anh"*, *"bạn Đức Anh"*).
4. **Visual Screen Q&A**: Captures the active screen (lecture slide, whiteboard, or presentation), uses multimodal vision + real-time web search to identify what question the teacher is asking, and formulates the correct answer.
5. **Zero-Shot Voice Cloning**: Unmutes Zoom (`Alt + A`), speaks the answer using a cloned voice model trained on Đức Anh's real voice samples, routed via a Virtual Audio Cable (VB-Audio Cable) directly into Zoom's microphone, and immediately mutes again.
6. **Assignment Scraper & Auto-Coder**: Monitors Zoom Chat and Zalo Desktop for programming assignments, parses the problem statement, writes and tests the code using an LLM coder, and automatically submits the file/link to the school portal under Sir's name.
7. **Bidirectional Remote Control (Telegram)**: Streams live status, screenshots, and alert notifications to Sir's mobile phone via a private Telegram Bot, allowing Sir to intervene, command, or monitor from anywhere.

---

## 2. Hardware & Operating Environment

- **Host Machine**: Windows 11 Home/Pro (x64)
- **CPU / RAM**: Multi-core x86_64, 16GB+ RAM
- **Dedicated GPU**: NVIDIA GeForce RTX 3050 Laptop (6GB VRAM, CUDA 12.x / 13.x acceleration)
- **Primary Workspace**: `D:\Virtual Studio Code\JARVIS`
- **Python Environment**: Python 3.12.3 in `D:\Virtual Studio Code\JARVIS\venv`
- **Local LLM Engine**: Ollama service running on `http://127.0.0.1:11434`
  - Active Model: `jarvis:latest` (Fine-tuned persona prompt layered on `qwen2.5:7b`, 4.7 GB)
- **Database Engine**: PostgreSQL 18 running as Windows Service (`postgresql-x64-18` on `localhost:5432`)
  - Target DB: `jarvis_db`
  - Fallback: Local SQLite (`data/jarvis.db`) in case of DB service unavailability.
- **Audio Output & Routing**:
  - TTS: Microsoft Edge-TTS (`en-GB-RyanNeural`)
  - Voice Cloning: F5-TTS / XTTS-v2
  - Virtual Routing: VB-Audio Virtual Cable (mapping cloned audio to Zoom Mic)

---

## 3. Core Architectural Principles (Must Follow at All Times)

1. **Zero Hardcoded Response Templates**:
   - Spoken confirmations for commands (e.g. opening apps, adjusting volume, launching games) MUST be synthesized dynamically by the Ollama Brain (`synthesize_action_response`).
   - Never regress to static lists (`PHRASES = ["Opening...", "Pulling up..."]`).
2. **Local-First & Privacy Conscious**:
   - LLM reasoning, habit learning, database storage, and voice processing run locally on the machine.
   - External web requests are restricted to live search and private Telegram telemetry.
3. **Async-First Execution**:
   - All handlers and background loops are asynchronous (`asyncio`).
   - Voice listening, TTS playback, and long-running subprocesses run in thread pools or background tasks to never block the main loop.
4. **Adaptive Continual Learning**:
   - User preferences, habits, and daily routines are extracted asynchronously into PostgreSQL after each interaction (`core/evolving_memory.py`).
   - These memories are injected into LLM system prompts so JARVIS naturally personalizes his responses over time.
5. **No Dummy/Placeholder Files**:
   - Never create empty 0-byte `.py` files. Every module must be fully implemented, tested, and self-contained.
