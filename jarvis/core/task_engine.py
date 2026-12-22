"""
J.A.R.V.I.S. 2.0 Hierarchical Goal-DAG & Deterministic Workflow Engine
Executes complex multi-step file-to-browser and cross-app missions by separating
one-time UI discovery/calibration from fast deterministic batch execution,
with Risk Tier governance, kill-switch cancellation, and live HUD/Telegram progress.
"""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from jarvis.browser.cdp_bridge import browser_bridge
from jarvis.core.procedural_memory import procedural_memory
from jarvis.core.tool_registry import registry
from jarvis.perception.file_ingestor import parse_structured_file
from jarvis.schemas.workflow import AutonomousWorkflowSchema

logger = logging.getLogger("jarvis.core.task_engine")


def classify_risk_tier(goal_or_action: str, allow_submit: bool = False) -> int:
    """
    Classifies risk tier:
      0 = Read / Inspect
      1 = Draft / Non-destructive local & web editing
      2 = Irreversible commit (final Submit/Nộp, delete files, external send)
    """
    low = (goal_or_action or "").lower()
    if any(k in low for k in ("delete ", "rm ", "format ", "transfer ", "pay ", "send email", "nộp chính thức", "submit final")):
        return 2 if not allow_submit else 1
    if any(k in low for k in ("inspect", "read", "list", "check", "parse")):
        return 0
    return 1


@dataclass
class TaskRun:
    task_id: str
    goal: str
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    resume_event: asyncio.Event = field(default_factory=asyncio.Event)
    status: str = "running"
    progress_text: str = ""
    completed_units: int = 0
    total_units: int = 0

    def __post_init__(self):
        self.resume_event.set()


class AutonomousTaskEngine:
    """Coordinates general-purpose multi-step workflows across files, Chrome CDP, and Desktop Sidecar."""

    def __init__(self):
        self._active_runs: Dict[str, TaskRun] = {}
        self._pending_confirmations: Dict[str, Dict[str, Any]] = {}

    def _sync_hud_tasks(self) -> None:
        try:
            from jarvis.bridge.win_sidecar import sidecar
            if not sidecar.is_alive():
                return
            runs = list(self._active_runs.values())[:3]
            if not runs:
                sidecar.update_hud(state="ONLINE", tasks_summary="", progress_pct=-2)
                return
            lines = [
                f"[{r.task_id}] {r.goal[:22]} ({r.status}: {r.completed_units}/{r.total_units})"
                for r in runs
            ]
            lead = runs[0]
            pct = int((lead.completed_units * 100) / lead.total_units) if lead.total_units > 0 else -1
            sidecar.update_hud(state="WORKING", progress_pct=pct, tasks_summary=" | ".join(lines))
        except Exception:
            pass

    def get_active_summary(self) -> List[Dict[str, Any]]:
        return [
            {
                "task_id": r.task_id,
                "goal": r.goal,
                "status": r.status,
                "completed": r.completed_units,
                "total": r.total_units,
                "progress": r.progress_text,
            }
            for r in self._active_runs.values()
        ]

    def pause_task(self, task_id: str) -> bool:
        run = self._active_runs.get(task_id)
        if not run or run.cancel_event.is_set():
            return False
        run.resume_event.clear()
        run.status = "paused"
        self._sync_hud_tasks()
        return True

    def resume_task(self, task_id: str) -> bool:
        run = self._active_runs.get(task_id)
        if not run or run.cancel_event.is_set():
            return False
        run.resume_event.set()
        run.status = "running"
        self._sync_hud_tasks()
        return True

    def cancel_task(self, task_id: str) -> bool:
        run = self._active_runs.get(task_id)
        if not run:
            return False
        run.cancel_event.set()
        run.resume_event.set()
        run.status = "cancelled"
        self._sync_hud_tasks()
        return True

    def cancel_all(self) -> int:
        count = 0
        for run in self._active_runs.values():
            if not run.cancel_event.is_set():
                run.cancel_event.set()
                run.resume_event.set()
                run.status = "cancelled"
                count += 1
        self._sync_hud_tasks()
        return count

    def pop_pending_confirmation(self, task_id: str) -> Optional[Dict[str, Any]]:
        return self._pending_confirmations.pop(task_id, None)

    def _detect_adapter_from_dom(self, dom_info: Dict[str, Any], goal: str) -> Dict[str, Any]:
        """Discovers generic interactive UI adapter settings from compressed live DOM elements."""
        framework = dom_info.get("ui_framework", "standard")
        elements = dom_info.get("elements", []) or []
        control_elements = [e for e in elements if e.get("role") != "flow-node"]
        labels = [((e.get("text") or "") + " " + (e.get("aria") or "")).strip() for e in control_elements]

        def _find_matching_label(candidates: List[str]) -> str:
            for cand in candidates:
                for lbl in labels:
                    if cand in lbl.lower():
                        return lbl[:60]
            return ""

        save_btn = _find_matching_label(["lưu mindmap", "lưu nháp", "save draft", "save", "lưu"])
        submit_btn = _find_matching_label(["nộp bài", "submit", "hoàn thành", "nộp"])
        layout_btn = _find_matching_label(["tự sắp xếp", "auto layout", "arrange", "sắp xếp"])
        fit_btn = _find_matching_label(["fit view", "vừa màn hình", "fit"])
        add_btn = _find_matching_label(["thêm nhánh", "add branch", "add child", "thêm node", "+"])

        return {
            "framework": framework,
            "add_child_trigger": add_btn or "Tab",
            "commit_key": "Enter",
            "layout_trigger": layout_btn,
            "fit_trigger": fit_btn,
            "save_trigger": save_btn,
            "submit_trigger": submit_btn,
        }

    async def _run_react_flow_or_keyboard_tree(
        self,
        page: Any,
        tree: Dict[str, Any],
        adapter: Dict[str, Any],
        run: TaskRun,
        on_status: Optional[Callable[[str], Any]] = None,
    ) -> Dict[str, Any]:
        """
        Generic hierarchical tree-to-DOM drawer supporting React Flow, MindElixir, or keyboard-driven editors.
        Traverses breadth-first cleanly, keeps root node intact if already present, verifies node growth.
        """
        children = tree.get("children") or []
        total_to_create = sum(self._count_children(c) for c in children)
        run.total_units = total_to_create
        created = 0

        # Locate center/root node on the canvas
        root_loc = page.locator(".react-flow__node, me-tpc, [data-node-id]").first
        if await root_loc.count() == 0:
            raise RuntimeError("No root mindmap/diagram node detected in the active editor.")

        add_trigger = adapter.get("add_child_trigger") or "Tab"
        commit_key = adapter.get("commit_key") or "Enter"

        # Queue tuples of (node_dict, parent_title_hint)
        # Extract root label excluding inline action buttons (e.g. 'Thêm nhánh')
        queue: List[tuple[Dict[str, Any], str]] = []
        root_label_loc = root_loc.locator("span, p, h1, h2, h3").first
        if await root_label_loc.count() > 0:
            root_text = (await root_label_loc.inner_text()).strip()
        else:
            raw_root = (await root_loc.inner_text()).strip().splitlines()[0]
            root_text = raw_root.replace(add_trigger, "").strip() if add_trigger != "Tab" else raw_root
        for ch in children:
            queue.append((ch, root_text))

        while queue:
            await run.resume_event.wait()
            if run.cancel_event.is_set():
                return {"ok": False, "cancelled": True, "created": created, "total": total_to_create}

            node_data, parent_title = queue.pop(0)
            title = str(node_data.get("title", "")).strip()
            if not title:
                continue

            # Select parent node explicitly by visible text match (or root fallback)
            parent_loc = (
                page.locator(".react-flow__node, me-tpc, [data-node-id]")
                .filter(has_text=parent_title[:40])
                .last
                if parent_title
                else root_loc
            )
            if await parent_loc.count() == 0:
                parent_loc = root_loc

            before_cnt = await page.locator(".react-flow__node, me-tpc, [data-node-id]").count()

            # Trigger new child node: prefer hovering + clicking explicit child button first to avoid double-triggering
            if add_trigger != "Tab":
                await parent_loc.hover(timeout=4000)
                await page.wait_for_timeout(40)
                btn = parent_loc.locator(
                    f'button:has-text("{add_trigger}"), [title*="{add_trigger}" i], [aria-label*="{add_trigger}" i]'
                ).first
                if await btn.count() > 0 and await btn.is_visible():
                    await btn.click(timeout=4000)
                else:
                    await parent_loc.click(timeout=4000)
                    await page.wait_for_timeout(50)
                    if await btn.count() > 0 and await btn.is_visible():
                        await btn.click(timeout=4000)
                    else:
                        global_btn = page.locator(f'button:has-text("{add_trigger}")').first
                        if await global_btn.count() > 0:
                            await global_btn.click(timeout=4000)
                        else:
                            await page.keyboard.press("Tab")
            else:
                await parent_loc.click(timeout=5000)
                await page.wait_for_timeout(50)
                await page.keyboard.press("Tab")

            await page.wait_for_timeout(80)

            # Fill newly focused editor textarea/input or active editable node
            editor = page.locator("textarea:focus, input:focus, [contenteditable='true']:focus, .react-flow__node textarea, .react-flow__node input").first
            if await editor.count() > 0:
                await editor.fill(title)
                await editor.press(commit_key)
            else:
                await page.keyboard.insert_text(title)
                await page.keyboard.press(commit_key)

            await page.wait_for_timeout(80)
            after_cnt = await page.locator(".react-flow__node, me-tpc, [data-node-id]").count()
            if after_cnt <= before_cnt:
                logger.debug(f"Node count unchanged on '{title[:30]}' (before={before_cnt}, after={after_cnt})")

            created += 1
            run.completed_units = created
            run.progress_text = f"Created {created}/{total_to_create} nodes ({title[:24]})"

            if on_status and (created == 1 or created % 8 == 0 or created == total_to_create):
                msg = f"Đang vẽ sơ đồ: {created}/{total_to_create} node..."
                maybe = on_status(msg)
                if asyncio.iscoroutine(maybe):
                    await maybe

            for sub in node_data.get("children") or []:
                queue.append((sub, title))

        # Auto-layout & Fit View polish if detected
        for opt_key in ("layout_trigger", "fit_trigger"):
            lbl = adapter.get(opt_key)
            if lbl:
                try:
                    btn = page.locator(f'button:has-text("{lbl}"), [aria-label*="{lbl}" i], [title*="{lbl}" i]').first
                    if await btn.count() > 0:
                        await btn.click(timeout=3000)
                        await page.wait_for_timeout(200)
                except Exception:
                    pass

        return {"ok": True, "created": created, "total": total_to_create}

    async def _run_generic_form_fill(
        self,
        page: Any,
        dom_info: Dict[str, Any],
        content_text: str,
        run: TaskRun,
    ) -> Dict[str, Any]:
        """Maps structured key:value or pipe-delimited rows cleanly onto visible form inputs/textareas."""
        elements = dom_info.get("elements", []) or []
        editable = [
            e for e in elements
            if e.get("tag") in ("input", "textarea", "select") or e.get("role") == "textbox"
        ]
        pairs: List[tuple[str, str]] = []
        for line in content_text.splitlines():
            if "|" in line:
                parts = [p.strip() for p in line.split("|") if p.strip()]
                if len(parts) >= 2:
                    pairs.append((parts[0].lower(), parts[1]))
            elif ":" in line:
                k, v = line.split(":", 1)
                if k.strip() and v.strip():
                    pairs.append((k.strip().lower(), v.strip()))

        filled = 0
        run.total_units = max(len(pairs), 1)
        for key, val in pairs:
            if run.cancel_event.is_set():
                return {"ok": False, "cancelled": True, "created": filled, "total": len(pairs)}
            matched = next(
                (
                    e for e in editable
                    if key in ((e.get("aria") or "") + " " + (e.get("placeholder") or "") + " " + (e.get("text") or "")).lower()
                ),
                None,
            )
            if matched:
                ref = matched["ref"]
                if matched.get("tag") == "select":
                    await browser_bridge.perform_action("select", target=ref, text=val, wait_ms=60)
                else:
                    await browser_bridge.perform_action("fill", target=ref, text=val, wait_ms=60)
                filled += 1
                run.completed_units = filled
        return {"ok": True, "created": filled, "total": max(len(pairs), filled)}

    def _count_children(self, node: Dict[str, Any]) -> int:
        return 1 + sum(self._count_children(c) for c in node.get("children") or [])

    async def execute_workflow(
        self,
        goal: str,
        source_file: str = "",
        url_hint: str = "",
        workflow_mode: str = "auto",
        allow_submit: bool = False,
        on_status: Optional[Callable[[str], Any]] = None,
    ) -> Dict[str, Any]:
        """Runs a full Plan-and-Execute multi-step workflow across File + Chrome CDP + C# HUD."""
        import uuid
        task_id = uuid.uuid4().hex[:8]
        run = TaskRun(task_id=task_id, goal=goal)
        self._active_runs[task_id] = run

        try:
            # Step 1: Parse structured input file if provided
            parsed_data: Optional[Dict[str, Any]] = None
            if source_file:
                parsed_data = parse_structured_file(source_file)
                if not parsed_data.get("ok"):
                    return {"ok": False, "error": f"Source file error: {parsed_data.get('error')}"}

            # Step 2: Inspect live Chrome tab & enforce login/CAPTCHA boundaries
            dom_info = await browser_bridge.inspect_tab(url_hint=url_hint, limit=80)
            if not dom_info.get("connected"):
                return {"ok": False, "error": f"Chrome CDP unavailable: {dom_info.get('error', 'not connected')}"}

            if dom_info.get("auth_state") in ("login_required", "captcha_blocked"):
                return {
                    "ok": False,
                    "boundary": dom_info["auth_state"],
                    "url": dom_info.get("url", ""),
                    "error": f"Stopped cleanly at {dom_info['auth_state']} boundary on {dom_info.get('url', '')}.",
                }

            page = await browser_bridge.ensure_page(url_hint=url_hint)
            domain = urllib.parse.urlparse(dom_info.get("url", "")).netloc or "desktop"

            # Recall procedural playbook or auto-discover from DOM
            mode = workflow_mode
            if mode == "auto":
                if parsed_data and parsed_data.get("format") == "xmind":
                    mode = "tree_diagram"
                elif dom_info.get("ui_framework") in ("react_flow", "mind_elixir"):
                    mode = "tree_diagram"
                elif parsed_data and parsed_data.get("format") in ("csv", "xlsx", "json"):
                    mode = "form_fill"
                else:
                    mode = "dom_plan"

            skill = procedural_memory.find_skill(domain, skill_name=mode)
            adapter = skill["playbook"] if skill else self._detect_adapter_from_dom(dom_info, goal)

            if mode == "tree_diagram" and parsed_data and parsed_data.get("tree"):
                exec_res = await self._run_react_flow_or_keyboard_tree(
                    page=page,
                    tree=parsed_data["tree"],
                    adapter=adapter,
                    run=run,
                    on_status=on_status,
                )
                if not exec_res.get("ok"):
                    return exec_res

                # Save draft vs Tier-2 Submit gate
                save_label = adapter.get("save_trigger")
                submit_label = adapter.get("submit_trigger")
                save_http: List[Dict[str, Any]] = []

                if save_label:
                    save_res = await browser_bridge.perform_action("click", target=save_label, url_hint=url_hint, wait_ms=900)
                    save_http = save_res.get("network_events", [])

                # Persist learned UI playbook into PostgreSQL Procedural Memory
                procedural_memory.save_skill(
                    skill_name=mode,
                    domain_or_app=domain,
                    ui_framework=adapter.get("framework", "standard"),
                    playbook=adapter,
                )

                # Pause for confirmation before irreversible final submit unless explicitly authorized
                needs_submit_gate = bool(submit_label and submit_label.lower() != (save_label or "").lower())
                if needs_submit_gate and not allow_submit:
                    self._pending_confirmations[task_id] = {
                        "task_id": task_id,
                        "action": "click",
                        "target": submit_label,
                        "url_hint": url_hint,
                        "description": f"Final submit '{submit_label}' on {domain}",
                    }
                    return {
                        "ok": True,
                        "task_id": task_id,
                        "awaiting_confirmation": True,
                        "confirmation_prompt": f"Draft saved ({exec_res['created']} nodes). Confirm final action '{submit_label}'?",
                        "created": exec_res["created"],
                        "total": exec_res["total"],
                        "network_events": save_http,
                        "url": page.url,
                    }

                if needs_submit_gate and allow_submit:
                    sub_res = await browser_bridge.perform_action("click", target=submit_label, url_hint=url_hint, wait_ms=900)
                    save_http.extend(sub_res.get("network_events", []))

                return {
                    "ok": True,
                    "task_id": task_id,
                    "created": exec_res["created"],
                    "total": exec_res["total"],
                    "network_events": save_http,
                    "url": page.url,
                }

            if mode == "form_fill" and parsed_data and parsed_data.get("content"):
                form_res = await self._run_generic_form_fill(page, dom_info, parsed_data["content"], run)
                if not form_res.get("ok"):
                    return form_res
                save_label = adapter.get("save_trigger")
                save_http = []
                if save_label:
                    save_out = await browser_bridge.perform_action("click", target=save_label, url_hint=url_hint, wait_ms=800)
                    save_http = save_out.get("network_events", [])
                return {
                    "ok": True,
                    "task_id": task_id,
                    "created": form_res["created"],
                    "total": form_res["total"],
                    "network_events": save_http,
                    "url": page.url,
                }

            return {
                "ok": True,
                "task_id": task_id,
                "mode": mode,
                "snapshot": dom_info,
                "message": "UI inspected and ready for interactive steps.",
            }
        finally:
            run.status = "completed" if run.status == "running" else run.status
            self._active_runs.pop(task_id, None)
            self._sync_hud_tasks()
            try:
                await browser_bridge.release_task_page(task_id, close_tab=False)
            except Exception:
                pass


task_engine = AutonomousTaskEngine()


@registry.register(name="execute_autonomous_workflow", schema_cls=AutonomousWorkflowSchema)
async def handle_autonomous_workflow(params: AutonomousWorkflowSchema) -> str:
    """Executes complex multi-step file-to-browser workflows (trees, diagrams, batch forms) safely."""
    res = await task_engine.execute_workflow(
        goal=params.goal,
        source_file=params.source_file or "",
        url_hint=params.url_hint or "",
        workflow_mode=params.workflow_mode,
        allow_submit=params.allow_submit,
    )
    if not res.get("ok"):
        if res.get("boundary"):
            return f"Workflow paused safely ({res['boundary']}): please resolve verification directly in Chrome ({res.get('url', '')}), sir."
        if res.get("cancelled"):
            return f"Workflow stopped by kill-switch after {res.get('created', 0)}/{res.get('total', 0)} items, sir."
        return f"Workflow could not complete: {res.get('error', 'unknown issue')}, sir."

    if res.get("awaiting_confirmation"):
        return (
            f"Completed draft execution ({res.get('created', 0)}/{res.get('total', 0)} items) on {res.get('url', '')}. "
            f"Confirmation required before final submit: {res.get('confirmation_prompt')} [Task ID: {res.get('task_id')}]"
        )

    if "created" in res:
        net_note = ""
        events = res.get("network_events") or []
        if events:
            net_note = " | HTTP: " + ", ".join(f"{e['method']} {e['status']}" for e in events[-2:])
        return f"Completed autonomous workflow ({res['created']}/{res['total']} nodes created and saved{net_note}), sir."

    return f"Inspected target workflow environment on {res.get('snapshot', {}).get('url', 'Chrome')}, sir."
