#!/usr/bin/env python3
"""Open the QAM on the Frame via the dashboard bar's battery icon (CDP click)."""
import json
import sys
import urllib.request
import fht_qamd

FIND = r"""
(function(){
  var all = Array.prototype.slice.call(document.querySelectorAll('[role="button"],[aria-label],[description]'));
  var hit = all.filter(function(e){
    var a = ((e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('description') || ''));
    return /电量|电源设置|battery/i.test(a) && e.getBoundingClientRect().width > 0;
  });
  if (!hit.length) return JSON.stringify({found: 0});
  // click the outermost button that contains the battery element
  var t = hit[0];
  var btn = t.closest ? (t.closest('[role="button"]') || t) : t;
  var r = btn.getBoundingClientRect();
  btn.click();
  return JSON.stringify({found: hit.length, clicked: true, cls: String(btn.className).slice(0, 80),
                         r: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]});
})()
"""

targets = json.loads(urllib.request.urlopen("http://127.0.0.1:8081/json/list", timeout=3).read())
t = None
for x in targets:
    if x.get("type") == "page" and "vrOverlayKey=valve.steam.gamepadui.bar" in (x.get("url") or ""):
        t = x
        break
if not t:
    print("no bar target")
    sys.exit(1)
ws = fht_qamd.WebSocket(t["webSocketDebuggerUrl"], timeout=8)
ws.connect()
ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": FIND, "returnByValue": True}}))
while True:
    msg = json.loads(ws.recv(timeout=10))
    if msg.get("id") == 1:
        break
print(msg.get("result", {}).get("result", {}).get("value"))
ws.close()
