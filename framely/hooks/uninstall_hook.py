#!/usr/bin/python3
"""Standalone uninstall hook: POST uninstall, poll progress, wait for stop."""
import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

from hook_common import daemon_action, deadline_remaining, ensure_daemon_running, process_running, unit_file_exists, wait_service_inactive, wait_uninstall_done


def main():
    if not ensure_daemon_running():
        if not unit_file_exists() and not process_running("fht_qamd"):
            print("fht-qam is already uninstalled; nothing to do")
            return 0
        print("fht-qam daemon unavailable for uninstall", file=sys.stderr)
        return 1
    result = daemon_action("uninstall")
    if not result.get("ok"):
        print("uninstall request failed: %s" % result.get("error", "unknown"), file=sys.stderr)
        return 1
    progress = wait_uninstall_done(timeout=8)
    if progress is None or not progress.get("done"):
        print("uninstall progress never reached done; not treating as success", file=sys.stderr)
        return 1
    if progress.get("error"):
        print("uninstall failed at %s: %s" % (progress.get("phase"), progress["error"]), file=sys.stderr)
        return 1
    if not wait_service_inactive(timeout=6):
        print("fht-qam.service still active after uninstall done", file=sys.stderr)
        return 1
    while deadline_remaining() > 0:
        if not process_running("fht_qamd"):
            break
        time.sleep(0.5)
    else:
        print("fht_qamd process still running after uninstall done", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
