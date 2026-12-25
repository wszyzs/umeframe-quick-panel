#!/bin/sh
# Vendored from repo install.sh for framely payload self-containment.
set -eu
if [ -z "${XDG_RUNTIME_DIR:-}" ]; then
    XDG_RUNTIME_DIR="/run/user/$(id -u)"
    export XDG_RUNTIME_DIR
fi
if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then
    DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"
    export DBUS_SESSION_BUS_ADDRESS
fi
SRC_DIR=$(cd "$(dirname "$0")" && pwd)
DEVICE="$SRC_DIR/device"
INSTALL_DIR=${FHT_QAM_INSTALL_DIR:-$HOME/.local/share/umeframe-quick-panel}
CFG_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/fht-qam
UNIT_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
if [ -n "${FHT_QAM_DIAGNOSTICS_DIR:-}" ]; then
    DIAGNOSTICS_DIR=$FHT_QAM_DIAGNOSTICS_DIR
elif command -v xdg-user-dir >/dev/null 2>&1; then
    _xdg_download=$(xdg-user-dir DOWNLOAD 2>/dev/null || true)
    if [ -n "$_xdg_download" ] && [ "$_xdg_download" != "$HOME" ]; then
        DIAGNOSTICS_DIR=$_xdg_download
    else
        DIAGNOSTICS_DIR=$HOME/Downloads
    fi
else
    DIAGNOSTICS_DIR=$HOME/Downloads
fi
PORT=${FHT_QAM_PORT:-17872}

PY=$(command -v python3 || true)
[ -n "$PY" ] || PY=/usr/bin/python3
[ -x "$PY" ] || { echo "python3 not found"; exit 1; }

echo "[1/5] Copying files to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR/lang" "$CFG_DIR" "$UNIT_DIR" "$DIAGNOSTICS_DIR"
cp "$DEVICE/fht_qamd.py" "$INSTALL_DIR/fht_qamd.py"
cp "$DEVICE/fht_qam.js" "$INSTALL_DIR/fht_qam.js"
[ -f "$SRC_DIR/VERSION" ] && cp "$SRC_DIR/VERSION" "$INSTALL_DIR/VERSION" || true
rm -rf "$INSTALL_DIR/lang"
cp -a "$DEVICE/lang" "$INSTALL_DIR/lang"
if [ -d "$DEVICE/patch/prebuilt" ]; then
    rm -rf "$INSTALL_DIR/patch"
    mkdir -p "$INSTALL_DIR/patch"
    cp -a "$DEVICE/patch/prebuilt" "$INSTALL_DIR/patch/prebuilt"
fi
chmod 755 "$INSTALL_DIR/fht_qamd.py"

echo "[2/5] Installing user service"
sed -e "s|@PY@|$PY|g" -e "s|@INSTALL@|$INSTALL_DIR|g" \
    "$DEVICE/fht-qam.service.in" > "$UNIT_DIR/fht-qam.service"

echo "[3/5] Reloading user systemd"
systemctl --user daemon-reload

# Record Framely ownership so the daemon can notify Framely to remove its
# registry entry when the panel's own uninstall flow runs.
printf '%s\n' "${FRAMELY_PLUGIN_ID:-ume.umeframe-quick-panel}" > "$INSTALL_DIR/.framely-managed"

echo "[4/5] Starting service (Framely-managed; autostart disabled)"
systemctl --user disable fht-qam.service >/dev/null 2>&1 || true
systemctl --user restart fht-qam.service

echo "[5/5] Waiting for the daemon's local API"
i=0
while [ $i -lt 20 ]; do
    if "$PY" - "$PORT" <<'EOF' >/dev/null 2>&1
import json, sys, urllib.request
urllib.request.urlopen("http://127.0.0.1:%s/health" % sys.argv[1], timeout=1).read()
EOF
    then
        echo "OK: UmeFrame Quick Panel daemon is up on 127.0.0.1:$PORT"
        echo "QAM: open the Quick Access Menu and look for the hand tab right of '?'."
        echo "If SteamVR was already running and the tab is missing, restart SteamVR."
        echo "Log: $CFG_DIR/qam.log"
        exit 0
    fi
    i=$((i + 1))
    sleep 0.5
done
echo "Daemon did not answer on port $PORT; check: journalctl --user -u fht-qam.service -n 50 --no-pager"
exit 1
