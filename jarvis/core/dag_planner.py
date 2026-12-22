"""
J.A.R.V.I.S. 3.0 Goal-DAG Cross-App Orchestrator & Specialized Workers
Executes dependent/parallel subtasks across Browser, OS/Files, Code Sandbox, and Live Research
with {{step_id.result}} variable piping, cycle detection, and kill-switch safety.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from jarvis.core.tool_registry import registry
from jarvis.schemas.workflow import GoalDAGSchema

logger = logging.getLogger("jarvis.core.dag_planner")


@dataclass
class DAGNode:
    step_id: str
    worker_type: str  # browser | os_file | code_sandbox | research
    instruction: str
    params: Dict[str, Any] = field(default_factory=dict)
    depends_on: List[str] = field(default_factory=list)


def _substitute_refs(value: Any, outputs: Dict[str, str]) -> Any:
    """Recursively expands {{step_id.result}} placeholders from completed predecessor steps."""
    if isinstance(value, str):
        def _repl(match):
            sid = match.group(1)
            return outputs.get(sid, match.group(0))
        return re.sub(r"\{\{\s*([a-zA-Z0-9_\-]+)\.result\s*\}\}", _repl, value)
    if isinstance(value, dict):
        return {k: _substitute_refs(v, outputs) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_refs(v, outputs) for v in value]
    return value


class GoalDAGRunner:
    """Executes arbitrary DAGs of heterogeneous workers concurrently where dependencies allow."""

    async def _run_browser_worker(self, node: DAGNode, task_id: str) -> str:
        from jarvis.browser.cdp_bridge import browser_bridge
        from jarvis.core.task_engine import task_engine

        p = node.params
        if p.get("source_file") or p.get("workflow_mode"):
            res = await task_engine.execute_workflow(
                goal=node.instruction,
                source_file=str(p.get("source_file", "")),
                url_hint=str(p.get("url_hint", "")),
                workflow_mode=str(p.get("workflow_mode", "auto")),
                allow_submit=bool(p.get("allow_submit", False)),
            )
            return str(res.get("confirmation_prompt") or res.get("error") or f"Completed workflow ({res.get('created', 0)} items)")

        action = str(p.get("action", "inspect"))
        if action == "inspect":
            snap = await browser_bridge.inspect_tab(
                url_hint=str(p.get("url_hint", "")),
                steal_focus=False,
                task_id=f"{task_id}:{node.step_id}",
            )
            return str(snap.get("title") or snap.get("error") or "inspected")

        out = await browser_bridge.perform_action(
            action=action,
            target=str(p.get("target", "")),
            text=str(p.get("text", node.instruction)),
            url_hint=str(p.get("url_hint", "")),
            steal_focus=False,
            task_id=f"{task_id}:{node.step_id}",
        )
        return f"Browser {action} OK on {out.get('url', '')}"

    async def _run_os_file_worker(self, node: DAGNode) -> str:
        from jarvis.perception.file_ingestor import parse_structured_file
        p = node.params
        if p.get("file_path") and p.get("op", "parse") == "parse":
            res = parse_structured_file(str(p["file_path"]), max_chars=int(p.get("max_chars", 6000)))
            return str(res.get("content") or res.get("error") or "")

        from jarvis.tools.os_ops_tool import handle_fs_manage, handle_shell_execute
        from jarvis.schemas.os_ops import FsManageSchema, ShellExecuteSchema
        if p.get("command"):
            return await handle_shell_execute(ShellExecuteSchema(**p))
        return await handle_fs_manage(FsManageSchema(**p))

    async def _run_code_sandbox_worker(self, node: DAGNode) -> str:
        from jarvis.modules.assignment_solver import run_code_sandbox, solve_programming_assignment
        p = node.params
        if p.get("code"):
            res = run_code_sandbox(str(p["code"]), timeout_sec=int(p.get("timeout_sec", 8)))
            return f"Sandbox success={res['success']} | stdout={res['stdout'][:500]} | stderr={res['stderr'][:200]}"
        res = await solve_programming_assignment(node.instruction, language=str(p.get("language", "python")))
        return f"Solved ({res['success']}): {res.get('saved_path')} | stdout={res.get('stdout', '')[:300]}"

    async def _run_research_worker(self, node: DAGNode) -> str:
        from jarvis.tools.search_tool import search_online_knowledge
        query = str(node.params.get("query") or node.instruction)
        items = await search_online_knowledge(query, max_results=int(node.params.get("max_results", 3)))
        if not items:
            return f"No live results retrieved for '{query}'."
        return "\n".join(f"{it['title']}: {it['snippet']}" for it in items)

    async def execute_dag(
        self,
        goal: str,
        nodes: List[DAGNode],
        cancel_event: Optional[asyncio.Event] = None,
        on_step_update: Optional[Callable[[str, str], Any]] = None,
    ) -> Dict[str, Any]:
        """Executes DAG waves concurrently while respecting dependency order and kill-switch."""
        import uuid
        dag_id = uuid.uuid4().hex[:8]
        node_map = {n.step_id: n for n in nodes}
        if len(node_map) != len(nodes):
            raise ValueError("Duplicate step_id detected in Goal-DAG.")

        for n in nodes:
            for dep in n.depends_on:
                if dep not in node_map:
                    raise ValueError(f"Step '{n.step_id}' depends on missing step '{dep}'.")

        completed: set[str] = set()
        outputs: Dict[str, str] = {}
        errors: Dict[str, str] = {}
        wave = 0

        while len(completed) + len(errors) < len(nodes):
            if cancel_event is not None and cancel_event.is_set():
                return {"ok": False, "cancelled": True, "dag_id": dag_id, "outputs": outputs, "errors": errors}

            ready = [
                n for n in nodes
                if n.step_id not in completed
                and n.step_id not in errors
                and all(d in completed for d in n.depends_on)
            ]
            if not ready:
                blocked = [n.step_id for n in nodes if n.step_id not in completed and n.step_id not in errors]
                return {
                    "ok": False,
                    "dag_id": dag_id,
                    "outputs": outputs,
                    "errors": {**errors, "_dag": f"Blocked or cyclic dependencies: {blocked}"},
                }

            wave += 1

            async def _exec_one(n: DAGNode):
                resolved_instr = _substitute_refs(n.instruction, outputs)
                resolved_params = _substitute_refs(n.params, outputs)
                resolved_node = DAGNode(
                    step_id=n.step_id,
                    worker_type=n.worker_type,
                    instruction=resolved_instr,
                    params=resolved_params,
                    depends_on=n.depends_on,
                )
                try:
                    if n.worker_type == "browser":
                        res = await self._run_browser_worker(resolved_node, dag_id)
                    elif n.worker_type == "os_file":
                        res = await self._run_os_file_worker(resolved_node)
                    elif n.worker_type == "code_sandbox":
                        res = await self._run_code_sandbox_worker(resolved_node)
                    elif n.worker_type == "research":
                        res = await self._run_research_worker(resolved_node)
                    else:
                        raise ValueError(f"Unknown worker type: {n.worker_type}")
                    outputs[n.step_id] = str(res)
                    completed.add(n.step_id)
                    if on_step_update:
                        cb = on_step_update(n.step_id, str(res))
                        if asyncio.iscoroutine(cb):
                            await cb
                except Exception as exc:
                    logger.warning(f"DAG step '{n.step_id}' failed: {exc}")
                    errors[n.step_id] = str(exc)

            await asyncio.gather(*(_exec_one(n) for n in ready))

        return {
            "ok": len(errors) == 0,
            "dag_id": dag_id,
            "goal": goal,
            "waves": wave,
            "outputs": outputs,
            "errors": errors,
        }


dag_runner = GoalDAGRunner()


@registry.register(name="run_multitask_dag", schema_cls=GoalDAGSchema)
async def handle_run_multitask_dag(params: GoalDAGSchema) -> str:
    """Executes a multi-step parallel cross-app Goal-DAG workflow cleanly."""
    nodes = [
        DAGNode(
            step_id=s.step_id,
            worker_type=s.worker_type,
            instruction=s.instruction,
            params=s.params,
            depends_on=s.depends_on,
        )
        for s in params.steps
    ]
    res = await dag_runner.execute_dag(goal=params.goal, nodes=nodes)
    if not res.get("ok"):
        return f"DAG workflow '{params.goal}' stopped with errors: {res.get('errors')}, sir."
    lines = [f"Completed '{params.goal}' across {res.get('waves')} parallel waves, sir:"]
    for sid, out in res.get("outputs", {}).items():
        lines.append(f"• {sid}: {out[:160]}")
    return "\n".join(lines)
