#!/usr/bin/env python3
"""On-device end-to-end check: drives the real injected panel inside the real QAM
(barpopup overlay) through CDP clicks, then restores everything.

Safe by design: uses the panel's own backup/restore, and verifies the UmeFrame
files come back byte-identical.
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


def wait(fn, timeout=8, what=""):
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
    assert t, "no barpopup target"
    c = C(t)
    SR = "document.getElementById('fht-qam-root').shadowRoot"
    out = {}
    assert c.ev("!!document.getElementById('fht-qam-tab')"), "tab missing"
    out["tabs"] = c.ev("Array.from(document.querySelectorAll('#QuickAccess-Menu [role=tab]')).map(t => t.id || t.getAttribute('aria-label'))")
    c.ev("document.getElementById('fht-qam-tab').click()")
    wait(lambda: c.ev("document.getElementById('fht-qam-panel').style.display") == "flex", 6, "panel visible")
    out["panelShown"] = True
    out["title"] = wait(lambda: c.ev(SR + " && " + SR + ".querySelector('.title').textContent"), 6, "title")
    out["firstRunSettings"] = wait(lambda: c.ev(SR + ".getElementById('settingsBackdrop').classList.contains('show')"), 6, "settings")

    # apply backup through the real button
    c.ev(SR + ".getElementById('applyBtn').click()")
    wait(lambda: api()["backupExists"] and api()["modifiedApplied"], 8, "backup applied")
    out["backupApplied"] = True
    out["umeLang"] = api()["umeLang"]

    # master off / on
    c.ev(SR + ".getElementById('doneBtn').click()")
    time.sleep(0.3)
    c.ev(SR + ".getElementById('masterSwitch').click()")
    wait(lambda: api()["master"] is False, 8, "master off")
    out["masterOffConf"] = "enabled = 0" in CONF.read_text(encoding="utf-8")
    out["markerAfterChange"] = MARKER.is_file()
    c.ev(SR + ".getElementById('masterSwitch').click()")
    wait(lambda: api()["master"] is True, 8, "master on")

    # restore via settings UI
    c.ev(SR + ".getElementById('gearBtn').click()")
    time.sleep(0.3)
    c.ev(SR + ".getElementById('restoreBtn').click()")
    wait(lambda: c.ev(SR + ".getElementById('restoreBackdrop').classList.contains('show')"), 5, "restore modal")
    c.ev(SR + ".getElementById('restoreConfirm').click()")
    wait(lambda: api()["modifiedApplied"] is False and not api()["markerPresent"], 8, "restore done")
    c.ev(SR + ".getElementById('closeSettings').click()")

    after = {"conf": sha(CONF), "driver": sha(DRIVER), "marker": MARKER.is_file()}
    out["filesRestoredByteIdentical"] = (before["conf"] == after["conf"] and before["driver"] == after["driver"] and before["marker"] == after["marker"])
    out["before"] = before
    out["after"] = after
    out["state"] = {k: api()[k] for k in ("master", "modifiedApplied", "backupExists", "markerPresent", "umeLang", "perHand", "compatible")}
    # leave our tab selected but panel closed is not possible; switch back to a native tab
    c.ev("(function(){var t=document.querySelector('#QuickAccess-Menu [role=tab][aria-selected=true]'); if(t) t.click();})()")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
