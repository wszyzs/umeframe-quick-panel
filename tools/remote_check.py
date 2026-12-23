#!/usr/bin/env python3
"""Read-only: check Quick Panel injection in every GamepadUI target (run on Frame)."""
import json
import sys
import urllib.request
import fht_qamd

JS = r"""
(function(){
  var root = document.getElementById('QuickAccess-Menu');
  var tabs = root ? Array.prototype.slice.call(root.querySelectorAll('[role="tab"]')).map(function(t){
    return {id: t.id || '', label: t.getAttribute('aria-label') || (t.textContent || '').trim().slice(0, 12),
            sel: t.getAttribute('aria-selected')};
  }) : [];
  var wrappers = root ? Array.prototype.slice.call(root.querySelectorAll('[id^="quickaccess_content_"]')).map(function(b){
    var w = b.parentElement;
    return {id: b.id, wrap: w ? w.id : '', display: w ? w.style.display : ''};
  }) : [];
  return JSON.stringify({
    href: location.href.slice(0, 80), title: document.title.slice(0, 80),
    qam: !!root, fhtInstalled: !!window.__fhtQam,
    tab: !!document.getElementById('fht-qam-tab'), panel: !!document.getElementById('fht-qam-panel'),
    tabs: tabs, wrappers: wrappers,
    debug: window.__fhtQam && window.__fhtQam.debug ? window.__fhtQam.debug() : null
  });
})()
"""


def main():
    targets = json.loads(urllib.request.urlopen("http://127.0.0.1:8081/json/list", timeout=3).read())
    for t in targets:
        if t.get("type") != "page" or not t.get("webSocketDebuggerUrl"):
            continue
        url = (t.get("url") or "")
        if not any(k in url for k in ("barpopup", "gamepadui.main", "frame.menu")):
            continue
        try:
            ws = fht_qamd.WebSocket(t["webSocketDebuggerUrl"], timeout=5)
            ws.connect()
            ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                "params": {"expression": JS, "returnByValue": True}}))
            while True:
                msg = json.loads(ws.recv(timeout=8))
                if msg.get("id") == 1:
                    break
            ws.close()
            val = msg.get("result", {}).get("result", {}).get("value")
            print("=" * 10, url[:80])
            print(val[:2500] if val else json.dumps(msg)[:600])
        except Exception as exc:  # noqa: BLE001
            print("=" * 10, url[:80], "FAILED", type(exc).__name__, exc)


if __name__ == "__main__":
    main()
