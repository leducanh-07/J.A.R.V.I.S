"""
J.A.R.V.I.S. 2.0 Telegram Remote Gateway
Thin, secure I/O bridge connecting Sir's smartphone to the Central Agent Kernel.
Sends instant text responses and high-resolution desktop receipts.
"""
import io
import os
import logging
import asyncio
from pathlib import Path
from typing import Optional, Dict, Any
import httpx

from jarvis.core.kernel import AgentKernel, _user_requested_links
from jarvis.gateways.tts import sanitize_user_reply
from jarvis.tools.screen_util import capture_desktop_jpeg_bytes, capture_desktop_jpeg_if_valid
from jarvis.modules import meeting_monitor, solve_programming_assignment, speak_to_meeting

logger = logging.getLogger("jarvis.gateways.telegram")

API_BASE = "https://api.telegram.org/bot"


def _load_env_vars() -> Dict[str, str]:
    """Reads .env safely without external dependencies."""
    env_file = Path(".env")
    res = {}
    if env_file.is_file():
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    res[k.strip()] = v.strip().strip("'\"")
        except Exception:
            pass
    return res


def _capture_desktop_jpeg(quality: int = 80) -> bytes:
    """Captures screen and compresses to JPEG bytes."""
    return capture_desktop_jpeg_bytes(quality=quality)


class TelegramGateway:
    def __init__(self, kernel: AgentKernel):
        self.kernel = kernel
        env = _load_env_vars()
        self.token = os.getenv("TELEGRAM_BOT_TOKEN") or env.get("TELEGRAM_BOT_TOKEN", "")
        self.authorized_chat_id = os.getenv("TELEGRAM_CHAT_ID") or env.get("TELEGRAM_CHAT_ID", "")
        self.api_url = f"{API_BASE}{self.token}" if self.token else ""
        self._awaiting_plan_edit: Dict[str, str] = {}

    async def send_message(self, text: str, chat_id: Optional[str] = None) -> bool:
        target_id = chat_id or self.authorized_chat_id
        if not self.api_url or not target_id:
            return False
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.post(
                    f"{self.api_url}/sendMessage",
                    json={"chat_id": target_id, "text": text},
                )
                return res.status_code == 200
        except Exception as e:
            logger.error(f"Failed to send Telegram message: {e}")
            return False

    async def send_photo(self, photo_bytes: bytes, caption: str = "", chat_id: Optional[str] = None) -> bool:
        target_id = chat_id or self.authorized_chat_id
        if not self.api_url or not target_id:
            return False
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                files = {"photo": ("screenshot.jpg", photo_bytes, "image/jpeg")}
                data = {"chat_id": target_id, "caption": caption}
                res = await client.post(
                    f"{self.api_url}/sendPhoto",
                    data=data,
                    files=files,
                )
                return res.status_code == 200
        except Exception as e:
            logger.error(f"Failed to send Telegram photo: {e}")
            return False

    async def _download_telegram_document(self, client: httpx.AsyncClient, doc: Dict[str, Any]) -> Optional[Path]:
        """Downloads a Telegram uploaded document safely into data/uploads/."""
        file_id = doc.get("file_id")
        if not file_id or not self.api_url:
            return None
        try:
            meta_res = await client.get(f"{self.api_url}/getFile", params={"file_id": file_id})
            if meta_res.status_code != 200:
                return None
            file_path = meta_res.json().get("result", {}).get("file_path")
            if not file_path:
                return None

            raw_name = doc.get("file_name") or Path(file_path).name or f"upload_{file_id[:8]}"
            safe_name = Path(raw_name).name
            upload_dir = Path("data/uploads")
            upload_dir.mkdir(parents=True, exist_ok=True)
            dest = upload_dir / safe_name

            dl_url = f"https://api.telegram.org/file/bot{self.token}/{file_path}"
            dl_res = await client.get(dl_url)
            if dl_res.status_code == 200:
                dest.write_bytes(dl_res.content)
                logger.info(f"📥 Downloaded Telegram document to '{dest}' ({len(dl_res.content)} bytes)")
                return dest
        except Exception as e:
            logger.error(f"Telegram file download error: {e}")
        return None

    async def _handle_message(self, client: httpx.AsyncClient, message: Dict[str, Any]):
        chat_id = str(message.get("chat", {}).get("id", ""))
        from_user = message.get("from", {}).get("first_name", "Sir")
        text = (message.get("text") or message.get("caption") or "").strip()
        doc = message.get("document")

        if not text and not doc:
            return

        # Security check: whitelist chat ID
        if not self.authorized_chat_id:
            self.authorized_chat_id = chat_id
            logger.info(f"🔑 Bound Telegram to primary Chat ID: {chat_id} ({from_user})")

        if chat_id != self.authorized_chat_id:
            logger.warning(f"⚠️ Blocked unauthorized Telegram user: {from_user} (ID: {chat_id})")
            await client.post(
                f"{self.api_url}/sendMessage",
                json={"chat_id": chat_id, "text": "⛔ Access denied. Unauthorized device."},
            )
            return

        if doc:
            saved_file = await self._download_telegram_document(client, doc)
            if not saved_file:
                await self.send_message("Apologies, sir. I could not download that document from Telegram.", chat_id=chat_id)
                return
            self.kernel._last_uploaded_file = str(saved_file.resolve())
            if not text:
                await self.send_message(
                    f"Received file '{saved_file.name}', sir. Standing by for your instruction on how to use it.",
                    chat_id=chat_id,
                )
                return
            text = f"{text} [source_file: {saved_file.resolve()}]"

        logger.info(f"📲 Telegram Command from Sir: '{text}'")

        # Handle built-in Telegram slash shortcuts
        lower_cmd = text.lower()
        if chat_id in self._awaiting_plan_edit and not lower_cmd.startswith("/"):
            from jarvis.core.plan_gate import plan_gate
            pid = self._awaiting_plan_edit.pop(chat_id)
            revised = await plan_gate.revise_plan(pid, text)
            if not revised:
                await self.send_message(f"Plan '{pid}' has expired. Please send the full request again, sir.", chat_id=chat_id)
            else:
                await self.send_plan_prompt(revised, chat_id=chat_id)
            return

        if lower_cmd.startswith("/router"):
            from jarvis.core.model_router import model_router
            parts = lower_cmd.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else "status"
            if arg in {"local", "hybrid"}:
                mode = model_router.set_mode(arg)
                cred_note = "ready" if model_router.has_cloud_credentials() else "no cloud API key in .env (using local fallback)"
                await self.send_message(f"🧠 ModelRouter set to '{mode.upper()}' ({cred_note}), sir.", chat_id=chat_id)
            else:
                cred = "configured" if model_router.has_cloud_credentials() else "not configured"
                await self.send_message(f"🧠 ModelRouter mode: {model_router.get_mode().upper()} | Cloud key: {cred}", chat_id=chat_id)
            return

        if lower_cmd.startswith("/history"):
            from jarvis.core.task_tracer import task_tracer
            parts = lower_cmd.split(maxsplit=1)
            limit = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdigit() else 6
            items = task_tracer.recent(limit=limit)
            msg = task_tracer.format_history(limit=limit)
            if items and self.api_url:
                buttons = [
                    [{"text": f"🔁 Chạy lại {t.trace_id} ({t.user_input[:24]})", "callback_data": f"trace_retry:{t.trace_id}"}]
                    for t in items[:3]
                ]
                try:
                    await client.post(
                        f"{self.api_url}/sendMessage",
                        json={"chat_id": chat_id, "text": msg, "reply_markup": {"inline_keyboard": buttons}},
                    )
                    return
                except Exception:
                    pass
            await self.send_message(msg, chat_id=chat_id)
            return

        if lower_cmd.startswith("/retry"):
            from jarvis.core.task_tracer import task_tracer
            rest = text[6:].strip()
            parts = rest.split(maxsplit=1) if rest else []
            tid = parts[0].strip() if parts else ""
            override = parts[1].strip() if len(parts) > 1 else ""
            trace = task_tracer.get(tid) if tid else (task_tracer.recent(limit=1)[0] if task_tracer.recent(limit=1) else None)
            if not trace:
                await self.send_message("No matching trace found to retry, sir. Use '/history' first.", chat_id=chat_id)
                return
            replay_prompt = f"{trace.user_input}\n[User refinement: {override}]" if override else trace.user_input
            await self.send_message(f"🔁 Replaying {trace.trace_id}: '{trace.user_input[:80]}', sir...", chat_id=chat_id)
            res = await self.kernel.execute(replay_prompt, channel="telegram", bypass_plan_gate=(not bool(override)))
            if res.status == "awaiting_plan_approval" and res.pending_plan_id:
                from jarvis.core.plan_gate import plan_gate
                p = plan_gate.get_plan(res.pending_plan_id)
                if p:
                    await self.send_plan_prompt(p, chat_id=chat_id)
                    return
            await self._deliver_kernel_result(res, chat_id=chat_id, allow_links=_user_requested_links(replay_prompt))
            return

        if lower_cmd.startswith("/voice"):
            from jarvis.gateways.voice_gw import (
                get_ptt_hotkey,
                get_voice_mode,
                set_voice_mode,
            )
            parts = lower_cmd.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else "status"
            if arg in {"off", "disable", "mute", "stop"}:
                set_voice_mode("off")
                await self.send_message("🔇 Voice listening paused (Chat-Only mode active), sir. Use '/voice on' or '/voice ptt'.", chat_id=chat_id)
            elif arg in {"on", "enable", "start"}:
                set_voice_mode("on")
                await self.send_message("🎙️ Voice listening resumed (Always-On with Read-Back Gate), sir.", chat_id=chat_id)
            elif arg in {"ptt", "push", "hotkey"}:
                set_voice_mode("ptt")
                await self.send_message(f"🎯 Push-to-Talk mode active (hold {get_ptt_hotkey().upper()} to speak), sir.", chat_id=chat_id)
            else:
                mode = get_voice_mode()
                label = {
                    "on": "🟢 ACTIVE (Always-On)",
                    "ptt": f"🎯 PUSH-TO-TALK ({get_ptt_hotkey().upper()})",
                    "off": "🔇 PAUSED (Chat-Only)",
                }.get(mode, mode)
                await self.send_message(f"Voice Gateway status: {label}", chat_id=chat_id)
            return

        if lower_cmd in {"/stop", "/cancel"}:
            from jarvis.core.task_engine import task_engine
            from jarvis.core.plan_gate import plan_gate
            stopped = task_engine.cancel_all()
            latest_plan = plan_gate.get_latest()
            if latest_plan:
                plan_gate.cancel_plan(latest_plan.plan_id)
            await self.send_message(
                f"Cancelled {stopped} active workflow task(s), sir." if stopped else "Cancelled pending actions cleanly, sir.",
                chat_id=chat_id,
            )
            return

        if lower_cmd.startswith("/cancel "):
            from jarvis.core.plan_gate import plan_gate
            from jarvis.core.task_engine import task_engine
            tid = text.split(maxsplit=1)[1].strip()
            if tid.startswith("plan_"):
                ok = plan_gate.cancel_plan(tid)
                await self.send_message(f"❌ Cancelled plan '{tid}', sir." if ok else f"Plan '{tid}' not found.", chat_id=chat_id)
            else:
                ok = task_engine.cancel_task(tid)
                await self.send_message(f"❌ Cancelled task '{tid}', sir." if ok else f"Task '{tid}' not active.", chat_id=chat_id)
            return

        if lower_cmd.startswith("/edit"):
            from jarvis.core.plan_gate import plan_gate
            rest = text[5:].strip()
            if not rest:
                await self.send_message("Usage: '/edit <changes>' or '/edit <plan_id> <changes>', sir.", chat_id=chat_id)
                return
            parts = rest.split(maxsplit=1)
            if parts[0].startswith("plan_") and len(parts) > 1:
                pid, revision = parts[0], parts[1]
            else:
                latest = plan_gate.get_latest()
                if not latest:
                    await self.send_message("No active pending plan to edit right now, sir.", chat_id=chat_id)
                    return
                pid, revision = latest.plan_id, rest
            revised = await plan_gate.revise_plan(pid, revision)
            if not revised:
                await self.send_message(f"Plan '{pid}' not found or expired, sir.", chat_id=chat_id)
            else:
                await self.send_plan_prompt(revised, chat_id=chat_id)
            return

        if lower_cmd == "/tasks":
            from jarvis.core.task_engine import task_engine
            runs = task_engine.get_active_summary()
            if not runs:
                await self.send_message("No active autonomous workflows running right now, sir.", chat_id=chat_id)
            else:
                lines = ["Active autonomous tasks, sir:"]
                for r in runs:
                    lines.append(f"• [{r['task_id']}] {r['goal']} — {r['completed']}/{r['total']} ({r['progress']})")
                await self.send_message("\n".join(lines), chat_id=chat_id)
            return

        if lower_cmd.startswith("/pause"):
            from jarvis.core.task_engine import task_engine
            parts = text.split(maxsplit=1)
            tid = parts[1].strip() if len(parts) > 1 else ""
            ok = task_engine.pause_task(tid) if tid else False
            await self.send_message(f"Paused task '{tid}', sir." if ok else "Specify valid running '/pause <task_id>', sir.", chat_id=chat_id)
            return

        if lower_cmd.startswith("/resume"):
            from jarvis.core.task_engine import task_engine
            parts = text.split(maxsplit=1)
            tid = parts[1].strip() if len(parts) > 1 else ""
            ok = task_engine.resume_task(tid) if tid else False
            await self.send_message(f"Resumed task '{tid}', sir." if ok else "Specify valid paused '/resume <task_id>', sir.", chat_id=chat_id)
            return

        if lower_cmd.startswith("/confirm"):
            from jarvis.core.task_engine import task_engine
            from jarvis.core.authority_policy import authority_policy
            from jarvis.core.plan_gate import plan_gate
            from jarvis.browser.cdp_bridge import browser_bridge
            parts = text.split(maxsplit=1)
            tid = parts[1].strip() if len(parts) > 1 else ""
            if tid.startswith("plan_") or not tid:
                target_plan = plan_gate.pop_plan(tid) if tid else plan_gate.get_latest()
                if target_plan:
                    if not tid:
                        plan_gate.pop_plan(target_plan.plan_id)
                    await self.send_message(f"⏳ Executing approved plan [{target_plan.plan_id}], sir...", chat_id=chat_id)
                    exec_res = await self.kernel.execute(
                        target_plan.effective_input,
                        channel="telegram",
                        bypass_plan_gate=True,
                    )
                    await self._deliver_kernel_result(exec_res, chat_id=chat_id, allow_links=_user_requested_links(target_plan.effective_input))
                    return
            if tid.startswith("sys_"):
                sys_res = await authority_policy.execute_confirmed(tid)
                await self.send_message(
                    sys_res if sys_res is not None else f"No matching system confirmation '{tid}' found, sir.",
                    chat_id=chat_id,
                )
                return
            pending = task_engine.pop_pending_confirmation(tid) if tid else None
            if not pending:
                await self.send_message("No matching pending confirmation found, sir. Specify '/confirm <task_id>'.", chat_id=chat_id)
                return
            await browser_bridge.perform_action(pending["action"], target=pending["target"], url_hint=pending.get("url_hint", ""), wait_ms=900)
            await self.send_message(f"Confirmed and executed: {pending['description']}, sir.", chat_id=chat_id)
            return

        if lower_cmd.startswith("/rollback"):
            from jarvis.core.authority_policy import snapshot_manager
            parts = text.split(maxsplit=1)
            snap_id = parts[1].strip() if len(parts) > 1 else None
            res = snapshot_manager.rollback_last(snapshot_id=snap_id)
            await self.send_message(f"↩️ {res['summary']}", chat_id=chat_id)
            return

        if lower_cmd.startswith("/sovereign"):
            from jarvis.core.authority_policy import authority_policy
            parts = text.split(maxsplit=1)
            arg = parts[1].strip().lower() if len(parts) > 1 else "15"
            if arg in {"off", "revoke", "lock", "stop"}:
                authority_policy.revoke_sovereign_session()
                await self.send_message("🔒 Level-3 Sovereign session locked back to standard confirmation gate, sir.", chat_id=chat_id)
            else:
                mins = int(arg) if arg.isdigit() else 15
                authority_policy.grant_sovereign_session(minutes=mins)
                await self.send_message(f"🛡️ Sovereign Admin session granted for {mins} minute(s), sir.", chat_id=chat_id)
            return
        if lower_cmd == "/screen":
            jpeg = _capture_desktop_jpeg()
            await self.send_photo(jpeg, caption="📸 Workstation screen capture, sir.", chat_id=chat_id)
            return

        if lower_cmd == "/inspect":
            from jarvis.tools.screen_inspector import inspect_desktop_state
            summary = await inspect_desktop_state()
            jpeg = _capture_desktop_jpeg()
            await self.send_photo(jpeg, caption=f"👁️ {summary}", chat_id=chat_id)
            return

        if lower_cmd in ["/windows", "/apps"]:
            from jarvis.tools.window_tool import get_all_active_windows
            wins = get_all_active_windows()
            if not wins:
                await self.send_message("No open or active application windows detected, sir.", chat_id=chat_id)
            else:
                lines = ["🖥️ Active windows and applications on your workstation, sir:"]
                for w in wins:
                    lines.append(f"• {w['title']} — [{w['state']}]")
                await self.send_message("\n".join(lines), chat_id=chat_id)
            return

        if lower_cmd == "/memories" or lower_cmd.startswith("/memories "):
            from jarvis.core.memory import memory_manager
            parts = text.split(maxsplit=1)
            limit = 30
            if len(parts) == 2 and parts[1].strip().isdigit():
                limit = max(1, min(int(parts[1].strip()), 100))
            memories = memory_manager.list_memories(limit=limit)
            if not memories:
                reply = "There are no stored memories, sir."
            else:
                lines = [f"Stored memories ({len(memories)}), sir:"]
                for m in memories:
                    cat = m.get("category", "general")
                    clean_content = sanitize_user_reply(str(m.get("content", "")), allow_links=False)
                    lines.append(f"- [{cat}] {m['key']}: {clean_content}")
                reply = "\n".join(lines)[:4000]
            await self.send_message(reply, chat_id=chat_id)
            return

        if lower_cmd == "/forget" or lower_cmd.startswith("/forget "):
            from jarvis.core.memory import memory_manager
            parts = text.split(maxsplit=1)
            key = parts[1].strip() if len(parts) == 2 else ""
            if not key:
                await self.send_message("Usage: /forget <key>, sir.", chat_id=chat_id)
            else:
                deleted = memory_manager.delete_memory(key)
                if deleted:
                    await self.send_message(f"Deleted memory '{key}', sir.", chat_id=chat_id)
                else:
                    await self.send_message(f"No stored memory found for key '{key}', sir.", chat_id=chat_id)
            return

        if lower_cmd == "/reset":
            self.kernel.reset_session()
            await self.send_message("Session memory reset, sir. Standing by for your command.", chat_id=chat_id)
            return

        # Phase 4 Academic Controls
        if lower_cmd.startswith("/class"):
            subcmd = text.split(maxsplit=1)[1].lower() if len(text.split()) > 1 else "status"
            if subcmd in ["on", "start"]:
                def on_alert(utterance: str):
                    alert_jpeg = _capture_desktop_jpeg()
                    msg = f"🚨 CẢNH BÁO LỚP HỌC KHẨN CẤP, Thưa ngài!\nNgài vừa được gọi tên trong lớp:\n💬 \"{utterance}\""
                    if hasattr(self, "_loop") and self._loop and self._loop.is_running():
                        asyncio.run_coroutine_threadsafe(self.send_photo(alert_jpeg, caption=msg, chat_id=chat_id), self._loop)
                    else:
                        asyncio.run(self.send_photo(alert_jpeg, caption=msg, chat_id=chat_id))

                meeting_monitor.on_trigger_detected = on_alert
                started = meeting_monitor.start()
                status_str = "đã kích hoạt" if started else "đã đang hoạt động"
                await self.send_message(f"🎧 Giám sát lớp học {status_str}, thưa ngài. Đang theo dõi tên của ngài.", chat_id=chat_id)
                return

            elif subcmd in ["off", "stop"]:
                stopped = meeting_monitor.stop()
                status_str = "đã tạm dừng" if stopped else "đang ở trạng thái nghỉ"
                await self.send_message(f"Giám sát lớp học {status_str}, thưa ngài.", chat_id=chat_id)
                return

            else:
                state = "🟢 ĐANG CHẠY" if meeting_monitor.is_active() else "⚪ ĐÃ DỪNG"
                await self.send_message(f"Trạng thái giám sát lớp học: {state}\nCách dùng: /class on | /class off", chat_id=chat_id)
                return

        if lower_cmd.startswith("/solve"):
            problem = text[6:].strip()
            if not problem:
                await self.send_message("Vui lòng cung cấp đề bài cần giải, thưa ngài. Ví dụ: `/solve write a function to reverse a linked list`", chat_id=chat_id)
                return
            await self.send_message("🧠 Đang phân tích và tạo lời giải đã xác minh trong môi trường sandbox, thưa ngài...", chat_id=chat_id)
            res = await solve_programming_assignment(problem)
            status_emoji = "✅" if res["success"] else "⚠️"
            reply_msg = (
                f"{status_emoji} Đã giải xong bài tập ({res['attempts']} lần thử):\n\n"
                f"```python\n{res['code'][:3500]}\n```\n\n"
                f"• Đầu ra: {res['stdout'][:200] if res['stdout'] else 'Không có stdout'}\n"
                f"• Đường dẫn lưu: {res['saved_path']}"
            )
            await self.send_message(reply_msg, chat_id=chat_id)
            return

        if lower_cmd.startswith("/say_class"):
            msg_to_speak = text[10:].strip()
            if not msg_to_speak:
                await self.send_message("Vui lòng cung cấp nội dung cần phát biểu vào lớp học, thưa ngài.", chat_id=chat_id)
                return
            await self.send_message(f"🎙️ Đang phát biểu vào lớp học: '{msg_to_speak}'", chat_id=chat_id)
            success = await speak_to_meeting(msg_to_speak)
            status_text = "Đã phát biểu xong, thưa ngài." if success else "Không thể định tuyến âm thanh vào cuộc họp, thưa ngài."
            await self.send_message(status_text, chat_id=chat_id)
            return

        # Stream live status and progressive text updates cleanly on Telegram
        stream_msg_id: Optional[int] = None
        stream_buffer = ""
        last_edit_ts = 0.0
        last_pushed_text = ""
        allow_links = _user_requested_links(text)

        async def _push_telegram_edit(new_text: str, force: bool = False):
            nonlocal stream_msg_id, last_edit_ts, last_pushed_text
            clean_txt = sanitize_user_reply(new_text, allow_links=allow_links)[:4000]
            if not clean_txt or clean_txt == last_pushed_text:
                return
            now = asyncio.get_running_loop().time()
            if not force and (now - last_edit_ts) < 0.9:
                return
            last_edit_ts = now
            try:
                if stream_msg_id is None:
                    res = await client.post(
                        f"{self.api_url}/sendMessage",
                        json={"chat_id": chat_id, "text": clean_txt},
                    )
                    if res.status_code == 200:
                        stream_msg_id = res.json().get("result", {}).get("message_id")
                        last_pushed_text = clean_txt
                else:
                    res = await client.post(
                        f"{self.api_url}/editMessageText",
                        json={"chat_id": chat_id, "message_id": stream_msg_id, "text": clean_txt},
                    )
                    if res.status_code == 200:
                        last_pushed_text = clean_txt
            except Exception as e:
                logger.debug(f"Telegram stream update note: {e}")

        async def _on_status(status_text: str):
            await _push_telegram_edit(f"⏳ {status_text}", force=True)

        async def _on_token(tok: str):
            nonlocal stream_buffer
            stream_buffer += tok
            if len(stream_buffer) >= 24:
                await _push_telegram_edit(stream_buffer, force=False)

        result = await self.kernel.execute(
            text,
            channel="telegram",
            on_token=_on_token,
            on_status=_on_status,
        )
        if result.status == "awaiting_plan_approval" and result.pending_plan_id:
            from jarvis.core.plan_gate import plan_gate
            plan = plan_gate.get_plan(result.pending_plan_id)
            if plan:
                if stream_msg_id is not None:
                    try:
                        await client.post(f"{self.api_url}/deleteMessage", json={"chat_id": chat_id, "message_id": stream_msg_id})
                    except Exception:
                        pass
                await self.send_plan_prompt(plan, chat_id=chat_id)
                return

        await self._deliver_kernel_result(
            result,
            chat_id=chat_id,
            allow_links=allow_links,
            stream_msg_id=stream_msg_id,
            push_edit_fn=_push_telegram_edit,
        )

    async def _deliver_kernel_result(
        self,
        result,
        chat_id: str,
        allow_links: bool,
        stream_msg_id: Optional[int] = None,
        push_edit_fn=None,
    ) -> None:
        final_clean_text = sanitize_user_reply(result.text_response, allow_links=allow_links)
        if result.tool_executed in [
            "play_media",
            "interact_screen",
            "control_window",
            "browser_search",
            "execute_autonomous_workflow",
            "browser_act",
            "browser_execute_batch",
        ]:
            await asyncio.sleep(0.35)
            jpeg = capture_desktop_jpeg_if_valid()
            caption = f"✅ {final_clean_text}"
            if stream_msg_id is not None and push_edit_fn is not None:
                await push_edit_fn(final_clean_text, force=True)
                if jpeg is not None:
                    await self.send_photo(jpeg, caption="📸 Updated screen state, sir.", chat_id=chat_id)
            else:
                if jpeg is not None:
                    await self.send_photo(jpeg, caption=caption, chat_id=chat_id)
                else:
                    await self.send_message(final_clean_text, chat_id=chat_id)
        else:
            if stream_msg_id is not None and push_edit_fn is not None:
                await push_edit_fn(final_clean_text, force=True)
            else:
                await self.send_message(final_clean_text, chat_id=chat_id)

    async def send_plan_prompt(self, plan, chat_id: Optional[str] = None) -> bool:
        """Sends a concise 3-5 line Plan-Before-Execute / Voice Read-Back card with 1-tap inline buttons."""
        target_id = chat_id or self.authorized_chat_id
        if not self.api_url or not target_id or plan is None:
            return False
        lines = []
        if plan.heard_transcript:
            lines.append(f"🎙️ Tôi nghe được: \"{plan.heard_transcript}\"")
        lines.append(f"📋 Kế hoạch dự kiến [{plan.plan_id}]:")
        lines.append(plan.plan_summary)
        body = "\n".join(lines)[:3900]
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.post(
                    f"{self.api_url}/sendMessage",
                    json={
                        "chat_id": target_id,
                        "text": body,
                        "reply_markup": {
                            "inline_keyboard": [[
                                {"text": "✅ Duyệt & Chạy", "callback_data": f"plan_approve:{plan.plan_id}"},
                                {"text": "✏️ Sửa kế hoạch", "callback_data": f"plan_edit:{plan.plan_id}"},
                                {"text": "❌ Hủy", "callback_data": f"plan_cancel:{plan.plan_id}"},
                            ]]
                        },
                    },
                )
                return res.status_code == 200
        except Exception as e:
            logger.error(f"Failed to send plan confirmation card: {e}")
            return False

    async def _dispatch_message_task(self, message: Dict[str, Any]):
        """Runs a single Telegram command in its own HTTP client task so concurrent commands never stall polling."""
        try:
            async with httpx.AsyncClient(timeout=20.0) as msg_client:
                await self._handle_message(msg_client, message)
        except Exception as msg_err:
            logger.error(f"Error handling concurrent Telegram message: {msg_err}")

    async def send_confirm_prompt(self, text: str, task_id: str, chat_id: Optional[str] = None) -> bool:
        """Sends a Tier-2 confirmation message with inline Confirm / Cancel buttons."""
        target_id = chat_id or self.authorized_chat_id
        if not self.api_url or not target_id:
            return False
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.post(
                    f"{self.api_url}/sendMessage",
                    json={
                        "chat_id": target_id,
                        "text": text,
                        "reply_markup": {
                            "inline_keyboard": [[
                                {"text": "✅ Xác nhận", "callback_data": f"confirm:{task_id}"},
                                {"text": "❌ Hủy", "callback_data": f"cancel:{task_id}"},
                            ]]
                        },
                    },
                )
                return res.status_code == 200
        except Exception as e:
            logger.error(f"Failed to send inline confirm prompt: {e}")
            return False

    async def _handle_callback_query(self, client: httpx.AsyncClient, cb: Dict[str, Any]):
        """Handles inline Telegram button presses (confirm:<id>, cancel:<id>, pause:<id>, resume:<id>)."""
        cb_id = cb.get("id", "")
        chat_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))
        data = (cb.get("data") or "").strip()
        if not chat_id or chat_id != self.authorized_chat_id:
            return

        reply_note = "Processed."
        if ":" in data:
            verb, tid = data.split(":", 1)
            from jarvis.core.task_engine import task_engine
            from jarvis.core.authority_policy import authority_policy, snapshot_manager
            from jarvis.core.plan_gate import plan_gate
            from jarvis.browser.cdp_bridge import browser_bridge
            if verb == "trace_retry":
                from jarvis.core.task_tracer import task_tracer
                tr = task_tracer.get(tid)
                if not tr:
                    reply_note = f"Trace '{tid}' not found."
                else:
                    try:
                        await client.post(
                            f"{self.api_url}/answerCallbackQuery",
                            json={"callback_query_id": cb_id, "text": f"Đang chạy lại {tid}..."},
                        )
                    except Exception:
                        pass
                    await self.send_message(f"🔁 Đang chạy lại tác vụ [{tid}]: '{tr.user_input[:80]}', thưa ngài...", chat_id=chat_id)
                    replay_res = await self.kernel.execute(tr.user_input, channel="telegram", bypass_plan_gate=True)
                    await self._deliver_kernel_result(
                        replay_res,
                        chat_id=chat_id,
                        allow_links=_user_requested_links(tr.user_input),
                    )
                    return
            elif verb == "plan_approve":
                plan = plan_gate.pop_plan(tid)
                if not plan:
                    reply_note = "Plan already executed or expired."
                else:
                    try:
                        await client.post(
                            f"{self.api_url}/answerCallbackQuery",
                            json={"callback_query_id": cb_id, "text": f"Đang thực thi {tid}..."},
                        )
                    except Exception:
                        pass
                    await self.send_message(f"⏳ Đang thực thi kế hoạch [{tid}], thưa ngài...", chat_id=chat_id)
                    exec_res = await self.kernel.execute(
                        plan.effective_input,
                        channel="telegram",
                        bypass_plan_gate=True,
                    )
                    await self._deliver_kernel_result(
                        exec_res,
                        chat_id=chat_id,
                        allow_links=_user_requested_links(plan.effective_input),
                    )
                    return
            elif verb == "plan_edit":
                if plan_gate.get_plan(tid):
                    self._awaiting_plan_edit[chat_id] = tid
                    reply_note = f"✏️ Ngài hãy nhắn nội dung chỉnh sửa cho kế hoạch [{tid}] ở tin nhắn tiếp theo."
                else:
                    reply_note = "Plan expired; please send the new instruction directly."
            elif verb == "plan_cancel":
                ok = plan_gate.cancel_plan(tid)
                reply_note = f"❌ Đã hủy kế hoạch {tid}, thưa ngài." if ok else "Plan already handled or expired."
            elif verb == "confirm":
                if tid.startswith("sys_"):
                    sys_res = await authority_policy.execute_confirmed(tid)
                    reply_note = f"✅ {sys_res}" if sys_res is not None else "System confirmation already handled or expired."
                else:
                    pending = task_engine.pop_pending_confirmation(tid)
                    if pending:
                        await browser_bridge.perform_action(pending["action"], target=pending["target"], url_hint=pending.get("url_hint", ""), wait_ms=900)
                        reply_note = f"✅ Confirmed & executed: {pending['description']}, sir."
                    else:
                        reply_note = "Pending confirmation already handled or expired."
            elif verb == "cancel":
                if tid.startswith("sys_"):
                    reply_note = f"❌ Cancelled {tid}." if authority_policy.cancel_confirmed(tid) else "Confirmation already handled."
                else:
                    ok = task_engine.cancel_task(tid)
                    reply_note = f"❌ Cancelled task {tid}." if ok else "Task already finished."
            elif verb == "rollback":
                rb = snapshot_manager.rollback_last(snapshot_id=tid or None)
                reply_note = f"↩️ {rb['summary']}"
            elif verb == "pause":
                reply_note = f"⏸ Paused {tid}." if task_engine.pause_task(tid) else "Task not running."
            elif verb == "resume":
                reply_note = f"▶ Resumed {tid}." if task_engine.resume_task(tid) else "Task not paused."

        try:
            await client.post(f"{self.api_url}/answerCallbackQuery", json={"callback_query_id": cb_id, "text": reply_note[:180]})
            await self.send_message(reply_note, chat_id=chat_id)
        except Exception:
            pass

    async def start_polling(self, stop_event: asyncio.Event):
        """Continuous, self-healing long-polling loop with automatic network reconnection."""
        if not self.token:
            logger.info("Telegram Bot token not configured. Telegram Gateway disabled.")
            return

        self._loop = asyncio.get_running_loop()
        logger.info("🌐 Telegram Gateway starting polling...")
        offset = 0

        # Wire proactive scheduler alerts to Telegram
        try:
            from jarvis.core.scheduler import scheduler_manager
            async def _on_sched_alert(alert_text: str):
                if self.authorized_chat_id:
                    await self.send_message(f"⏰ {alert_text}")
            scheduler_manager.on_reminder_fired = _on_sched_alert
        except Exception:
            pass

        while not stop_event.is_set():
            try:
                async with httpx.AsyncClient(timeout=35.0) as client:
                    # 1. Verify bot identity with persistent retry
                    connected = False
                    while not stop_event.is_set() and not connected:
                        try:
                            res = await client.get(f"{self.api_url}/getMe")
                            if res.status_code == 200:
                                bot_info = res.json().get("result", {})
                                logger.info(f"✅ Telegram Gateway connected as @{bot_info.get('username')}")
                                connected = True
                            elif res.status_code in [401, 404]:
                                logger.error(f"Invalid TELEGRAM_BOT_TOKEN ({res.status_code}). Please verify token in .env.")
                                await asyncio.sleep(10.0)
                            else:
                                logger.warning(f"Telegram returned status {res.status_code}. Retrying in 5s...")
                                await asyncio.sleep(5.0)
                        except (httpx.NetworkError, httpx.TimeoutException) as net_err:
                            logger.warning(f"Network offline or Telegram unreachable: {net_err}. Retrying in 5s...")
                            await asyncio.sleep(5.0)
                        except asyncio.CancelledError:
                            return
                        except Exception as e:
                            logger.error(f"Telegram connection error: {e}. Retrying in 5s...")
                            await asyncio.sleep(5.0)

                    if not connected or stop_event.is_set():
                        break

                    # 2. Continuous non-blocking long polling loop
                    active_tasks: set[asyncio.Task] = set()
                    while not stop_event.is_set():
                        try:
                            payload = {"offset": offset, "timeout": 25}
                            resp = await client.get(f"{self.api_url}/getUpdates", params=payload)
                            if resp.status_code == 200:
                                updates = resp.json().get("result", [])
                                for update in updates:
                                    offset = max(offset, update["update_id"] + 1)
                                    if "message" in update:
                                        task = asyncio.create_task(self._dispatch_message_task(update["message"]))
                                        active_tasks.add(task)
                                        task.add_done_callback(active_tasks.discard)
                                    elif "callback_query" in update:
                                        cb_task = asyncio.create_task(self._handle_callback_query(client, update["callback_query"]))
                                        active_tasks.add(cb_task)
                                        cb_task.add_done_callback(active_tasks.discard)
                            elif resp.status_code == 409:
                                logger.warning("Telegram conflict detected (another instance running). Waiting 5s...")
                                await asyncio.sleep(5.0)
                            elif resp.status_code in [500, 502, 503, 504]:
                                logger.warning(f"Telegram server error ({resp.status_code}). Backing off 5s...")
                                await asyncio.sleep(5.0)
                            else:
                                await asyncio.sleep(2.0)

                        except (httpx.TimeoutException, asyncio.TimeoutError):
                            # Normal long-polling timeout when no messages received
                            continue
                        except (httpx.NetworkError, httpx.RemoteProtocolError) as net_err:
                            logger.debug(f"Temporary network disruption: {net_err}. Reconnecting session...")
                            await asyncio.sleep(3.0)
                            break  # Break inner loop to recreate client session cleanly
                        except asyncio.CancelledError:
                            raise
                        except Exception as poll_err:
                            logger.warning(f"Telegram polling retry: {poll_err}")
                            await asyncio.sleep(2.0)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Telegram gateway session error: {e}. Reinitializing in 5s...")
                await asyncio.sleep(5.0)

        logger.info("Telegram Gateway stopped.")
