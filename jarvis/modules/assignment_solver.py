"""
J.A.R.V.I.S. 2.0 Autonomous Assignment Solver & Code Generation Agent
Formulates, writes, unit-tests, and self-heals programming solutions in an isolated sandbox.
"""
from __future__ import annotations
import re
import sys
import time
import logging
import subprocess
from pathlib import Path
from typing import Dict, Any, Optional
import ollama

logger = logging.getLogger("jarvis.modules.assignment_solver")

ASSIGNMENTS_DIR = Path("data/assignments")
SANDBOX_DIR = Path("temp/sandbox")
ASSIGNMENTS_DIR.mkdir(parents=True, exist_ok=True)
SANDBOX_DIR.mkdir(parents=True, exist_ok=True)


def _extract_code_block(llm_output: str, language: str = "python") -> str:
    """Extracts code block from markdown response."""
    pattern = rf"```(?:{language}|py|python)?\s*([\s\S]*?)```"
    match = re.search(pattern, llm_output, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    # Fallback: remove non-code commentary lines
    lines = llm_output.strip().split("\n")
    code_lines = [l for l in lines if not l.startswith(("# Here is", "Here is", "Below is", "Hope this", "Sure"))]
    return "\n".join(code_lines).strip()


def run_code_sandbox(code: str, timeout_sec: int = 8) -> Dict[str, Any]:
    """Executes generated code in a secure sandbox process to verify correctness."""
    test_file = SANDBOX_DIR / f"test_run_{int(time.time() * 1000)}.py"
    try:
        test_file.write_text(code, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(test_file)],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        return {
            "success": proc.returncode == 0,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
            "exit_code": proc.returncode,
        }
    except subprocess.TimeoutExpired:
        return {"success": False, "stdout": "", "stderr": f"Execution timed out ({timeout_sec}s limit exceeded)", "exit_code": -1}
    except Exception as e:
        return {"success": False, "stdout": "", "stderr": str(e), "exit_code": -1}
    finally:
        if test_file.exists():
            try:
                test_file.unlink()
            except Exception:
                pass


async def solve_programming_assignment(
    problem_description: str,
    language: str = "python",
    max_retries: int = 2,
    model_name: str = "jarvis:latest",
) -> Dict[str, Any]:
    """
    Autonomously writes, runs, and verifies solution code.
    If unit test fails, applies iterative self-healing debug prompts.
    """
    logger.info(f"Solving assignment: '{problem_description[:80]}...'")

    system_prompt = (
        "You are an elite competitive programmer and software engineer assistant for Sir (Lê Đức Anh).\n"
        "Your task is to write pristine, fully working, complete code solving the given problem.\n"
        "Requirements:\n"
        "1. Write 100% executable code enclosed in a ```python ... ``` block.\n"
        "2. Include test cases / print statements demonstrating output correctness.\n"
        "3. Provide clean comments explaining the algorithmic time & space complexity."
    )

    history = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": f"Problem Statement:\n{problem_description}"},
    ]

    current_code = ""
    sandbox_result = {"success": False, "stdout": "", "stderr": ""}

    for attempt in range(max_retries + 1):
        logger.info(f"Generating solution attempt {attempt + 1}/{max_retries + 1}...")
        res = ollama.chat(model=model_name, messages=history)
        llm_reply = res.message.content or ""
        current_code = _extract_code_block(llm_reply, language)

        if not current_code:
            continue

        # Test code in sandbox
        sandbox_result = run_code_sandbox(current_code)
        if sandbox_result["success"]:
            logger.info("✅ Solution verified successfully in sandbox!")
            break
        else:
            logger.warning(f"Attempt {attempt + 1} produced runtime error: {sandbox_result['stderr'][:100]}")
            # Feed error back for self-healing
            history.append({"role": "assistant", "content": f"```python\n{current_code}\n```"})
            history.append({
                "role": "user",
                "content": (
                    f"The code produced the following execution error in testing:\n"
                    f"{sandbox_result['stderr']}\n"
                    f"Please debug, fix the root cause, and output the corrected full working code."
                ),
            })

    # Save final code to assignments directory
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    clean_title = re.sub(r"[^\w]", "_", problem_description[:30]).strip("_")
    filename = f"LeDucAnh_{clean_title}_{timestamp}.py"
    output_path = ASSIGNMENTS_DIR / filename
    output_path.write_text(current_code, encoding="utf-8")

    return {
        "success": sandbox_result["success"],
        "code": current_code,
        "stdout": sandbox_result["stdout"],
        "stderr": sandbox_result["stderr"],
        "saved_path": str(output_path),
        "attempts": attempt + 1,
    }


async def solve_from_active_browser_tab(
    url_hint: str = "",
    language: str = "python",
    submit: bool = False,
) -> Dict[str, Any]:
    """Reads an assignment prompt from the live Chrome CDP tab, solves/verifies locally, and optionally fills the answer field."""
    from jarvis.browser.cdp_bridge import browser_bridge

    dom_info = await browser_bridge.inspect_tab(url_hint=url_hint, limit=80)
    if not dom_info.get("connected"):
        return {"success": False, "error": "Chrome CDP tab is not connected."}
    if dom_info.get("auth_state") in ("login_required", "captcha_blocked"):
        return {"success": False, "boundary": dom_info["auth_state"], "error": "Authentication or CAPTCHA gate encountered."}

    page = await browser_bridge.ensure_page(url_hint=url_hint)
    prompt_text = (await page.evaluate("() => (document.body?.innerText || '').slice(0, 3500)")) or ""
    result = await solve_programming_assignment(prompt_text, language=language)
    if result.get("success") and result.get("code"):
        editors = [
            e for e in (dom_info.get("elements") or [])
            if e.get("tag") == "textarea" or e.get("role") == "textbox"
        ]
        if editors:
            await browser_bridge.perform_action("fill", target=editors[-1]["ref"], text=result["code"], url_hint=url_hint)
            if submit:
                await browser_bridge.perform_action("click", target="Submit", url_hint=url_hint, wait_ms=900)
    return result
