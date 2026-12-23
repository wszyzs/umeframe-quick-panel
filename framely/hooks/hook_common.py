"""Shared helpers for framely hooks (subprocess + HTTP stubs for tests)."""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


SERVICE = "fht-qam.service"
PORT = int(os.environ.get("FHT_QAM_PORT", "17872"))
BASE = "http://127.0.0.1:%d" % PORT
INSTALL_DIR = Path(os.environ.get("FHT_QAM_INSTALL_DIR", str(Path.home() / ".local/share/umeframe-quick-panel")))
DAEMON = INSTALL_DIR / "fht_qamd.py"
HOOK_DEADLINE = float(os.environ.get("FRAMELY_HOOK_DEADLINE", "12"))

_DEADLINE_START = time.monotonic()


def reset_deadline():
    global _DEADLINE_START
    _DEADLINE_START = time.monotonic()


def deadline_remaining(start=None):
    start = start or _DEADLINE_START
    return max(0.0, HOOK_DEADLINE - (time.monotonic() - start))


def budget(timeout):
    """Clamp a per-call timeout to the shared hook deadline."""
    remaining = deadline_remaining()
    if remaining <= 0:
        raise TimeoutError("hook deadline exceeded")
    return min(timeout, remaining)


def run(cmd, timeout=None):
    env = dict(os.environ)
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % uid)
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=%s/bus" % env["XDG_RUNTIME_DIR"])
    return subprocess.run(cmd, capture_output=True, text=True, timeout=budget(timeout or 4), env=env)


def systemctl(*args):
    return run(["systemctl", "--user", *args])


def daemon_action(action, timeout=None):
    """POST /api/action; returns {'ok':bool,...} regardless of transport errors."""
    body = json.dumps({"action": action}).encode()
    try:
        with urllib.request.urlopen(
            urllib.request.Request(BASE + "/api/action", data=body,
                                   headers={"Content-Type": "application/json"}),
            timeout=budget(timeout or 4),
        ) as resp:
            return json.loads(resp.read())
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def restore_fresh_daemon():
    return daemon_action("restore_fresh")


def restore_fresh_direct():
    """Daemon-dead fallback: invoke --restore-only directly."""
    if not DAEMON.is_file():
        return {"ok": False, "error": "daemon script not found: %s" % DAEMON}
    result = run([sys.executable or "python3", str(DAEMON), "--restore-only"], timeout=6)
    if result.returncode != 0:
        return {"ok": False, "error": result.stderr.strip() or "restore-only exit %d" % result.returncode}
    return {"ok": True}


def restore_fresh():
    result = restore_fresh_daemon()
    if result.get("ok"):
        return result
    return restore_fresh_direct()


def daemon_healthy(timeout=1):
    try:
        with urllib.request.urlopen(BASE + "/health", timeout=budget(timeout)) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_daemon_running():
    if daemon_healthy(1):
        return True
    try:
        result = systemctl("start", SERVICE)
    except Exception:
        return False
    if result.returncode != 0:
        return False
    deadline = time.monotonic() + min(4, deadline_remaining())
    while time.monotonic() < deadline:
        if daemon_healthy(1):
            return True
        time.sleep(0.2)
    return False


def uninstall_progress():
    try:
        with urllib.request.urlopen(BASE + "/api/state", timeout=budget(2)) as resp:
            state = json.loads(resp.read())
            return state.get("state", {}).get("uninstallProgress")
    except Exception:
        return None


def wait_uninstall_done(timeout=8):
    """Poll uninstall_progress until done/error or timeout; returns last progress."""
    deadline = time.monotonic() + min(timeout, deadline_remaining())
    last = None
    while time.monotonic() < deadline:
        last = uninstall_progress()
        if last and last.get("done"):
            return last
        time.sleep(0.3)
    return last


def wait_service_inactive(timeout=5):
    deadline = time.monotonic() + min(timeout, deadline_remaining())
    while time.monotonic() < deadline:
        result = systemctl("is-active", "--quiet", SERVICE)
        if result.returncode != 0 and not unit_file_exists():
            return True
        time.sleep(0.5)
    return False


def process_running(name="fht_qamd"):
    try:
        result = run(["pgrep", "-f", name])
        return result.returncode == 0
    except Exception:
        return True


def unit_file_exists():
    for base in (Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))), Path.home() / ".config"):
        unit = base / "systemd/user/fht-qam.service"
        if unit.is_file():
            return True
    return False
