#!/usr/bin/env python3
"""On-device E2E for the per-hand features (needs the patched driver loaded).

Drives the real QAM panel through CDP: backup -> perm-off left -> perm-on left ->
force left (expires) -> restore. Verifies driver.txt keys and byte-identical restore.
"""
import hashlib
import json
import sys
import time
import urllib.request
from pathlib import Path

import fht_qamd

HOME = Path.home()
CONF = HOME / ".config/frame-hand-tracking/handtracking.conf"
DRIVER = HOME / ".config/frame-hand-tracking/driver.txt"
MARKER = HOME / ".config/fht-qam/marker"


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def api(action=None, payload=None):
    if action is None:
        return json.loads(urllib.request.urlopen("http://127.0.0.1:17872/api/state", timeout=3).read())["state"]
    body = {"action": action}
    if payload:
        body.update(payload)
    req = urllib.request.Request("http://127.0.0.1:17872/api/action", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=5).read())


def find_target():
    for t in json.loads(urllib.request.urlopen("http://127.0.0.1:8081/json/list", timeout=3).read()):
        if t.get("type") == "page" and "vrOverlayKey=valve.steam.gamepadui.barpopup" in (t.get("url") or ""):
            return t
    return None


class C:
    def __init__(self, t):
        self.ws = fht_qamd.WebSocket(t["webSocketDebuggerUrl"], timeout=10)
        self.ws.connect()
        self.n = 0

    def ev(self, expr):
        self.n += 1
        mid = self.n
        self.ws.send(json.dumps({"id": mid, "method": "Runtime.evaluate",
                                 "params": {"expression": expr, "returnByValue": True, "awaitPromise": True}}))
        while True:
            msg = json.loads(self.ws.recv(timeout=10))
            if msg.get("id") == mid:
                r = msg.get("result", {})
                if r.get("exceptionDetails"):
                    raise RuntimeError("JS: " + json.dumps(r["exceptionDetails"])[:400])
                return r.get("result", {}).get("value")


def wait(fn, timeout=10, what=""):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
            last = v
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.25)
    raise AssertionError("timeout %s (last=%r)" % (what, last))


def main():
    before = {"conf": sha(CONF), "driver": sha(DRIVER), "marker": MARKER.is_file()}
    t = find_target()
    assert t, "no barpopup target (QAM closed?)"
    c = C(t)
    SR = "document.getElementById('fht-qam-root').shadowRoot"
    out = {}
    assert c.ev("!!document.getElementById('fht-qam-tab')"), "tab missing"
    c.ev("document.getElementById('fht-qam-tab').click()")
    wait(lambda: c.ev("document.getElementById('fht-qam-panel').style.display") == "flex", 6, "panel visible")

    # backup (apply button is visible only while not applied)
    c.ev(SR + ".getElementById('gearBtn').click()")
    time.sleep(0.4)
    if c.ev(SR + ".getElementById('applyBtn').style.display") != "none":
        c.ev(SR + ".getElementById('applyBtn').click()")
    wait(lambda: api()["modifiedApplied"] and api()["backupExists"], 8, "backup applied")
    time.sleep(0.4)
    c.ev(SR + ".getElementById('doneBtn').click()")
    time.sleep(0.4)
    out["perHandCapable"] = api()["perHand"]
    out["permEnabledInUi"] = c.ev(SR + ".getElementById('permLeft').disabled") is False

    def driver_text():
        return DRIVER.read_text(encoding="utf-8")

    # permanent off left
    c.ev(SR + ".getElementById('permLeft').click()")
    wait(lambda: api()["permanentOffLeft"] is True, 8, "perm off left")
    wait(lambda: "hand_off_left = 1" in driver_text(), 6, "driver hand_off_left=1")
    out["permOffLeftKey"] = True
    c.ev(SR + ".getElementById('permLeft').click()")
    wait(lambda: api()["permanentOffLeft"] is False, 8, "perm off left cleared")
    wait(lambda: "hand_off_left = 0" in driver_text(), 6, "driver hand_off_left=0")

    # permanent enable left
    c.ev(SR + ".getElementById('permOnLeft').click()")
    wait(lambda: api()["permanentEnableLeft"] is True, 8, "perm on left")
    wait(lambda: "controllers_with_hands_left = false" in driver_text(), 6, "driver cwh_left=false")
    out["permOnLeftKey"] = True
    c.ev(SR + ".getElementById('permOnLeft').click()")
    wait(lambda: api()["permanentEnableLeft"] is False, 8, "perm on left cleared")
    wait(lambda: "controllers_with_hands_left = true" in driver_text(), 6, "driver cwh_left=true")

    # force left (temporary, expires by itself)
    c.ev(SR + ".querySelector('.force-btn[data-force=\\\"left\\\"]').click()")
    wait(lambda: (api().get("force") or {}).get("mode") == "left", 8, "force left active")
    wait(lambda: "controllers_with_hands_left = false" in driver_text(), 6, "driver cwh_left=false (force)")
    out["forceLeftActive"] = True
    wait(lambda: api().get("force") is None, 14, "force left expired")
    wait(lambda: "controllers_with_hands_left = true" in driver_text(), 6, "driver cwh_left restored")

    # restore through settings UI
    c.ev(SR + ".getElementById('gearBtn').click()")
    time.sleep(0.4)
    c.ev(SR + ".getElementById('restoreBtn').click()")
    wait(lambda: c.ev(SR + ".getElementById('restoreBackdrop').classList.contains('show')"), 5, "restore modal")
    c.ev(SR + ".getElementById('restoreConfirm').click()")
    wait(lambda: api()["modifiedApplied"] is False and not api()["markerPresent"], 8, "restore done")
    time.sleep(0.6)
    c.ev(SR + ".getElementById('closeSettings').click()")

    after = {"conf": sha(CONF), "driver": sha(DRIVER), "marker": MARKER.is_file()}
    out["filesRestoredByteIdentical"] = (before == after)
    out["before"] = before
    out["after"] = after
    out["state"] = {k: api()[k] for k in ("master", "modifiedApplied", "backupExists", "markerPresent", "perHand", "permanentOffLeft", "permanentEnableLeft", "force")}
    # select a native tab again
    c.ev("(function(){var t=document.querySelector('#QuickAccess-Menu [role=tab][aria-selected=true]'); if(t) t.click();})()")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
