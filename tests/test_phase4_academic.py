"""
Phase 4 Verification Suite: Academic & Advanced Subsystems.
Tests WASAPI loopback meeting monitor, assignment solver sandbox, and meeting audio routing.
"""
import os
import sys
import asyncio
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis.modules.meeting import meeting_monitor
from jarvis.modules.assignment_solver import run_code_sandbox, solve_programming_assignment
from jarvis.modules.voice_clone import find_virtual_cable_speaker


async def test_meeting_monitor_lifecycle():
    print("\n--- Testing Meeting Monitor (WASAPI Loopback) ---")
    assert not meeting_monitor.is_active(), "Should be inactive initially"
    started = meeting_monitor.start()
    assert started, "Meeting monitor failed to start"
    assert meeting_monitor.is_active(), "Should be active after start"
    print("[PASS] WASAPI Loopback audio monitor started.")

    await asyncio.sleep(1.0)
    stopped = meeting_monitor.stop()
    assert stopped, "Meeting monitor failed to stop"
    assert not meeting_monitor.is_active(), "Should be inactive after stop"
    print("[PASS] WASAPI Loopback audio monitor stopped cleanly.")


async def test_sandbox_execution():
    print("\n--- Testing Assignment Solver Sandbox ---")
    valid_code = "print('Verification Test 123')"
    res = run_code_sandbox(valid_code)
    assert res["success"], f"Sandbox valid run failed: {res}"
    assert "Verification Test 123" in res["stdout"]
    print(f"[PASS] Valid Sandbox Run: {res['stdout']}")

    error_code = "print(1 / 0)"
    res_err = run_code_sandbox(error_code)
    assert not res_err["success"], "Error code should fail"
    assert "ZeroDivisionError" in res_err["stderr"]
    print(f"[PASS] Sandbox Error Catching: {res_err['stderr'].splitlines()[-1]}")


async def test_assignment_solver_e2e():
    print("\n--- Testing End-to-End Assignment Solver ---")
    problem = "Write a python function to compute factorial of n. Print factorial of 5."
    res = await solve_programming_assignment(problem)
    assert res["success"], f"Solver failed: {res}"
    assert "120" in res["stdout"], f"Expected 120 in stdout, got: {res['stdout']}"
    assert Path(res["saved_path"]).exists(), "Saved assignment file missing"
    print(f"[PASS] Assignment Solved in {res['attempts']} attempt(s): Output = {res['stdout']}")
    print(f"[PASS] Saved solution to: {res['saved_path']}")


async def test_voice_actuator_components():
    print("\n--- Testing Voice Clone & Virtual Mic Detection ---")
    cable = find_virtual_cable_speaker()
    if cable:
        print(f"[PASS] Virtual Cable detected: {cable.name}")
    else:
        print("[INFO] No VB-Audio Virtual Cable detected; will use master speaker fallback.")


async def main():
    print("=" * 60)
    print("J.A.R.V.I.S. 2.0 - PHASE 4 ACADEMIC MODULES VERIFICATION")
    print("=" * 60)

    await test_meeting_monitor_lifecycle()
    await test_sandbox_execution()
    await test_assignment_solver_e2e()
    await test_voice_actuator_components()

    print("\n" + "=" * 60)
    print("ALL PHASE 4 ACADEMIC TESTS COMPLETED SUCCESSFULLY!")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
