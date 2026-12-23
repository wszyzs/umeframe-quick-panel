#!/bin/sh
# Framely onUninstall: drive the daemon's staged uninstall flow and wait for
# the service to become inactive before exiting (framely 15 s hook cap).
set -eu
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
PYTHON=$(command -v python3 || echo /usr/bin/python3)
exec "$PYTHON" -B "$SCRIPT_DIR/uninstall_hook.py"
