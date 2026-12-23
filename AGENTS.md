# J.A.R.V.I.S. 3.0 — ARCHITECTURE & ENGINEERING GUARDRAILS
> Complete specification of specialized subsystems, control planes, and mandatory reliability rules for the J.A.R.V.I.S. ecosystem on Windows 11 (RTX 3050 6 GB / Ollama `jarvis:latest`).

---

## 1. Central Agent Kernel, Fast-Path & Persona Synthesis
- **Modules**: `main.py`, `jarvis/core/kernel.py`, `jarvis/gateways/tts.py`, `jarvis/gateways/telegram_gw.py`, `jarvis/gateways/voice_gw.py`
- **Routing Strategy**:
  1. *0-VRAM Fast-Path*: Deterministic regex dispatch (`_try_fast_path_dispatch`) for unambiguous volume, per-app mixer, media, browser address/search, window snap, DNS flush, and snapshot rollback commands (< 50 ms).
  2. *GPU Contention Guard*: Checks `_is_gpu_saturated_by_other_app()` before heavyweight LLM turns so active fullscreen games never cause silent freezes.
  3. *ReAct Tool Loop*: Up to `MAX_REACT_STEPS = 6` via `jarvis:latest` (`num_ctx = 3072`) with non-blocking async streaming to Voice and Telegram gateways.
- **Persona & Output Boundary**: Speaks directly to Sir in refined British English (MCU Paul Bettany J.A.R.V.I.S.). Tools preserve internal provenance, while `sanitize_user_reply()` and `clean_text_for_speech()` strip unrequested URLs, markdown asterisks, emojis, and raw tracebacks before delivery.

---

## 2. Parallel Compute, Goal-DAG & Task Engine
- **Modules**: `jarvis/core/compute_scheduler.py`, `jarvis/core/dag_planner.py`, `jarvis/core/task_engine.py`, `jarvis/core/model_router.py`, `jarvis/core/scheduler.py`
- **Features**:
  - `PriorityLLMExecutor` lets interactive P1 requests preempt P3 background memory/remediation jobs.
  - `GoalDAGRunner` executes multi-worker DAG waves in parallel with `{{step_id.result}}` variable piping, cycle detection, and pause/resume/cancel control.
  - `SchedulerManager` persists recurring and one-shot reminders in SQLite across restarts.

---

## 3. Native C# `.NET 9` Sidecar (`Jarvis.WindowsAgent`)
- **Modules**: `native/Jarvis.WindowsAgent/` (`PipeServer.cs`, `NativeInput.cs`, `AudioService.cs`, `UiAutomationService.cs`, `HudWindow.xaml.cs`), `jarvis/bridge/win_sidecar.py`
- **Transport**: Named Pipe `\\.\pipe\jarvis_ipc` hardened with `NamedPipeServerStreamAcl` (`PipeSecurity` scoped to CurrentUser SID + Administrators).
- **Capabilities**: UI Automation element inspection/click, desktop attachment (`winsta0\default`), `IsHungAppWindow` freeze detection, per-app WASAPI audio session volume (`NAudio.CoreAudioApi`), virtual cable PCM playback, privileged Standby RAM purge, and WPF HUD status overlay.

---

## 4. Autonomous Browser & Multimodal Perception
- **Modules**: `jarvis/browser/cdp_bridge.py`, `jarvis/tools/browser_tools.py`, `jarvis/perception/world_state.py`, `jarvis/perception/file_ingestor.py`, `jarvis/tools/screen_inspector.py`, `jarvis/tools/screen_util.py`
- **Capabilities**:
  - Non-focus-stealing isolated CDP tab leases (`acquire_task_page(..., steal_focus=False)`) with ReactFlow/Form/LMS adapters.
  - Fused UIA + WinRT OCR desktop state inspection and lock-screen-safe `capture_desktop_jpeg_if_valid()` visual receipts.

---

## 5. System Sovereignty, Dynamic Authority & Auto-Remediation
- **Modules**: `jarvis/core/authority_policy.py`, `jarvis/core/remediation_engine.py`, `jarvis/core/event_watchers.py`, `jarvis/tools/system_sovereignty_tool.py`, `jarvis/tools/os_ops_tool.py`, `jarvis/tools/system_tool.py`, `scripts/install_elevated_autostart.ps1`, `jarvis_ctl.py`
- **3-Tier Authority Matrix & Transactional Rollback**:
  - *Level 1 (Autonomous Safe)*: telemetry, health/port/DNS diagnostics, unlocked cache cleanup, Game Autopilot power/VRAM management, per-app volume -> executes immediately + logs to `logs/system_audit.jsonl`.
  - *Level 2 (Reversible Intervention)*: file organization, service restarts (when Admin), HKCU/performance Registry tweaks -> auto-creates `.bak` or `.reg` snapshots in `data/system_snapshots/` via `SystemSnapshotManager` for 1-command `/rollback`.
  - *Level 3 (Sovereign Admin Gate)*: operations outside `_SAFE_ROOTS`, non-allowlisted admin commands, `winget` install/upgrade, firewall/adapter resets, HKLM Registry writes, `restart`/`shutdown` -> never permanently blocks Sir; queues pending confirmation `[sys_<hex>]` for 1-tap `/confirm` (or temporary `/sovereign 15` session), while still blocking catastrophic OS-wipe patterns (`format C:`, recursive Windows deletion).
- **Proactive Auto-Remediation**: `AutoRemediationEngine` + `ProactiveWatcherDaemon` monitor `FolderWatcher`, thermals, low `C:` storage auto-clean, Windows Event Log TDR/crash errors (`4101`, `1000`, `1002`), and **Game Autopilot** (`cod.exe`, `Wuthering Waves`, etc. -> High Performance power plan, Ollama `keep_alive=0` VRAM unload, automatic restore on game exit).
- **Sanctioned Elevation Only**: Elevation uses Windows Scheduled Task `-RunLevel Highest` (`scripts/install_elevated_autostart.ps1`) or explicit UAC `runas` (`jarvis_ctl.py elevate`). All tools degrade gracefully when running as a standard user.

---

## 6. Bilingual Memory & Academic Voice Modules
- **Modules**: `jarvis/core/memory.py`, `jarvis/core/procedural_memory.py`, `jarvis/modules/meeting_listener.py`, `jarvis/modules/assignment_solver.py`, `jarvis/modules/voice_clone.py`
- **PostgreSQL Schema**:
  - `interactions` table uses columns: `id`, `user_input`, `assistant_reply`, `intent_detected`, `latency_ms`, `created_at`, `channel`, `is_trivial`, `summary`, `embedding_arr`.
  - `user_memories` table uses `memory_key`, `memory_text` (NEVER wipe real memories during tests).

---

## 7. Hard Engineering Guardrails (Mandatory)
1. **Dynamic Tool Scoping (`num_ctx = 3072`)**: NEVER expose all tools to `ollama.chat` simultaneously. Group schemas in `jarvis/core/tool_registry.py` (`get_ollama_tools`) and drop unrelated tool groups on intent match so each LLM turn receives ≤ 14 schemas.
2. **Gateway Boundary Sanitization**: Keep full provenance inside internal tool results, and strip unrequested URLs, `**` markdown, errors, and pitch-black screen captures strictly at user-facing boundaries (`sanitize_user_reply`, `clean_text_for_speech`, `capture_desktop_jpeg_if_valid`).
3. **Whole-Word Matching Only**: Trigger detection (news, intent routing, wake words) MUST use word-boundary regex (`\b...\b`), never naive substring `in` checks (prevents `"today"` matching `"hdtoday"`).
4. **Resilient SPA DOM Automation (React/Next.js Safe)**:
   - Ignore wrapper/container roles (e.g., `role != "flow-node"`) when reading UI labels so parent card text never overrides child button labels.
   - **Never assume custom `data-*` attributes survive across async LLM calls or waits**: Always re-stamp/re-query DOM elements (with semantic text/role fallback and non-fatal retry) immediately before `.click()` because React/Next.js re-renders wipe injected attributes.
   - **Wait for SPA Hydration & Realistic Mock Tests**: Always wait for async SPA state hydration after `goto(..., wait_until="domcontentloaded")` before inspecting progress/stages; offline mock tests for SPA runners should simulate attribute wipes/re-renders and async transitions rather than static instant HTML.
5. **General-Purpose Reversible Primitives**: Build reusable tools backed by snapshots/rollback and Level 3 confirmation instead of hardcoding one-off blocks or one-site hacks.
6. **Non-Blocking Event Loops & Tab Isolation**: Dispatch Telegram/Voice/LLM turns via background tasks and acquire isolated tabs with `steal_focus=False` when automating Chrome.
7. **Strict Credential & UAC Integrity**: Never bypass Windows UAC, Named Pipe ACLs, or permission boundaries; handle non-admin execution cleanly.
8. **Clean Chat Terminal, Observability & Safe Memory Persistence**:
   - **Distraction-Free Chat Terminal**: Keep the interactive PC terminal strictly a clean chat window (`[Sir] >` / `[J.A.R.V.I.S.]:` + concise plain-language progress). Route all technical logs exclusively to rotating `logs/jarvis.log` (`RotatingFileHandler`, `5 MB x 3`) with noisy third-party loggers (`httpx`, `httpcore`, `urllib3`, `playwright`) silenced to `WARNING` and secrets/tokens redacted.
   - **No Silent Black-Box Tasks**: Long-running background tasks (Browser/DAG/workflows) MUST emit concise step-by-step progress/error updates to active chat channels (and Web Test Console when enabled) so Sir never has to inspect raw logs to diagnose a stall.
   - **Verified Memory Writes Only**: Never auto-insert `user_memories` facts from OS commands, URLs, error/timeout turns, or low-confidence guesses (`confidence < 0.85`). Always preserve `/memories` and `/forget <key>` inspection controls.
   - **No Intrusive Screen Overlays**: Keep C# Sidecar headless (WASAPI + UIA + NativeInput only); never draw always-on floating HUD popups over Sir's desktop.
9. **Explicit Push & Public-Repo Approval Gate**:
   - Never run `git push` to a remote repository before showing Sir the exact commit message, `.gitignore` boundary, and public `README.md` summary for explicit approval. Keep public commit messages and `README.md` focused strictly on J.A.R.V.I.S. core capabilities without exposing private workflows or personal data.
