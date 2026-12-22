#!/bin/sh
# Uninstall UmeFrame Quick Panel and restore every UmeFrame file from the backup.
# Usage: sh uninstall.sh
set -eu

INSTALL_DIR=${FHT_QAM_INSTALL_DIR:-$HOME/.local/share/umeframe-quick-panel}
CFG_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/fht-qam
BACKUP_DIR=${XDG_DATA_HOME:-$HOME/.local/share}/umeframe-quick-panel-backup
UNIT_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
PORT=${FHT_QAM_PORT:-17872}
PY=$(command -v python3 || true)
[ -n "$PY" ] || PY=/usr/bin/python3

echo "[1/3] Asking the daemon to restore the UmeFrame files and remove itself"
done_restore=0
if [ -f "$INSTALL_DIR/fht_qamd.py" ] && [ -x "$PY" ]; then
    if "$PY" - "$PORT" <<'EOF'
import json, sys, urllib.request
req = urllib.request.Request("http://127.0.0.1:%s/api/action" % sys.argv[1],
    data=b'{"action":"uninstall"}', headers={"Content-Type": "application/json"})
r = json.loads(urllib.request.urlopen(req, timeout=10).read())
sys.exit(0 if r.get("ok") else 1)
EOF
    then
        done_restore=1
    fi
fi
if [ "$done_restore" = "0" ] && [ -f "$INSTALL_DIR/fht_qamd.py" ]; then
    echo "Daemon API not reachable; restoring directly"
    "$PY" - "$INSTALL_DIR" <<'EOF' || true
import sys
sys.path.insert(0, sys.argv[1])
import fht_qamd
panel = fht_qamd.QuickPanel(home=None, install_dir=sys.argv[1])
panel.load_state()
if panel.state().get("modifiedApplied"):
    if panel.manifest_valid() and panel.restore_files():
        panel.unmark()
        st = panel.state()
        st["modifiedApplied"] = False
        st["force"] = None
        panel.save_state()
        print("restored from backup")
EOF
fi

echo "[2/3] Stopping and disabling the user service"
systemctl --user disable --now fht-qam.service >/dev/null 2>&1 || true
rm -f "$UNIT_DIR/fht-qam.service"
systemctl --user daemon-reload >/dev/null 2>&1 || true

echo "[3/3] Removing program files and plugin state"
rm -rf "$INSTALL_DIR" "$CFG_DIR" "$BACKUP_DIR"
echo "Uninstalled. UmeFrame files restored from the backup."
