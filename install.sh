#!/bin/sh
# Install UmeFrame Quick Panel for the current user (no sudo, no system files).
# Usage: sh install.sh [--yes] [--quiet] [--framely]
set -eu

FRAMELY=0
QUIET=0
while [ $# -gt 0 ]; do
    case "$1" in
        --yes|-y) ;;
        --quiet|-q) QUIET=1 ;;
        --framely) FRAMELY=1 ;;
        -h|--help)
            echo "Usage: sh install.sh [--yes] [--quiet] [--framely]"
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            echo "Usage: sh install.sh [--yes] [--quiet] [--framely]" >&2
            exit 2
            ;;
    esac
    shift
done

say() {
    [ "$QUIET" = 1 ] || echo "$@"
}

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

say "[1/5] Copying files to $INSTALL_DIR"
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

say "[2/5] Installing user service"
sed -e "s|@PY@|$PY|g" -e "s|@INSTALL@|$INSTALL_DIR|g" \
    "$DEVICE/fht-qam.service.in" > "$UNIT_DIR/fht-qam.service"

say "[3/5] Reloading user systemd"
systemctl --user daemon-reload

if [ "$FRAMELY" = 1 ]; then
    printf '%s\n' "${FRAMELY_PLUGIN_ID:-ume.umeframe-quick-panel}" > "$INSTALL_DIR/.framely-managed"
    say "[4/5] Starting service (Framely-managed; autostart disabled)"
    systemctl --user disable fht-qam.service >/dev/null 2>&1 || true
else
    rm -f "$INSTALL_DIR/.framely-managed"
    say "[4/5] Starting service"
    systemctl --user enable fht-qam.service >/dev/null 2>&1 || true
fi
systemctl --user restart fht-qam.service

say "[5/5] Waiting for the daemon's local API"
i=0
while [ $i -lt 20 ]; do
    if "$PY" - "$PORT" <<'EOF' >/dev/null 2>&1
import json, sys, urllib.request
urllib.request.urlopen("http://127.0.0.1:%s/health" % sys.argv[1], timeout=1).read()
EOF
    then
        say "OK: UmeFrame Quick Panel daemon is up on 127.0.0.1:$PORT"
        say "QAM: open the Quick Access Menu and look for the hand tab right of '?'."
        say "If SteamVR was already running and the tab is missing, restart SteamVR."
        say "Log: $CFG_DIR/qam.log"
        exit 0
    fi
    i=$((i + 1))
    sleep 0.5
done
echo "Daemon did not answer on port $PORT; check: journalctl --user -u fht-qam.service -n 50 --no-pager" >&2
exit 1
