#!/bin/sh
# Read-only diagnostics for UmeFrame Quick Panel. Writes nothing.
set -eu
INSTALL_DIR=${FHT_QAM_INSTALL_DIR:-$HOME/.local/share/umeframe-quick-panel}
CFG_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/fht-qam
BACKUP_DIR=${XDG_DATA_HOME:-$HOME/.local/share}/umeframe-quick-panel-backup
PORT=${FHT_QAM_PORT:-17872}
PY=$(command -v python3 || true)
[ -n "$PY" ] || PY=/usr/bin/python3

echo "== service =="
systemctl --user status fht-qam.service --no-pager -n 8 2>&1 | head -n 20 || true
echo
echo "== API state =="
"$PY" - "$PORT" <<'EOF' 2>&1 || echo "API not reachable"
import json, sys, urllib.request
r = json.loads(urllib.request.urlopen("http://127.0.0.1:%s/api/state" % sys.argv[1], timeout=2).read())
print(json.dumps(r["state"], indent=2, ensure_ascii=False))
EOF
echo
echo "== files =="
ls -l "$INSTALL_DIR" "$CFG_DIR" 2>&1 || true
ls -l "$BACKUP_DIR" 2>&1 || true
echo
echo "== CDP targets (8081) =="
"$PY" - <<'EOF' 2>&1 || true
import json, urllib.request
try:
    ts = json.loads(urllib.request.urlopen("http://127.0.0.1:8081/json/list", timeout=2).read())
    for t in ts:
        print(t.get("type"), "|", t.get("title"), "|", t.get("url"))
except Exception as e:
    print("no CDP at 8081:", e)
EOF
echo
echo "== daemon log (tail) =="
tail -n 20 "$CFG_DIR/qam.log" 2>&1 || true
