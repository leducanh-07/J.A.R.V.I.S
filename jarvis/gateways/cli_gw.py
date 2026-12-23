"""
J.A.R.V.I.S. 3.x PC CLI Chat Gateway
Primary text interface for local workstation task submission alongside Telegram,
supporting Plan-Before-Execute approval/editing, Sovereign admin toggles, and rollback.
"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
from typing import Any, Callable, Dict, Optional

from jarvis.core.authority_policy import authority_policy, snapshot_manager
from jarvis.core.kernel import AgentKernel
from jarvis.core.plan_gate import plan_gate
from jarvis.core.task_engine import task_engine
from jarvis.gateways.voice_gw import (
    get_ptt_hotkey,
    get_voice_mode,
    is_voice_enabled,
    set_voice_mode,
)

logger = logging.getLogger("jarvis.gateways.cli")

def _clean_stream_token(tok: str) -> str:
    """Cleans a single streamed LLM token without stripping inter-word leading/trailing spaces."""
    text = re.sub(r"Traceback \(most recent call last\):.*", "", str(tok), flags=re.S)
    text = re.sub(r"\[Tool:.*?\]", "", text, flags=re.I | re.S)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?\b|\[\d{2}:\d{2}:\d{2}\]", "", text)
    return text


def _clean_terminal_text(text: str, single_line: bool = False) -> str:
    text = re.sub(r"Traceback \(most recent call last\):.*", "", str(text), flags=re.S)
    text = re.sub(r"\[Tool:.*?\]", "", text, flags=re.I | re.S)
    text = re.sub(r"\{[^{}]*\}", "", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?\b|\[\d{2}:\d{2}:\d{2}\]", "", text)
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    return (lines[0] if lines else "") if single_line else "\n".join(lines)


async def handle_cli_command(
    kernel: AgentKernel,
    user_input: str,
    on_token: Optional[Callable[[str], Any]] = None,
    on_status: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """
    Processes a single PC CLI text line or slash/approval command.
    Returns a structured dict for both interactive printing and automated unit tests.
    """
    raw = (user_input or "").strip()
    if not raw:
        return {"action": "empty", "text": ""}

    low = raw.lower()
    if low in {"/help", "help", "?"}:
        help_txt = (
            "CLI Chat-First Commands:\n"
            "  y / yes / ok / /confirm [id]  - Approve pending plan or system action\n"
            "  /edit [id] <changes>          - Revise the pending plan before execution\n"
            "  n / /cancel [id]              - Cancel pending plan or active workflows\n"
            "  /rollback [snap_id]           - Undo last file/Registry change\n"
            "  /sovereign [15|off]           - Toggle temporary Level-3 admin unlock\n"
            "  /voice [on|off|ptt|status]    - Enable/pause/PTT voice listening\n"
            "  /history [N]                  - Show recent execution traces\n"
            "  /retry [trace_id] [changes]   - Replay a previous task\n"
            "  /router [local|hybrid|status] - Switch local vs hybrid Tier-2 planner\n"
            "  /tasks                        - Show active autonomous tasks\n"
            "  /dryrun <text>                - Preview Fast-Path or LLM routing\n"
            "  /memories                     - List stored memories\n"
            "  /forget <key>                 - Delete a stored memory\n"
            "  /reset                        - Reset conversation history"
        )
        return {"action": "help", "text": help_txt}

    match = re.fullmatch(r"/dryrun(?:\s+(.*))?", raw, flags=re.I | re.S)
    if match:
        text = (match.group(1) or "").strip()
        if not text:
            return {"action":"dryrun", "text":"Usage: /dryrun <text>"}
        try:
            from jarvis.core.kernel import _try_fast_path_dispatch
            route = _try_fast_path_dispatch(text)
        except Exception:
            route = None
        return {"action":"dryrun", "text":f"This would use the {'Fast-Path' if route else 'LLM'} route."}
    if low == "/memories":
        from jarvis.core.memory import memory_manager
        store = getattr(kernel, "memory_manager", None) or memory_manager
        try:
            rows = store.list_memories() if hasattr(store, "list_memories") else store.get_top_memories(limit=50)
            return {"action":"memories", "text":_clean_terminal_text("\n".join(f"{x.get('key', '')}: {x.get('content', '')}" for x in rows) or "No stored memories.")}
        except Exception:
            return {"action":"memories", "text":"Memory listing is unavailable."}
    match = re.fullmatch(r"/forget(?:\s+(.*))?", raw, flags=re.I | re.S)
    if match:
        key = (match.group(1) or "").strip()
        from jarvis.core.memory import memory_manager
        store = getattr(kernel, "memory_manager", None) or memory_manager
        if not key:
            return {"action":"forget", "text":"Usage: /forget <key>"}
        try:
            ok = store.delete_memory(key) if hasattr(store, "delete_memory") else False
            return {"action":"forget", "text":"Memory deleted." if ok else "Memory key not found or deletion unavailable."}
        except Exception:
            return {"action":"forget", "text":"Memory deletion is unavailable."}

    if low == "/reset":
        kernel.reset_session()
        return {"action": "reset", "text": "Session memory reset, sir."}

    if low.startswith("/router"):
        from jarvis.core.model_router import model_router
        parts = low.split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else "status"
        if arg in {"local", "hybrid"}:
            mode = model_router.set_mode(arg)
            cred = "cloud key ready" if model_router.has_cloud_credentials() else "no cloud key (local fallback)"
            return {"action": "router", "mode": mode, "text": f"ModelRouter set to '{mode.upper()}' ({cred}), sir."}
        cred = "configured" if model_router.has_cloud_credentials() else "not configured"
        return {"action": "router", "mode": model_router.get_mode(), "text": f"ModelRouter: {model_router.get_mode().upper()} (Cloud key: {cred})"}

    if low.startswith("/history"):
        from jarvis.core.task_tracer import task_tracer
        parts = low.split(maxsplit=1)
        limit = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdigit() else 8
        return {"action": "history", "text": task_tracer.format_history(limit=limit)}

    if low.startswith("/retry"):
        from jarvis.core.task_tracer import task_tracer
        rest = raw[6:].strip()
        parts = rest.split(maxsplit=1) if rest else []
        tid = parts[0].strip() if parts else ""
        override = parts[1].strip() if len(parts) > 1 else ""
        trace = task_tracer.get(tid) if tid else (task_tracer.recent(limit=1)[0] if task_tracer.recent(limit=1) else None)
        if not trace:
            return {"action": "retry_missing", "text": "No matching trace found to retry, sir."}
        replay_prompt = f"{trace.user_input}\n[User refinement: {override}]" if override else trace.user_input
        res = await kernel.execute(
            replay_prompt,
            channel="cli",
            on_token=on_token,
            on_status=on_status,
            bypass_plan_gate=(not bool(override)),
        )
        return {"action": "trace_retried", "trace_id": trace.trace_id, "result": res, "text": res.text_response}

    if low in {"/tasks", "/task"}:
        runs = task_engine.get_active_summary()
        if not runs:
            return {"action": "tasks", "text": "No active autonomous workflows running right now, sir."}
        lines = ["Active autonomous tasks:"]
        for r in runs:
            lines.append(f"• [{r['task_id']}] {r['goal']} — {r['completed']}/{r['total']} ({r['progress']})")
        return {"action": "tasks", "text": "\n".join(lines)}

    if low.startswith("/rollback"):
        parts = raw.split(maxsplit=1)
        snap_id = parts[1].strip() if len(parts) > 1 else None
        rb = snapshot_manager.rollback_last(snapshot_id=snap_id)
        return {"action": "rollback", "ok": rb.get("ok", False), "text": rb["summary"]}

    if low.startswith("/sovereign"):
        parts = low.split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else "15"
        if arg in {"off", "revoke", "lock", "stop"}:
            authority_policy.revoke_sovereign_session()
            return {"action": "sovereign", "active": False, "text": "Level-3 Sovereign session locked, sir."}
        mins = int(arg) if arg.isdigit() else 15
        authority_policy.grant_sovereign_session(minutes=mins)
        return {"action": "sovereign", "active": True, "text": f"Sovereign Admin session granted for {mins}m, sir."}

    if low.startswith("/voice"):
        parts = low.split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else "status"
        if arg in {"off", "disable", "mute", "stop"}:
            set_voice_mode("off")
            return {"action": "voice", "mode": "off", "enabled": False, "text": "Voice listening paused (Chat-Only mode active), sir."}
        if arg in {"on", "enable", "start"}:
            set_voice_mode("on")
            return {"action": "voice", "mode": "on", "enabled": True, "text": "Voice listening resumed (Always-On), sir."}
        if arg in {"ptt", "push", "hotkey"}:
            set_voice_mode("ptt")
            return {"action": "voice", "mode": "ptt", "enabled": True, "text": f"Push-to-Talk mode active (hold {get_ptt_hotkey().upper()} to speak), sir."}
        mode = get_voice_mode()
        return {
            "action": "voice",
            "mode": mode,
            "enabled": is_voice_enabled(),
            "text": f"Voice Gateway: {mode.upper()} (PTT hotkey: {get_ptt_hotkey().upper()})",
        }

    # Pending Plan / Authority confirmation shortcuts
    pending_cli = plan_gate.get_latest()
    if low in {"y", "yes", "ok", "duyệt"} and pending_cli:
        plan_gate.pop_plan(pending_cli.plan_id)
        res = await kernel.execute(
            pending_cli.effective_input,
            channel="cli",
            on_token=on_token,
            on_status=on_status,
            bypass_plan_gate=True,
        )
        return {"action": "plan_approved", "plan_id": pending_cli.plan_id, "result": res, "text": res.text_response}

    if low in {"n", "no", "hủy"} and pending_cli:
        plan_gate.cancel_plan(pending_cli.plan_id)
        return {"action": "plan_cancelled", "plan_id": pending_cli.plan_id, "text": f"Cancelled plan '{pending_cli.plan_id}', sir."}

    if low.startswith("/confirm"):
        parts = raw.split(maxsplit=1)
        tid = parts[1].strip() if len(parts) > 1 else ""
        if tid.startswith("sys_"):
            sys_out = await authority_policy.execute_confirmed(tid)
            return {"action": "sys_confirmed", "text": sys_out or f"Confirmation '{tid}' not found, sir."}
        plan = plan_gate.pop_plan(tid) if tid else plan_gate.get_latest()
        if not plan:
            return {"action": "confirm_missing", "text": "No pending plan or confirmation matched that ID, sir."}
        if not tid:
            plan_gate.pop_plan(plan.plan_id)
        res = await kernel.execute(
            plan.effective_input,
            channel="cli",
            on_token=on_token,
            on_status=on_status,
            bypass_plan_gate=True,
        )
        return {"action": "plan_approved", "plan_id": plan.plan_id, "result": res, "text": res.text_response}

    if low.startswith("/cancel"):
        parts = raw.split(maxsplit=1)
        tid = parts[1].strip() if len(parts) > 1 else ""
        if not tid:
            stopped = task_engine.cancel_all()
            if pending_cli:
                plan_gate.cancel_plan(pending_cli.plan_id)
            return {"action": "cancelled", "text": f"Cancelled {stopped} active task(s) and cleared pending plans, sir."}
        if tid.startswith("plan_"):
            ok = plan_gate.cancel_plan(tid)
            return {"action": "cancelled", "text": f"Cancelled plan '{tid}', sir." if ok else f"Plan '{tid}' not found."}
        if tid.startswith("sys_"):
            ok = authority_policy.cancel_confirmed(tid)
            return {"action": "cancelled", "text": f"Cancelled '{tid}', sir." if ok else f"Confirmation '{tid}' not found."}
        ok = task_engine.cancel_task(tid)
        return {"action": "cancelled", "text": f"Cancelled task '{tid}', sir." if ok else f"Task '{tid}' not found."}

    if low.startswith("/edit"):
        rest = raw[5:].strip()
        if not rest:
            return {"action": "edit_usage", "text": "Usage: '/edit <changes>' or '/edit <plan_id> <changes>', sir."}
        parts = rest.split(maxsplit=1)
        if parts[0].startswith("plan_") and len(parts) > 1:
            pid, rev = parts[0], parts[1]
        elif pending_cli:
            pid, rev = pending_cli.plan_id, rest
        else:
            return {"action": "edit_missing", "text": "No pending plan available to edit right now, sir."}
        revised = await plan_gate.revise_plan(pid, rev)
        if not revised:
            return {"action": "edit_missing", "text": f"Plan '{pid}' not found or expired, sir."}
        return {"action": "plan_revised", "plan_id": revised.plan_id, "text": revised.format_for_channel("cli")}

    # Regular Chat instruction through AgentKernel (with Plan-Before-Execute when complex)
    result = await kernel.execute(
        raw,
        channel="cli",
        on_token=on_token,
        on_status=on_status,
    )
    return {"action": "kernel", "result": result, "text": result.text_response}


async def run_cli_gateway(kernel: AgentKernel, stop_event: Optional[asyncio.Event] = None):
    """Interactive Chat-First terminal shell sharing state with Telegram and C# HUD."""
    print("=" * 60)
    print("J.A.R.V.I.S. 3.x — CHAT-FIRST COMMAND LINE INTERFACE")
    print("Type English or Vietnamese instructions. '/help' for controls, 'exit' to stop.")
    print("=" * 60)

    loop = asyncio.get_running_loop()

    while stop_event is None or not stop_event.is_set():
        try:
            user_input = await loop.run_in_executor(None, input, "\n[Sir] > ")
            user_input = user_input.strip()
            if not user_input:
                continue
            if user_input.lower() in ["exit", "quit", "q"]:
                print("Farewell, sir.")
                if stop_event is not None:
                    stop_event.set()
                break

            header_printed = False
            

            def _on_status(msg: str):
                print(f"[J.A.R.V.I.S.]: {_clean_terminal_text(msg, single_line=True)[:120]}")

            def _on_token(tok: str):
                nonlocal header_printed
                cleaned = _clean_stream_token(tok)
                if not cleaned:
                    return
                if not header_printed:
                    sys.stdout.write("[J.A.R.V.I.S.]: ")
                    header_printed = True
                sys.stdout.write(cleaned)
                sys.stdout.flush()

            outcome = await handle_cli_command(
                kernel,
                user_input,
                on_token=_on_token,
                on_status=_on_status,
            )
            if header_printed:
                print()
            elif outcome.get("text"):
                print(f"[J.A.R.V.I.S.]: {_clean_terminal_text(outcome['text'])}")

        except (KeyboardInterrupt, EOFError):
            print("\nExiting CLI Gateway.")
            break
        except asyncio.CancelledError:
            break
        except Exception as e:
            print("[J.A.R.V.I.S.]: I could not complete that request, sir.")
