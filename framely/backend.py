#!/usr/bin/python3
"""Framely backend for umeframe-quick-panel.

onStart / onStop drive the fht-qam systemd user service; the daemon API
handles restore / uninstall semantics. Framely disables = stop hook fires
before process termination, so restore + service stop happen there.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "hooks"))

from framely import serve
import hook_common


SERVICE = "fht-qam.service"


def systemctl(*args):
    return hook_common.systemctl(*args)


def install_daemon(context):
    """Start the daemon; restore_fresh ran on disable, so state is already fresh."""
    hook_common.reset_deadline()
    result = systemctl("start", SERVICE)
    if result.returncode != 0:
        raise RuntimeError("systemctl start %s failed: %s" % (SERVICE, result.stderr.strip()))
    return {"started": True}


def stop_daemon(context):
    """Restore backup + reset settings, then stop the service."""
    hook_common.reset_deadline()
    if isinstance(context, dict) and context.get("reason") == "uninstall":
        return {"deferred": "uninstall"}
    restore_error = None
    restored = False
    warning = None
    uninstall_in_progress = False
    try:
        result = hook_common.restore_fresh()
        if not result.get("ok"):
            error_text = str(result.get("error", "unknown"))
            if "uninstall is in progress" in error_text.lower():
                uninstall_in_progress = True
            else:
                restore_error = error_text
        else:
            restored = bool(result.get("restored"))
            warning = result.get("warning")
    except Exception as exc:
        restore_error = str(exc)
    finally:
        stop = systemctl("stop", SERVICE)
        if stop.returncode != 0 and not uninstall_in_progress:
            stop_error = "systemctl stop %s failed: %s" % (SERVICE, stop.stderr.strip())
            raise RuntimeError(restore_error or stop_error)
    if uninstall_in_progress:
        return {"deferred": "uninstall", "uninstallInProgress": True}
    if restore_error:
        raise RuntimeError("restore_fresh failed: %s" % restore_error)
    return {"restored": restored, "warning": warning}


def dispatch(method, params):
    return {"ok": True}


serve(dispatch, {"onStart": install_daemon, "onStop": stop_daemon})
