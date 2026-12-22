"""
J.A.R.V.I.S. 2.0 Service Controller (Daemon Manager)
Provides start, stop, restart, and status lifecycle operations with PID lockfile enforcement,
preventing duplicate background processes and Telegram polling conflicts.
"""
import os
import sys
import time
import signal
import logging
import argparse
import subprocess
from pathlib import Path
import psutil

PID_FILE = Path("temp/jarvis.pid")
LOG_FILE = Path("logs/jarvis_service.log")

PID_FILE.parent.mkdir(parents=True, exist_ok=True)
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("jarvis_ctl")


def get_running_pid() -> int | None:
    """Reads PID from file and verifies if the process is currently active."""
    if not PID_FILE.exists():
        return None
    try:
        pid = int(PID_FILE.read_text().strip())
        if psutil.pid_exists(pid):
            proc = psutil.Process(pid)
            if proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
                # Check command line contains python
                cmd = " ".join(proc.cmdline()).lower()
                if "python" in cmd and ("main.py" in cmd or "jarvis" in cmd):
                    return pid
    except Exception:
        pass

    # Clean up stale PID file
    try:
        PID_FILE.unlink()
    except Exception:
        pass
    return None


def kill_all_jarvis_processes():
    """Finds and terminates any rogue or zombie jarvis main.py processes."""
    current_pid = os.getpid()
    killed = 0
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if proc.pid == current_pid:
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if "python" in cmd and "main.py" in cmd:
                logger.info(f"Terminating rogue process PID {proc.pid}: {cmd[:60]}")
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except psutil.TimeoutExpired:
                    proc.kill()
                killed += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if PID_FILE.exists():
        try:
            PID_FILE.unlink()
        except Exception:
            pass

    return killed


def cmd_status():
    """Reports status of J.A.R.V.I.S. service."""
    pid = get_running_pid()
    print("=" * 60)
    print("J.A.R.V.I.S. 2.0 — WORKSTATION SERVICE STATUS")
    print("=" * 60)

    if pid:
        try:
            proc = psutil.Process(pid)
            cpu = proc.cpu_percent(interval=0.1)
            mem_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
            uptime_sec = int(time.time() - proc.create_time())
            hrs, rem = divmod(uptime_sec, 3600)
            mins, secs = divmod(rem, 60)
            uptime_str = f"{hrs}h {mins}m {secs}s"

            print(f"• State:    🟢 ONLINE & RUNNING")
            print(f"• PID:      {pid}")
            print(f"• Memory:   {mem_mb} MB")
            print(f"• CPU Load: {cpu}%")
            print(f"• Uptime:   {uptime_str}")
        except Exception as e:
            print(f"• State:    ⚠️ PID found ({pid}) but error reading telemetry: {e}")
    else:
        print("• State:    ⚪ OFFLINE / STOPPED")
        print("• PID:      None")

    # Check Ollama connection
    try:
        import ollama
        models = [m.model for m in ollama.list().models]
        jarvis_model = "jarvis:latest" in models or "jarvis" in [m.split(":")[0] for m in models]
        print(f"• Ollama:   🟢 CONNECTED (jarvis:latest {'ready' if jarvis_model else 'missing'})")
    except Exception as e:
        print(f"• Ollama:   🔴 DISCONNECTED ({e})")

    # Check Windows Privilege & Elevated Autostart Task
    try:
        from jarvis.core.authority_policy import is_admin
        priv_str = "🛡️ ADMINISTRATOR" if is_admin() else "👤 STANDARD USER"
    except Exception:
        priv_str = "UNKNOWN"
    print(f"• Privilege: {priv_str}")

    try:
        ps_script = Path("scripts/install_elevated_autostart.ps1")
        if ps_script.is_file():
            chk = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script), "-Action", "Status"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            task_state = (chk.stdout or "").strip() or "NOT_INSTALLED"
            print(f"• Daemon Task: {task_state}")
    except Exception:
        pass

    print("=" * 60)


def cmd_stop():
    """Stops any running J.A.R.V.I.S. instance."""
    print("Stopping J.A.R.V.I.S. 2.0 service...")
    killed = kill_all_jarvis_processes()
    if killed > 0:
        print(f"✅ Terminated {killed} running process(es). Service stopped.")
    else:
        print("ℹ️ No active J.A.R.V.I.S. processes were running.")


def cmd_start(daemon: bool = False):
    """Starts J.A.R.V.I.S. 2.0."""
    pid = get_running_pid()
    if pid:
        print(f"⚠️ J.A.R.V.I.S. is already running with PID {pid}.")
        print("Use 'python jarvis_ctl.py restart' or 'python jarvis_ctl.py stop' first.")
        return

    # Clean any stale processes
    kill_all_jarvis_processes()

    # Ensure Ollama daemon is running
    try:
        from jarvis.core.kernel import ensure_ollama_ready
        print("Checking Ollama background engine status...")
        if ensure_ollama_ready():
            print("✅ Ollama engine verified and ready.")
        else:
            print("⚠️ Ollama engine not responding, proceeding with caution.")
    except Exception as e:
        print(f"⚠️ Ollama check note: {e}")

    python_exe = sys.executable

    if daemon:
        print("🚀 Launching J.A.R.V.I.S. 2.0 in background daemon mode...")
        with open(LOG_FILE, "a", encoding="utf-8") as out:
            proc = subprocess.Popen(
                [python_exe, "main.py"],
                stdout=out,
                stderr=out,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP") else 0,
            )
        PID_FILE.write_text(str(proc.pid))
        print(f"✅ J.A.R.V.I.S. 2.0 daemon started with PID {proc.pid}.")
        print(f"Log output: {LOG_FILE.resolve()}")
    else:
        print("🚀 Starting J.A.R.V.I.S. 2.0 in foreground console mode...")
        PID_FILE.write_text(str(os.getpid()))
        try:
            subprocess.run([python_exe, "main.py"])
        finally:
            if PID_FILE.exists():
                try:
                    PID_FILE.unlink()
                except Exception:
                    pass


def cmd_restart(daemon: bool = False):
    """Restarts J.A.R.V.I.S. cleanly."""
    print("Restarting J.A.R.V.I.S. 2.0...")
    cmd_stop()
    time.sleep(1.0)
    cmd_start(daemon=daemon)


def cmd_daemon_task(action: str):
    """Registers or removes the elevated Windows Scheduled Task via PowerShell."""
    ps_script = Path("scripts/install_elevated_autostart.ps1").resolve()
    if not ps_script.is_file():
        print(f"❌ Missing script: {ps_script}")
        return
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script), "-Action", action],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.stdout:
        print(res.stdout.strip())
    if res.stderr:
        print(res.stderr.strip())
    if res.returncode != 0 and action in {"Install", "Uninstall"}:
        print(r"💡 Tip: Run '.\venv\Scripts\python.exe jarvis_ctl.py elevate' to trigger the official Windows UAC prompt.")


def cmd_elevate():
    """Prompts Windows UAC consent cleanly to install elevated JARVIS_System_Daemon autostart."""
    from jarvis.core.authority_policy import authority_policy, is_admin
    ps_script = Path("scripts/install_elevated_autostart.ps1").resolve()
    if is_admin():
        cmd_daemon_task("Install")
        return
    print("🔐 Requesting official Windows UAC elevation to register 'JARVIS_System_Daemon'...")
    launched = authority_policy.request_uac_elevation(
        "powershell.exe",
        f'-NoProfile -ExecutionPolicy Bypass -File "{ps_script}" -Action Install',
        cwd=str(Path.cwd()),
    )
    if launched:
        print("✅ UAC prompt accepted and registration launched.")
    else:
        print("⚠️ UAC prompt was cancelled or declined. You can also run PowerShell as Administrator and execute:")
        print(f'   .\\venv\\Scripts\\python.exe jarvis_ctl.py install-daemon')


def cmd_chat(no_voice: bool = False):
    """Launches interactive PC Chat-First CLI alongside Telegram and Proactive Daemon."""
    kill_all_jarvis_processes()
    try:
        from jarvis.core.kernel import ensure_ollama_ready
        ensure_ollama_ready()
    except Exception:
        pass
    args = [sys.executable, "main.py", "--with-cli"]
    if no_voice:
        args.append("--no-voice")
    print("💬 Launching J.A.R.V.I.S. 3.x in Chat-First CLI mode...")
    subprocess.run(args)


def main():
    parser = argparse.ArgumentParser(description="J.A.R.V.I.S. Service Controller")
    parser.add_argument(
        "action",
        choices=["start", "stop", "restart", "status", "chat", "install-daemon", "uninstall-daemon", "elevate"],
        help="Action to perform",
    )
    parser.add_argument("-d", "--daemon", action="store_true", help="Run in background daemon mode")
    parser.add_argument("--no-voice", "--chat-only", dest="no_voice", action="store_true", help="Start in Chat-Only mode (pause Voice STT)")

    args = parser.parse_args()

    if args.action == "status":
        cmd_status()
    elif args.action == "stop":
        cmd_stop()
    elif args.action == "start":
        cmd_start(daemon=args.daemon)
    elif args.action == "restart":
        cmd_restart(daemon=args.daemon)
    elif args.action == "chat":
        cmd_chat(no_voice=args.no_voice)
    elif args.action == "install-daemon":
        cmd_daemon_task("Install")
    elif args.action == "uninstall-daemon":
        cmd_daemon_task("Uninstall")
    elif args.action == "elevate":
        cmd_elevate()


if __name__ == "__main__":
    main()
