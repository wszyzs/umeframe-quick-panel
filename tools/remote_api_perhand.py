#!/usr/bin/env python3
"""On-device API-level per-hand test (no QAM UI needed): real daemon + real files."""
import hashlib
import json
import sys
import time
import urllib.request
from pathlib import Path

HOME = Path.home()
CONF = HOME / ".config/frame-hand-tracking/handtracking.conf"
DRIVER = HOME / ".config/frame-hand-tracking/driver.txt"
MARKER = HOME / ".config/fht-qam/marker"


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def api(action=None, **kw):
    if action is None:
        return json.loads(urllib.request.urlopen("http://127.0.0.1:17872/api/state", timeout=3).read())["state"]
    body = {"action": action}
    body.update(kw)
    req = urllib.request.Request("http://127.0.0.1:17872/api/action", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=5).read())


def drv():
    return DRIVER.read_text(encoding="utf-8")


def main():
    before = {"conf": sha(CONF), "driver": sha(DRIVER), "marker": MARKER.is_file()}
    out = {}
    assert api()["perHand"] is True, "perHand capability not detected"
    api("backup_apply")
    assert api()["modifiedApplied"] and api()["backupExists"]

    api("set_perm_off", side="left", on=True)
    assert api()["permanentOffLeft"] is True
    assert "hand_off_left = 1" in drv(), "hand_off_left not written"
    out["permOffLeft"] = "hand_off_left = 1"
    api("set_perm_off", side="left", on=False)
    assert "hand_off_left = 0" in drv()
    out["permOffLeftCleared"] = "hand_off_left = 0"

    api("set_perm_on", side="left", on=True)
    assert api()["permanentEnableLeft"] is True
    assert "controllers_with_hands_left = false" in drv()
    out["permOnLeft"] = "controllers_with_hands_left = false"
    api("set_perm_on", side="left", on=False)
    assert "controllers_with_hands_left = true" in drv()
    out["permOnLeftCleared"] = "controllers_with_hands_left = true"

    # zero-cooldown must not stick
    api("set_cooldown", sec=0)
    r = api("force", side="left")
    assert r.get("ok") and r["state"]["force"] is None, r
    out["zeroCooldownNoForce"] = True

    api("set_cooldown", sec=2)
    r = api("force", side="left")
    assert r.get("ok") and r["state"]["force"]["mode"] == "left", r
    assert "controllers_with_hands_left = false" in drv()
    out["forceLeftStarted"] = True
    time.sleep(3.2)
    assert api()["force"] is None, "force not expired"
    assert "controllers_with_hands_left = true" in drv(), "driver key not restored after force"
    out["forceLeftExpiredAndRestored"] = True
    api("set_cooldown", sec=5)

    # permanent off both -> master off + popup + switches reset
    api("set_perm_off", side="left", on=True)
    r = api("set_perm_off", side="right", on=True)
    assert r["ok"] and r["state"]["master"] is False and r["state"]["popupBothOff"] is True, r
    assert not r["state"]["permanentOffLeft"] and not r["state"]["permanentOffRight"]
    out["bothOffTurnsMasterOff"] = True
    api("ack_popups")

    r = api("restore")
    assert r["ok"] and r["state"]["modifiedApplied"] is False and not r["state"]["markerPresent"], r
    after = {"conf": sha(CONF), "driver": sha(DRIVER), "marker": MARKER.is_file()}
    out["filesRestoredByteIdentical"] = (before == after)
    out["before"] = before
    out["after"] = after
    out["state"] = {k: api()[k] for k in ("master", "modifiedApplied", "backupExists", "markerPresent", "perHand")}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
