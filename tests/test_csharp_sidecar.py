"""
Verification Suite: C# .NET 9 WindowsAgent Sidecar <-> Python Named Pipe IPC Bridge
Tests Ping, Win32 Window Enumeration, Windows UI Automation, NAudio WASAPI Devices, and WPF HUD updates.
"""
import sys
import time
import logging
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from jarvis.bridge.win_sidecar import sidecar, ensure_sidecar_running

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def main():
    print("=================================================================")
    print("J.A.R.V.I.S. 2.0 - C# .NET 9 SIDECAR & NAMED PIPE IPC TEST")
    print("=================================================================")

    started = ensure_sidecar_running(hidden=True, timeout_sec=5.0)
    assert started, "Failed to start or connect to Jarvis.WindowsAgent.exe over \\\\.\\pipe\\jarvis_ipc!"

    t0 = time.perf_counter()
    pong = sidecar.call("ping")
    rtt_ms = (time.perf_counter() - t0) * 1000.0
    print(f"[PASS] Pipe Ping ({rtt_ms:.2f} ms): {pong}")
    assert pong and pong.get("pong") is True

    wins = sidecar.list_windows()
    print(f"[PASS] C# Win32 Window Discovery: {len(wins or [])} windows")
    for w in (wins or [])[:5]:
        print(f"       • {w.get('process')} | {w.get('title')} [{w.get('state')}]")
    assert wins and len(wins) > 0

    # Inspect UIA on an active GUI window that exposes UIA controls cleanly
    target_app = ""
    uia = []
    candidates = [
        (w.get("process") or "").lower()
        for w in (wins or [])
        if any(k in (w.get("process") or "").lower() for k in ("antigravity", "chrome", "code", "msedge", "explorer", "spotify"))
    ]
    for cand in candidates or [""]:
        target_app = cand
        uia = sidecar.call("uia.inspect_window", {"app_name": cand, "max_items": 25}) or []
        if len(uia) > 0:
            break
    print(f"[PASS] C# UI Automation Tree ({target_app or 'foreground'}): {len(uia)} controls found")
    if uia:
        print(f"       Sample UIA node: {uia[0]}")
    assert isinstance(uia, list) and len(uia) > 0, f"Expected UIA nodes for any candidate ({candidates}), got: {uia}"

    audio_devs = sidecar.call("audio.get_devices")
    print(f"[PASS] C# NAudio WASAPI Endpoints: {len(audio_devs or [])} active devices")
    if audio_devs:
        print(f"       Sample endpoint: {audio_devs[0]}")
    assert audio_devs and len(audio_devs) > 0

    hud_ok = sidecar.update_hud(state="SPEAKING", text="Hybrid C# and Python core online, sir.", visible=False)
    assert hud_ok is True
    print("[PASS] C# WPF HUD State Update over Named Pipe verified.")

    print("\nALL C# SIDECAR & PYTHON IPC INTEGRATION TESTS PASSED!")


if __name__ == "__main__":
    main()
