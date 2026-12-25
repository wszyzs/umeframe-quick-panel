#!/usr/bin/env python3
"""End-to-end browser test for the injected QAM frontend.

Headless Chrome loads a fake GamepadUI page (a native-looking `?` tab bar),
the real device/fht_qam.js is injected, and the real fht_qamd.py daemon runs
against a throw-away HOME under .tmp/. Exercises the tab injection, the shadow
DOM panel and backend actions through real clicks.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "device"))
sys.path.insert(0, str(ROOT / "tests"))
import fht_qamd  # noqa: E402
import patch_fixture as pfx  # noqa: E402

CHROME = os.environ.get("CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
DAEMON_PORT = 17899
SITE_PORT = 17898
CDP_PORT = 9333


def write(p: Path, text, binary=False):
    p.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        p.write_bytes(text.encode() if isinstance(text, str) else text)
    else:
        p.write_text(text, encoding="utf-8")


def make_home():
    home = ROOT / ".tmp" / ("browser-" + uuid.uuid4().hex)
    install = home / "install"
    write(install / "fht_qam.js", (ROOT / "device" / "fht_qam.js").read_text(encoding="utf-8"))
    write(install / "VERSION", (ROOT / "VERSION").read_text(encoding="utf-8"))
    write(install / "lang" / "zh" / "fht_settings", "ZH", True)
    write(install / "lang" / "zh" / "settings.rml", "ZH-RML")
    write(install / "lang" / "zh-Hant" / "fht_settings", "HANTSETTINGS", True)
    write(install / "lang" / "zh-Hant" / "settings.rml", "HANT-RML")
    write(install / "lang" / "zh-Hant" / "simhei.ttf", "HANT-FONT", True)
    cfg = home / ".config" / "frame-hand-tracking"
    write(cfg / "handtracking.conf", "enabled = 1\nbackend = meta\numetrack_backbone = cdsp_hmx\n")
    write(cfg / "driver.txt", "controllers_with_hands = true\n")
    write(cfg / "fast_hands", "60")
    share = home / ".local" / "share" / "frame-hand-tracking"
    write(share / "bin" / "fht_settings", "EN", True)
    write(share / "share" / "fht_settings" / "settings.rml", "EN-RML")
    write(share / "VERSION", "UmeFrame 1.2.0\n")
    # Synthetic pristine/patched binary pair + builtin-style patch fixture so the
    # Settings entry flow can run against the real daemon without real binaries.
    qp = fht_qamd.QP_PATCH_VERSION.encode()
    old_tracker = b"hand_off_left hand_force_left PRISTINE-BROWSER-TRACKER " + bytes(range(256)) * 6
    old_driver = b"hand_off_ controllers_with_hands_ PRISTINE-BROWSER-DRIVER " + bytes(range(128)) * 6
    new_tracker = old_tracker + b" QP_PATCH_VERSION=" + qp + b" PATCHED-BROWSER-TRACKER"
    new_driver = old_driver + b" QP_PATCH_VERSION=" + qp + b" PATCHED-BROWSER-DRIVER"
    tracker_path = share / "bin" / "fht-trackerd"
    driver_path = share / "driver" / "fht" / "bin" / "linuxarm64" / "driver_fht.so"
    write(tracker_path, old_tracker, True)
    write(driver_path, old_driver, True)
    fixture = home / "patch-fixture"
    entry, diffs = pfx.make_entry(old_tracker, new_tracker, old_driver, new_driver,
                                  entry_id="browser-1.2.0-arm64", variant="zymooll", upstream="zymooll/UmeFrame", version="1.2.0",
                                  backend="npu", flavor="browser-test", builtin=True)
    pfx.write_prebuilt(fixture, [entry], diffs, flavor="browser-test")
    info = {
        "old_tracker": old_tracker, "new_tracker": new_tracker,
        "old_driver": old_driver, "new_driver": new_driver,
        "tracker_path": tracker_path, "driver_path": driver_path,
        "fixture": fixture, "entry": entry,
    }
    return home, install, info


HARNESS = """<!doctype html><html><head><meta charset="utf-8"><title>Fake GamepadUI QAM</title>
<style>
body{margin:0;background:#05070a;color:#93a0b4;font-family:sans-serif}
#QuickAccess-Menu{position:fixed;right:20px;top:20px;bottom:20px;width:520px;display:flex;flex-direction:column;background:#0a0d12;border:1px solid #1f2836;border-radius:18px;overflow:hidden}
#qam-scroll{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column}
.qam-wrapper{flex:1;min-height:0;display:none;flex-direction:column}
.qam-wrapper.qam-active{display:flex}
.qam-body{padding:24px;font-size:18px}
#qam-tablist{display:flex;gap:8px;padding:10px;border-top:1px solid #1c2532;background:#0b0f15}
.qam-tab{width:52px;height:44px;border-radius:12px;display:flex;align-items:center;justify-content:center;background:#1a222e;color:#c9d4e4;cursor:pointer}
.qam-tab.qam-tab-active{background:#223b58;color:#8ccaff}
</style></head>
<body>
<div id="QuickAccess-Menu">
  <div id="qam-scroll">
    <div class="qam-wrapper qam-active"><div id="quickaccess_content_1" class="qam-body">Battery native</div></div>
    <div class="qam-wrapper"><div id="quickaccess_content_2" class="qam-body">Settings native</div></div>
  </div>
  <div id="qam-tablist" role="tablist">
    <div role="tab" class="qam-tab qam-tab-active" aria-label="Battery" aria-selected="true" aria-controls="quickaccess_content_1" tabindex="0">B</div>
    <div role="tab" class="qam-tab" aria-label="Settings" aria-selected="false" aria-controls="quickaccess_content_2" tabindex="0">S</div>
    <div role="tab" class="qam-tab" aria-label="?" aria-selected="false" aria-controls="quickaccess_content_3" tabindex="0"><svg viewBox="0 0 36 36"><circle cx="18" cy="18" r="12" stroke="currentColor" fill="none"/></svg></div>
  </div>
</div>
<script>
  /* the bundle is injected into the GamepadUI page, like the CDP injector does */
  window.__FHT_QAM_API__ = window.location.origin;
</script>
<script>
  /* React-like stock tablist:
   * - owns aria-selected / className on its stock tabs and re-asserts its own state within
   *   50 ms of any foreign mutation (30 ms timer + childList re-render tick);
   * - spies setAttribute/className on the stock tabs so the test can assert zero adapter writes;
   * - __reactTick() simulates a React re-render without any foreign writes. */
  (function(){
    var stockTabs = Array.prototype.slice.call(document.querySelectorAll('#qam-tablist [role="tab"]'));
    var reactSelected = null;
    stockTabs.forEach(function(t){ if (t.getAttribute('aria-selected') === 'true') reactSelected = t; });
    var reactInternalWrite = false;
    var reassertTimer = null;
    window.__stockSetAttributeCalls = 0;
    window.__stockClassNameSets = 0;
    window.__stockTabWrites = 0;
    window.__reactReasserts = 0;
    window.__reactTicks = 0;
    window.__reactAssertWrites = function(){
      window.__stockSetAttributeCalls = 0; window.__stockClassNameSets = 0; window.__stockTabWrites = 0;
      window.__reactReasserts = 0; window.__reactTicks = 0;
    };
    var classDesc = Object.getOwnPropertyDescriptor(Element.prototype, 'className');
    function writeReactSelection(){
      reactInternalWrite = true;
      try {
        stockTabs.forEach(function(t){
          var on = t === reactSelected;
          var origSet = t.__origSetAttribute;
          if (t.getAttribute('aria-selected') !== String(on)) origSet.call(t, 'aria-selected', String(on));
          if (t.classList.contains('qam-tab-active') !== on) {
            if (classDesc && classDesc.set) classDesc.set.call(t, 'qam-tab' + (on ? ' qam-tab-active' : ''));
            else t.classList.toggle('qam-tab-active', on);
          }
        });
      } finally { reactInternalWrite = false; }
    }
    function reactRenderTick(){
      window.__reactTicks += 1;
      var scroll = document.getElementById('qam-scroll');
      if (!scroll) return;
      var tick = document.createElement('span');
      tick.setAttribute('data-react-tick', '1');
      tick.style.display = 'none';
      scroll.appendChild(tick);
      setTimeout(function(){ if (tick.parentNode) tick.parentNode.removeChild(tick); }, 0);
    }
    function scheduleReactReassert(){
      if (reassertTimer) return;
      reassertTimer = setTimeout(function(){
        reassertTimer = null;
        window.__reactReasserts += 1;
        writeReactSelection();
        reactRenderTick();
      }, 30);
    }
    window.__reactTick = function(){ writeReactSelection(); reactRenderTick(); return true; };
    window.__reactSelectTab = function(label){
      var hit = null;
      stockTabs.forEach(function(t){ if (t.getAttribute('aria-label') === label) hit = t; });
      if (!hit) return false;
      reactSelected = hit;
      writeReactSelection();
      reactRenderTick();
      return true;
    };
    stockTabs.forEach(function(tab){
      var origSet = tab.setAttribute.bind(tab);
      tab.__origSetAttribute = origSet;
      tab.setAttribute = function(name, value){
        if (!reactInternalWrite) {
          window.__stockSetAttributeCalls += 1;
          window.__stockTabWrites += 1;
          if (name === 'aria-selected' || name === 'class' || name === 'className') scheduleReactReassert();
        }
        return origSet(name, value);
      };
      if (classDesc && classDesc.get && classDesc.set) {
        Object.defineProperty(tab, 'className', {
          configurable: true,
          get: function(){ return classDesc.get.call(this); },
          set: function(value){
            if (!reactInternalWrite) {
              window.__stockClassNameSets += 1;
              window.__stockTabWrites += 1;
              scheduleReactReassert();
            }
            classDesc.set.call(this, value);
          }
        });
      }
      tab.addEventListener('click', function(){ reactSelected = tab; writeReactSelection(); });
      var mo = new MutationObserver(function(){
        var inconsistent = stockTabs.some(function(t){
          var on = t === reactSelected;
          return (t.getAttribute('aria-selected') === 'true') !== on || t.classList.contains('qam-tab-active') !== on;
        });
        if (inconsistent) scheduleReactReassert();
      });
      mo.observe(tab, { attributes: true, attributeFilter: ['aria-selected', 'class'] });
    });
  })();
</script>
<script src="/fht_qam.js"></script>
</body></html>"""


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _proxy_api(self, method):
        path = urllib.parse.urlparse(self.path).path
        if path not in ("/health", "/api/state", "/api/action", "/api/diagnostics"):
            return False
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else None
        headers = {}
        if method == "POST":
            headers["Content-Type"] = self.headers.get("Content-Type", "application/json")
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (DAEMON_PORT, self.path),
            data=body, headers=headers, method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                status = resp.status
                data = resp.read()
                resp_headers = dict(resp.headers.items())
        except urllib.error.HTTPError as exc:
            status = exc.code
            data = exc.read()
            resp_headers = dict(exc.headers.items()) if exc.headers else {}
        except Exception:
            self.send_response(502)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        self.send_response(status)
        for key in ("Content-Type", "Content-Disposition", "Cache-Control"):
            if key in resp_headers:
                self.send_header(key, resp_headers[key])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        return True

    def do_GET(self):
        if self._proxy_api("GET"):
            return
        super().do_GET()

    def do_POST(self):
        if self._proxy_api("POST"):
            return
        self.send_error(404)


def serve_site():
    os.chdir(str(ROOT / "device"))
    srv = ThreadingHTTPServer(("127.0.0.1", SITE_PORT), Quiet)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def start_chrome(profile):
    args = [
        CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
        "--remote-debugging-port=%d" % CDP_PORT, "--user-data-dir=" + str(profile),
        "--window-size=520,1400", "about:blank",
    ]
    return subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def page_ws(timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            ts = json.loads(urllib.request.urlopen("http://127.0.0.1:%d/json/list" % CDP_PORT, timeout=1).read())
            for t in ts:
                if t.get("type") == "page" and "about:blank" in t.get("url", "") or (t.get("type") == "page" and "harness" in t.get("url", "")):
                    return t["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError("chrome CDP not ready")


class CDP:
    def __init__(self, ws_url):
        self.ws = fht_qamd.WebSocket(ws_url, timeout=10)
        self.ws.connect()
        self.n = 0

    def call(self, method, params=None):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv(timeout=15))
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError("CDP error: %s" % msg["error"])
                return msg.get("result", {})

    def ev(self, expr, timeout=15):
        r = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        res = r.get("result", {})
        if r.get("exceptionDetails"):
            raise RuntimeError("JS exception: %s" % json.dumps(r["exceptionDetails"])[:600])
        return res.get("value")


def wait(predicate, timeout=10, what="condition"):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            v = predicate()
            if v:
                return v
            last = v
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.2)
    raise AssertionError("timeout waiting for %s (last=%r)" % (what, last))


def main():
    home, install, fixture = make_home()
    i18n = json.loads((ROOT / "src" / "i18n.json").read_text(encoding="utf-8"))

    def tr(lang, key, **kw):
        text = i18n[lang][key]
        for k, v in kw.items():
            text = text.replace("{" + k + "}", str(v))
        return text

    env = dict(os.environ)
    env.pop("FHT_QAM_DRIVER_PATH", None)
    env.pop("FHT_QAM_TRACKER_PATH", None)
    env.update({
        "FHT_QAM_HOME": str(home), "FHT_QAM_NO_SYSTEMCTL": "1",
        "FHT_QAM_CDP_PORTS": str(CDP_PORT), "FHT_QAM_INJECT_INTERVAL": "0.5",
        "FHT_QAM_TEST_NO_UNINSTALL": "1", "FHT_QAM_UME_VERSION": "1.2.0",
        "FHT_QAM_PORT": str(DAEMON_PORT),
        "FHT_QAM_UNINSTALL_STAGE_DELAY": "0.35",
        "FHT_QAM_PATCH_PREBUILT_DIR": str(fixture["fixture"]),
        "FHT_QAM_PATCH_STAGE_DIR": str(install / "patch-stage"),
        "FHT_QAM_PATCH_INDEX_URL": "",
    })
    daemon = subprocess.Popen([sys.executable, str(ROOT / "device" / "fht_qamd.py"), "--home", str(home),
                               "--port", str(DAEMON_PORT)],
                              env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    site = serve_site()
    profile = ROOT / ".tmp" / ("chrome-" + uuid.uuid4().hex)
    chrome = start_chrome(profile)
    try:
        wait(lambda: urllib.request.urlopen("http://127.0.0.1:%d/health" % DAEMON_PORT, timeout=1).status == 200, 15, "daemon")
        cdp = CDP(page_ws())
        write(ROOT / "device" / "harness.html", HARNESS)
        cdp.call("Page.enable")
        cdp.call("Page.navigate", {"url": "http://127.0.0.1:%d/harness.html" % SITE_PORT})
        wait(lambda: cdp.ev("document.readyState") == "complete", 10, "page load")
        # 1) tab injected right after the native '?' tab
        wait(lambda: cdp.ev("!!document.getElementById('fht-qam-tab')"), 10, "tab injection")
        order = cdp.ev("Array.from(document.querySelectorAll('#qam-tablist [role=tab]')).map(n => n.getAttribute('aria-label'))")
        assert order == ["Battery", "Settings", "?", "UmeFrame Quick Panel"], order
        assert cdp.ev("!!document.getElementById('fht-qam-root').shadowRoot"), "shadow root"
        print("ok: tab injected after '?'")

        # 2) panel opens and first run shows settings
        cdp.ev("document.getElementById('fht-qam-tab').click()")
        wait(lambda: cdp.ev("document.getElementById('fht-qam-panel').style.display") == "flex", 5, "panel shown")
        assert cdp.ev("!!document.getElementById('fht-qam-root').shadowRoot"), "shadow root"
        SR = "document.getElementById('fht-qam-root').shadowRoot"
        wait(lambda: cdp.ev(SR + ".getElementById('settingsBackdrop').classList.contains('show')"), 8, "first-run settings")
        wait(lambda: cdp.ev("(function(){var s=" + SR + ";return s.getElementById('masterSwitch').disabled === true && s.getElementById('forceBothBtn').disabled === true;})()"), 5, "no-backup gate rendered")
        print("ok: first run opens settings")
        # no-backup gate: every UmeFrame-modifying control disabled, only gear/language/open/backup allowed
        import json as _json
        gm = cdp.ev("(function(){var s=" + SR + ";var ids=['masterSwitch','forceBothBtn','permLeft','permRight','permOnLeft','permOnRight','cooldownRange','cooldownInput','cooldownUp','cooldownDown','protectionSwitch','restoreBtn','updateBtn','uninstallBtn'];var out={};ids.forEach(function(i){out[i]=s.getElementById(i).disabled;});out.gearBtn=s.getElementById('gearBtn').disabled;out.langBtn=s.getElementById('languageBtn').disabled;out.open=s.getElementById('openUmeFrameBtn').disabled;out.apply=s.getElementById('applyBtn').disabled;return JSON.stringify(out);})()")
        g = _json.loads(gm)
        for k in ('masterSwitch', 'forceBothBtn', 'permLeft', 'permRight', 'permOnLeft', 'permOnRight',
                  'cooldownRange', 'cooldownInput', 'cooldownUp', 'cooldownDown',
                  'protectionSwitch', 'restoreBtn', 'updateBtn', 'uninstallBtn'):
            assert g[k] is True, ("should be disabled without backup", k, g)
        for k in ('gearBtn', 'langBtn', 'open', 'apply'):
            assert g[k] is False, ("should stay enabled without backup", k, g)
        print("ok: no-backup gate disables all UmeFrame-modifying controls")
        # the settings modal (incl. the Modify and Back Up button at its top) must fit inside the QAM pane
        rects = cdp.ev("(function(){var sr=" + SR + ";var a=sr.getElementById('applyBtn').getBoundingClientRect();var m=sr.getElementById('settingsBackdrop').querySelector('.modal').getBoundingClientRect();return JSON.stringify({a:[a.top,a.bottom],m:[m.top,m.bottom],vh:innerHeight});})()")
        import json as _json
        r = _json.loads(rects)
        assert r["a"][0] >= 0 and r["a"][1] <= r["vh"], r
        assert r["m"][0] >= 0 and r["m"][1] <= r["vh"] + 1, r

        # 2b) React-like stock tablist (GLM regression):
        #   (A) zero setAttribute/className calls on stock tabs during activation and 5s of ticks
        #   (B) no bounce across 10 mock re-render ticks, bounded sync rate
        cdp.ev("window.__reactAssertWrites()")
        cdp.ev("document.getElementById('fht-qam-tab').click()")  # activation path
        time.sleep(0.2)
        tabstat = json.loads(cdp.ev("""(function(){
          var stock = [].slice.call(document.querySelectorAll('#qam-tablist [role=tab]')).filter(function(t){return t.id !== 'fht-qam-tab';});
          var sel = stock.filter(function(t){return t.getAttribute('aria-selected') === 'true';})[0];
          var ours = document.getElementById('fht-qam-tab');
          return JSON.stringify({
            setCalls: window.__stockSetAttributeCalls || 0, classSets: window.__stockClassNameSets || 0,
            writes: window.__stockTabWrites || 0,
            stockSelected: sel ? sel.getAttribute('aria-label') : null,
            stockClassActive: sel ? sel.classList.contains('qam-tab-active') : null,
            stockOpacity: sel ? getComputedStyle(sel).opacity : null,
            ourSelected: ours.getAttribute('aria-selected'),
            ourOpacity: getComputedStyle(ours).opacity,
            lightStyle: !!document.getElementById('fht-qam-light-style'),
            panelDisplay: document.getElementById('fht-qam-panel').style.display
          });})()"""))
        print("react-safe activation state:", tabstat)
        assert tabstat["writes"] == 0 and tabstat["setCalls"] == 0 and tabstat["classSets"] == 0, tabstat
        assert tabstat["stockSelected"] == "Battery" and tabstat["stockClassActive"] is True, tabstat
        assert tabstat["stockOpacity"] == "0.68", tabstat
        assert tabstat["ourSelected"] == "true" and tabstat["ourOpacity"] == "1" and tabstat["lightStyle"] is True, tabstat
        assert tabstat["panelDisplay"] == "flex", tabstat

        sync0 = cdp.ev("window.__fhtQam.debug().syncs")
        t0 = time.time()
        for tick in range(10):
            cdp.ev("window.__reactTick()")
            time.sleep(0.12)
            assert cdp.ev("document.getElementById('fht-qam-panel').style.display") == "flex", ("panel bounced on tick", tick)
            assert cdp.ev("document.getElementById('fht-qam-tab').getAttribute('aria-selected')") == "true", ("our tab lost selection", tick)
        while time.time() - t0 < 5.0:
            time.sleep(0.1)
            assert cdp.ev("document.getElementById('fht-qam-panel').style.display") == "flex", "panel bounced during 5s soak"
        elapsed = time.time() - t0
        sync1 = cdp.ev("window.__fhtQam.debug().syncs")
        rate = (sync1 - sync0) / elapsed
        after = json.loads(cdp.ev("""(function(){return JSON.stringify({
          setCalls: window.__stockSetAttributeCalls || 0, classSets: window.__stockClassNameSets || 0,
          writes: window.__stockTabWrites || 0, reasserts: window.__reactReasserts || 0,
          ticks: window.__reactTicks || 0, panel: document.getElementById('fht-qam-panel').style.display,
          ourSelected: document.getElementById('fht-qam-tab').getAttribute('aria-selected')
        });})()"""))
        print("react-safe soak:", {"syncs": sync1 - sync0, "seconds": round(elapsed, 2), "sync_per_sec": round(rate, 2), **after})
        assert after["writes"] == 0 and after["setCalls"] == 0 and after["classSets"] == 0, after
        assert after["reasserts"] == 0, after
        assert after["ticks"] >= 10 and after["panel"] == "flex" and after["ourSelected"] == "true", after
        assert rate < 10.0, ("sync rate too high", rate)
        # transient React selection change then revert before confirmation must not bounce
        cdp.ev("window.__reactSelectTab('?')")
        time.sleep(0.12)
        assert cdp.ev("document.getElementById('fht-qam-panel').style.display") == "flex", "bounced on transient native selection"
        cdp.ev("window.__reactSelectTab('Battery')")
        time.sleep(0.45)
        assert cdp.ev("document.getElementById('fht-qam-panel').style.display") == "flex", "bounced after transient native selection reverted"
        print("ok: zero stock-tab writes, no bounce across 10 ticks + 5s soak, sync rate", round(rate, 2), "/s")

        # 3) apply backup through a real button click
        conf_path = home / ".config" / "frame-hand-tracking" / "handtracking.conf"
        orig_conf = conf_path.read_text(encoding="utf-8")
        cdp.ev(SR + ".getElementById('applyBtn').click()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.backupExists)"), 8, "backup applied")
        print("ok: Modify and Back Up works")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is False, 8, "unlocked after backup")
        assert cdp.ev(SR + ".getElementById('forceBothBtn').disabled") is False
        assert cdp.ev(SR + ".getElementById('protectionSwitch').disabled") is False
        print("ok: controls unlock after backup")

        # 3b) backup-missing dialog: checkbox is a real clickable control via mouse input,
        #     main-page yellow bar is suppressed (hint lives in Settings only), 否 -> safe,
        #     是 -> continue (writes enabled, restore disabled), apply-and-backup rebuilds
        #     the baseline and re-enables restore.
        def page_click(pt):
            cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": pt[0], "y": pt[1], "button": "left", "clickCount": 1})
            cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": pt[0], "y": pt[1], "button": "left", "clickCount": 1})

        def center_of(expr):
            return json.loads(cdp.ev("(function(){var s=" + SR + ";var e=" + expr + ";var b=e.getBoundingClientRect();return JSON.stringify([b.left+b.width/2,b.top+b.height/2]);})()"))

        backup_dir = home / ".local" / "share" / "umeframe-quick-panel-backup"
        moved_backup = home / "backup-moved-away"
        assert backup_dir.is_dir(), "backup dir should exist after apply"
        shutil.move(str(backup_dir), str(moved_backup))
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.backupMissing === true && j.state.showBackupMissingDialog === true)"), 8, "backupMissing dialog state")
        wait(lambda: cdp.ev(SR + ".getElementById('backupMissingBackdrop').classList.contains('show')"), 5, "backup-missing modal shown")
        assert cdp.ev(SR + ".getElementById('safeBar').classList.contains('show')") is False, "main-page yellow bar must be hidden when backup is missing"
        assert cdp.ev(SR + ".getElementById('noBackupWarning').classList.contains('hidden')") is True, "main-page no-backup text hidden while dialog is up"
        assert cdp.ev(SR + ".getElementById('backupMissingNeverBtn').tagName") == "BUTTON", "checkbox is a JS-driven button (Steam CEF cancels native input activation)"
        # Ported from .tmp/backup_missing_stub_check.py: exact zh dialog copy + locked controls
        cdp.ev("fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'set_lang',lang:'zh'})}).then(r=>r.json())")
        wait(lambda: cdp.ev(SR + ".querySelector('.title').textContent") == "摄像头手追", 8, "zh UI for backup-missing copy")
        bm_copy = json.loads(cdp.ev("""(function(){var s=""" + SR + """;
          var g=function(id){return s.getElementById(id);};
          var cls=function(id){var n=g(id);return n?n.className:null;};
          var dis=function(id){var n=g(id);return n?n.disabled:null;};
          var bmBar=g('backupMissingBar');
          return JSON.stringify({
            dialogShow:g('backupMissingBackdrop').classList.contains('show'),
            title:g('backupMissingTitle').textContent,
            body:s.querySelector('[data-i18n="backupMissingBody"]').textContent,
            neverLabel:s.querySelector('[data-i18n="backupMissingNever"]').textContent,
            noText:g('backupMissingNo').textContent, yesText:g('backupMissingYes').textContent,
            neverRole:g('backupMissingNeverBtn').getAttribute('aria-checked'),
            nativeNeverInput:!!s.querySelector('input#backupMissingNever'),
            safeBarCls:cls('safeBar'), bmBarCls:cls('backupMissingBar'), bmBarText:g('backupMissingBarText').textContent,
            bmBarInModal:!!bmBar.closest('.modal'), gearCls:cls('gearBtn'),
            applyDisplay:getComputedStyle(g('applyBtn')).display, noBackupCls:cls('noBackupWarning'),
            disabled:{master:dis('masterSwitch'),forceBoth:dis('forceBothBtn'),protection:dis('protectionSwitch'),
              apply:dis('applyBtn'),restore:dis('restoreBtn'),update:dis('updateBtn'),uninstall:dis('uninstallBtn')}
          });})()"""))
        assert bm_copy["dialogShow"] is True, bm_copy
        assert bm_copy["title"] == tr("zh", "backupMissingTitle"), bm_copy
        assert "备份可能已被删除或移动" in bm_copy["body"], bm_copy
        assert bm_copy["neverLabel"] == tr("zh", "backupMissingNever"), bm_copy
        assert bm_copy["noText"] == tr("zh", "backupMissingNo") and bm_copy["yesText"] == tr("zh", "backupMissingYes"), bm_copy
        assert bm_copy["neverRole"] == "false" and bm_copy["nativeNeverInput"] is False, bm_copy
        assert "show" not in (bm_copy["safeBarCls"] or ""), bm_copy
        assert "show" in (bm_copy["bmBarCls"] or "") and bm_copy["bmBarInModal"] is True, bm_copy
        assert bm_copy["bmBarText"] == tr("zh", "backupMissingBannerSafe"), bm_copy
        assert "hidden" in (bm_copy["noBackupCls"] or ""), bm_copy
        assert bm_copy["disabled"]["master"] is True and bm_copy["disabled"]["forceBoth"] is True, bm_copy
        assert bm_copy["disabled"]["protection"] is True and bm_copy["disabled"]["restore"] is True, bm_copy
        assert bm_copy["disabled"]["apply"] is True and bm_copy["disabled"]["uninstall"] is False, bm_copy
        assert "needs-backup" in (bm_copy["gearCls"] or ""), bm_copy
        print("ok: backup-missing dialog copy + locked controls (zh, ported stub assertions)")
        never_pt = center_of("s.getElementById('backupMissingNeverBtn')")
        page_click(never_pt)
        wait(lambda: cdp.ev(SR + ".getElementById('backupMissingNeverBtn').getAttribute('aria-checked')") == "true", 5, "real mouse click toggles checkbox")
        time.sleep(1.3)  # stay ticked across the next state poll
        assert cdp.ev(SR + ".getElementById('backupMissingNeverBtn').getAttribute('aria-checked')") == "true", "checkbox state lost after state poll"
        page_click(never_pt)
        wait(lambda: cdp.ev(SR + ".getElementById('backupMissingNeverBtn').getAttribute('aria-checked')") == "false", 5, "checkbox untoggles")
        page_click(never_pt)
        wait(lambda: cdp.ev(SR + ".getElementById('backupMissingNeverBtn').getAttribute('aria-checked')") == "true", 5, "checkbox toggles again")
        print("ok: backup-missing checkbox is clickable and stays toggled across polls")
        # 否 -> safe mode: read-only, gear pulse, hint only inside Settings, no main-page yellow bar
        page_click(center_of("s.getElementById('backupMissingNo')"))
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.backupMissingChoice === 'safe')"), 8, "否 -> safe choice persisted")
        wait(lambda: cdp.ev(SR + ".getElementById('backupMissingBackdrop').classList.contains('show')") is False, 5, "dialog closed after 否")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is True, 5, "safe mode is read-only")
        assert cdp.ev(SR + ".getElementById('gearBtn').classList.contains('needs-backup')") is True, "gear pulses in backup-missing safe mode"
        assert cdp.ev(SR + ".getElementById('safeBar').classList.contains('show')") is False, "no main-page yellow bar in safe mode"
        assert cdp.ev("(function(){var s=" + SR + ";var b=s.getElementById('backupMissingBar');return b.classList.contains('show') && !!b.closest('#settingsBackdrop');})()") is True, "backup-missing hint lives in Settings only"
        assert cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.backupMissingNeverShow)") is True, "ticked checkbox persisted as suppress flag"
        wait(lambda: cdp.ev(SR + ".getElementById('backupMissingBarText').textContent") == tr("zh", "backupMissingBannerSafe"), 5, "safe-mode settings hint copy")
        assert cdp.ev(SR + ".getElementById('applyBtn').style.display") == "none", "apply hidden in safe mode"
        print("ok: 否 -> safe mode (read-only, gear pulse, Settings-only hint, no main-page yellow bar)")
        # 是 -> continue mode (via API; the real UI path is the 是 button)
        cdp.ev("fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'backup_missing_choice',choice:'continue',suppress:false})}).then(r=>r.json())")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.backupMissingChoice === 'continue' && j.state.safeMode === false)"), 8, "是 -> continue choice")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is False, 8, "continue mode writes enabled")
        assert cdp.ev(SR + ".getElementById('restoreBtn').disabled") is True, "restore disabled without backup"
        assert cdp.ev(SR + ".getElementById('applyBtn').style.display") != "none", "apply button available to rebuild backup"
        assert cdp.ev(SR + ".getElementById('safeBar').classList.contains('show')") is False, "no main-page yellow bar in continue mode"
        wait(lambda: cdp.ev(SR + ".getElementById('backupMissingBarText').textContent") == tr("zh", "backupMissingBannerContinue"), 5, "continue-mode settings hint copy")
        assert cdp.ev(SR + ".getElementById('restoreBtn').title") == tr("zh", "backupMissingRestoreTitle"), "restore title explains missing backup"
        assert cdp.ev(SR + ".getElementById('baselineNote').classList.contains('show')") is True, "baseline note shown in continue mode"
        assert cdp.ev(SR + ".getElementById('gearBtn').classList.contains('needs-backup')") is False, "gear stops pulsing in continue mode"
        print("ok: 是 -> continue mode (writes enabled, restore disabled, apply available)")
        # rebuild the baseline from the current files -> restore re-enabled, all hints gone
        cdp.ev(SR + ".getElementById('applyBtn').click()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.backupExists === true && j.state.backupMissing === false)"), 10, "backup rebuilt from current files")
        wait(lambda: cdp.ev(SR + ".getElementById('restoreBtn').disabled") is False, 8, "restore re-enabled after rebuild")
        wait(lambda: cdp.ev(SR + ".getElementById('backupMissingBar').classList.contains('show')") is False, 5, "settings hint cleared after rebuild")
        assert cdp.ev(SR + ".getElementById('safeBar').classList.contains('show')") is False, "no main-page yellow bar after rebuild"
        assert cdp.ev(SR + ".getElementById('applyBtn').style.display") == "none", "apply hidden after rebuild"
        st = json.loads(cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>JSON.stringify(j.state))"))
        assert st["backupMissingChoice"] is None, ("previous choice cleared after rebuild", st.get("backupMissingChoice"))
        assert cdp.ev(SR + ".getElementById('baselineNote').classList.contains('show')") is False, "baseline note cleared after rebuild"
        print("ok: apply-and-backup rebuilds baseline; restore re-enabled; backupMissing cleared; hints gone")
        cdp.ev("fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'set_lang',lang:'en'})}).then(r=>r.json())")
        wait(lambda: cdp.ev(SR + ".querySelector('.title').textContent") == "Camera Hand Tracking", 8, "back to en UI")

        # 4) close settings, toggle master off
        cdp.ev(SR + ".getElementById('doneBtn').click()")
        # open Settings via the gear, switch to a native tab and back: the Settings dialog must not stay/reopen
        cdp.ev(SR + ".getElementById('gearBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('settingsBackdrop').classList.contains('show')"), 5, "settings opened by gear")
        t_native = time.time()
        cdp.ev("document.querySelector('#qam-tablist [aria-label=\"Settings\"]').click()")
        wait(lambda: cdp.ev("document.getElementById('fht-qam-panel').style.display") == "none", 5, "native tab hides panel")
        yield_ms = (time.time() - t_native) * 1000
        assert yield_ms <= 350.0, ("native tab yield too slow", yield_ms)
        print("ok: native tab click yields in %.0f ms" % yield_ms)
        cdp.ev("document.getElementById('fht-qam-tab').click()")
        wait(lambda: cdp.ev("document.getElementById('fht-qam-panel').style.display") == "flex", 5, "panel reopened")
        assert cdp.ev(SR + ".getElementById('settingsBackdrop').classList.contains('show')") is False, "settings dialog reopened unexpectedly"
        print("ok: reopening panel does not reopen Settings")
        # 4b) a stable non-click native selection hides ours only after ~2 consecutive syncs
        cdp.ev("window.__reactSelectTab('?')")
        time.sleep(0.09)
        assert cdp.ev("document.getElementById('fht-qam-panel').style.display") == "flex", "bounced on first native-selection sync"
        wait(lambda: cdp.ev("document.getElementById('fht-qam-panel').style.display") == "none", 3, "debounced native switch hides panel")
        assert cdp.ev("document.getElementById('fht-qam-tab').getAttribute('aria-selected')") == "false"
        assert cdp.ev("getComputedStyle(document.querySelector('#qam-tablist [aria-label=\"?\"]')).opacity") == "1"
        cdp.ev("document.getElementById('fht-qam-tab').click()")
        wait(lambda: cdp.ev("document.getElementById('fht-qam-panel').style.display") == "flex", 5, "panel reopened after native switch")
        assert cdp.ev("window.__stockTabWrites") == 0, "stock tab attribute writes occurred"
        print("ok: stable native tab switch is debounced (two syncs) without attribute writes")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is False, 5, "master enabled")
        cdp.ev(SR + ".getElementById('masterSwitch').click()")
        time.sleep(1.0)
        m_off = cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.master)")
        if m_off is not False:
            print("DEBUG master click did not apply; toast=", cdp.ev(SR + ".getElementById('toast').textContent"),
                  "disabled=", cdp.ev(SR + ".getElementById('masterSwitch').disabled"),
                  "toastShown=", cdp.ev(SR + ".getElementById('toast').className"))
        assert m_off is False, "master off"
        print("ok: master switch writes UmeFrame config")

        # 5) force both: three presses
        cdp.ev("(function(){" + SR + ".getElementById('masterSwitch').click()})()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.master)") is True, 8, "master on")
        # 90Hz: mode controls disabled; settings gear still works; back to 60 restores automatically
        fh = home / ".config" / "frame-hand-tracking" / "fast_hands"
        write(fh, "90")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is True, 8, "master disabled at 90Hz")
        assert cdp.ev(SR + ".getElementById('forceBothBtn').disabled") is True
        assert cdp.ev(SR + ".getElementById('permLeft').disabled") is True
        assert cdp.ev(SR + ".getElementById('permOnLeft').disabled") is True
        assert cdp.ev(SR + ".getElementById('cooldownRange').disabled") is True
        assert cdp.ev(SR + ".getElementById('cooldownUp').disabled") is True
        assert cdp.ev(SR + ".getElementById('gearBtn').disabled") is False
        write(fh, "60")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is False, 8, "master re-enabled at 60Hz")
        assert cdp.ev(SR + ".getElementById('forceBothBtn').disabled") is False
        print("ok: 90Hz disables mode controls, 60Hz restores them")
        time.sleep(0.5)
        for i in range(3):
            cdp.ev(SR + ".getElementById('forceBothBtn').click()")
            time.sleep(0.25)
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.force && j.state.force.mode)") == "both", 8, "force active")
        print("ok: Force Both 3-press starts shield")

        # 6) live countdown renders
        wait(lambda: cdp.ev(SR + ".getElementById('lockLabel').textContent") not in ("0.0s", ""), 3, "countdown label")
        print("ok: countdown label:", cdp.ev(SR + ".getElementById('lockLabel').textContent"))

        # 7) permanent enable left: on, then right needs a confirm click
        cdp.ev(SR + ".getElementById('permOnLeft').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('permOnLeft').classList.contains('on')"), 8, "perm left UI on")
        cdp.ev(SR + ".getElementById('permOnRight').click()")
        time.sleep(0.6)
        # first press of the other side must arm, not enable
        armed = cdp.ev(SR + ".getElementById('permOnRight').classList.contains('armed')")
        right_on = cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.permanentEnableRight)")
        assert armed is True and right_on is False, (armed, right_on)
        cdp.ev(SR + ".getElementById('permOnRight').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('permOnRight').classList.contains('on')"), 8, "perm right UI on (confirmed)")
        print("ok: permanent-enable confirm flow")

        # 8) language: zh-Hant + sync
        cdp.ev("document.getElementById('fht-qam-root').shadowRoot.getElementById('gearBtn').click()")
        cdp.ev("document.getElementById('fht-qam-root').shadowRoot.getElementById('updateChannelBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('updateChannelDD').classList.contains('open')"), 5, "channel options appear")
        assert cdp.ev(SR + ".getElementById('updateChannelList').querySelectorAll('.fht-dd-item').length") == 2, "channel options count"
        cdp.ev("document.getElementById('fht-qam-root').shadowRoot.getElementById('updateChannelList').querySelector('[data-channel=\"stable\"]').click()")
        cdp.ev("(function(){var s=" + SR + ";s.getElementById('languageBtn').click();})()")
        wait(lambda: cdp.ev(SR + ".getElementById('languageDD').classList.contains('open')"), 5, "language options appear")
        assert cdp.ev(SR + ".getElementById('languageList').querySelectorAll('.fht-dd-item').length") == 3, "language options count"
        cdp.ev("(function(){var s=" + SR + ";s.getElementById('languageList').querySelector('[data-lang=\"zh-Hant\"]').click();})()")
        wait(lambda: cdp.ev(SR + ".querySelector('.title').textContent") == "攝影機手部追蹤", 8, "zh-Hant title")
        print("ok: zh-Hant UI language")
        cdp.ev(SR + ".getElementById('languageSyncBtn').click()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.umeLang)") == "zh-Hant", 8, "lang sync")
        # zh-Hant assets missing in this dummy install -> sync must fail cleanly; accept either error or success
        print("note: umeLang after sync attempt:", cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.umeLang)"))

        # 9) restore: second-level confirmation, files restored byte-for-byte, marker cleared
        cdp.ev(SR + ".getElementById('restoreBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('restoreBackdrop').classList.contains('show')"), 5, "restore confirm modal")
        cdp.ev(SR + ".getElementById('restoreConfirm').click()")
        time.sleep(0.8)
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.modifiedApplied === false && j.state.markerPresent === false)"), 8, "restore done")
        assert conf_path.read_text(encoding="utf-8") == orig_conf, "conf not restored byte-for-byte"
        wait(lambda: cdp.ev(SR + ".getElementById('applyBtn').style.display") == "", 5, "apply button reappears")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is True, 5, "panel locked after restore")
        print("ok: restore restores files byte-for-byte and re-locks the panel")

        # 9b) UmeFrame not detected: red banner, controls locked, uninstall stays available
        share = home / ".local" / "share" / "frame-hand-tracking"
        stash = home / "ume-binaries-stash"
        stash.mkdir()
        shutil.move(str(share / "bin" / "fht-trackerd"), str(stash / "fht-trackerd"))
        shutil.move(str(share / "bin" / "fht_settings"), str(stash / "fht_settings"))
        shutil.move(str(fixture["driver_path"]), str(stash / "driver_fht.so"))
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.umeInstalled === false)"), 10, "umeInstalled false after binaries removed")
        wait(lambda: cdp.ev(SR + ".getElementById('noUmeWarning').style.display") != "none", 6, "red banner shown")
        assert cdp.ev(SR + ".querySelector('.title').textContent") == "攝影機手部追蹤", "still zh-Hant at this point"
        banner_text = cdp.ev(SR + ".getElementById('noUmeWarning').textContent")
        assert banner_text == "無法偵測到 UmeFrame，所有功能暫時無法使用。", banner_text
        assert cdp.ev(SR + ".getElementById('masterSwitch').disabled") is True, "controls locked without UmeFrame"
        assert cdp.ev(SR + ".getElementById('applyBtn').disabled") is True, "apply locked without UmeFrame"
        assert cdp.ev(SR + ".getElementById('backupMissingBackdrop').classList.contains('show')") is False, "no backup-missing dialog when UmeFrame is missing"
        assert cdp.ev(SR + ".getElementById('uninstallBtn').disabled") is False, "uninstall stays available without UmeFrame"
        assert cdp.ev(SR + ".getElementById('updateBtn').disabled") is True, "update locked without UmeFrame"
        assert cdp.ev(SR + ".getElementById('protectionSwitch').disabled") is True, "protection switch locked without UmeFrame"
        assert cdp.ev(SR + ".getElementById('restoreBtn').disabled") is True, "restore locked without UmeFrame"
        assert cdp.ev(SR + ".getElementById('patchArea').hidden") is True, "patch entry hidden without UmeFrame"
        print("ok: UmeFrame not detected -> red banner, controls locked, uninstall available")
        shutil.move(str(stash / "fht-trackerd"), str(share / "bin" / "fht-trackerd"))
        shutil.move(str(stash / "fht_settings"), str(share / "bin" / "fht_settings"))
        shutil.move(str(stash / "driver_fht.so"), str(fixture["driver_path"]))
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.umeInstalled === true)"), 10, "umeInstalled true again")
        wait(lambda: cdp.ev(SR + ".getElementById('noUmeWarning').style.display") == "none", 6, "red banner hidden after UmeFrame returns")
        print("ok: UmeFrame binaries restored -> red banner clears automatically")

        # 9c) 0.7 differential-patch Settings entry (hidden when handshake OK):
        #     offer -> download (stage only, install dir untouched) -> ready ->
        #     apply via the existing button (backup includes binaries) -> hidden ->
        #     restore reverts binaries -> stale binaries -> no-entry + recheck.
        tracker_path = fixture["tracker_path"]
        driver_path = fixture["driver_path"]
        stage_dir = install / "patch-stage"
        backup_dir = home / ".local" / "share" / "umeframe-quick-panel-backup"
        assert tracker_path.read_bytes() == fixture["old_tracker"]
        assert driver_path.read_bytes() == fixture["old_driver"]
        cdp.ev("fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'set_lang',lang:'zh-Hant'})}).then(r=>r.json())")
        if not cdp.ev(SR + ".getElementById('settingsBackdrop').classList.contains('show')"):
            cdp.ev(SR + ".getElementById('gearBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('settingsBackdrop').classList.contains('show')"), 5, "settings opened for patch entry")
        wait(lambda: cdp.ev(SR + ".getElementById('patchArea').hidden") is False, 8, "patch area visible when handshake mismatches")
        wait(lambda: cdp.ev(SR + ".getElementById('patchOffer').hidden") is False, 8, "patch offer shown")
        # First apply configs without the patch (typical existing user): offer stays, apply button hides.
        cdp.ev(SR + ".getElementById('applyBtn').click()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.modifiedApplied === true)"), 10, "text-only backup applied")
        wait(lambda: cdp.ev(SR + ".getElementById('applyBtn').style.display") == "none", 5, "apply button hidden once modified without staged patch")
        assert cdp.ev(SR + ".getElementById('patchOffer').hidden") is False, "patch offer stays visible after text-only apply"
        offer = json.loads(cdp.ev("""(function(){var s=""" + SR + """;return JSON.stringify({
          title:s.getElementById('patchOfferTitle').textContent, meta:s.getElementById('patchOfferMeta').textContent,
          btn:s.getElementById('patchDownloadBtn').textContent, btnDisabled:s.getElementById('patchDownloadBtn').disabled,
          errorHidden:s.getElementById('patchOfferError').hidden});})()"""))
        assert offer["title"] == tr("zh-Hant", "patchOfferTitle", v="1.2.0"), offer
        variant_suffix = " · " + tr("zh-Hant", "patchVariantZymooll")
        assert offer["meta"] == tr("zh-Hant", "patchOfferMeta", v="1.2.0", backend="NPU") + variant_suffix, offer
        assert offer["btn"].startswith("下載適配補丁（約 ") and offer["btn"].endswith(" KB）"), offer
        assert offer["btnDisabled"] is False and offer["errorHidden"] is True, offer
        print("ok: patch offer copy + apply hidden after text-only apply:", offer["btn"])
        # Download: progress panel -> ready; only the panel staging dir is written.
        cdp.ev(SR + ".getElementById('patchDownloadBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('patchReady').hidden") is False, 12, "patch ready after download")
        ready = json.loads(cdp.ev("""(function(){var s=""" + SR + """;return JSON.stringify({
          title:s.getElementById('patchReadyTitle').textContent, meta:s.getElementById('patchReadyMeta').textContent,
          applyDisplay:getComputedStyle(s.getElementById('applyBtn')).display, applyDisabled:s.getElementById('applyBtn').disabled,
          applyLabel:s.getElementById('applyBtn').textContent, progressHidden:s.getElementById('patchProgress').hidden});})()"""))
        assert ready["title"] == tr("zh-Hant", "patchReadyTitle"), ready
        assert ready["meta"] == tr("zh-Hant", "patchReadyMeta", v="1.2.0", backend="NPU") + variant_suffix, ready
        assert ready["applyDisplay"] != "none" and ready["applyDisabled"] is False, ready
        assert ready["applyLabel"] == tr("zh-Hant", "applyBackup"), ready
        assert ready["progressHidden"] is True, ready
        assert tracker_path.read_bytes() == fixture["old_tracker"], "download must not touch fht-trackerd"
        assert driver_path.read_bytes() == fixture["old_driver"], "download must not touch driver_fht.so"
        assert (stage_dir / "stage.json").is_file(), "staged patch lives in the panel install dir"
        print("ok: patch download staged under panel dir; install dir untouched; ready hint shown")
        # Apply through the existing button: backup -> replace -> handshake OK -> entry hidden.
        cdp.ev(SR + ".getElementById('applyBtn').click()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.patchStatus === 'ok' && j.state.patchFlow.visible === false)"), 12, "patch applied and handshake ok")
        assert tracker_path.read_bytes() == fixture["new_tracker"], "tracker replaced with staged bytes"
        assert driver_path.read_bytes() == fixture["new_driver"], "driver replaced with staged bytes"
        wait(lambda: cdp.ev("(function(){var s=" + SR + ";return s.getElementById('patchOffer').hidden && s.getElementById('patchReady').hidden && s.getElementById('patchProgress').hidden;})()"), 6, "offer/ready hidden once handshake ok")
        wait(lambda: cdp.ev(SR + ".getElementById('patchSuccess').hidden") is False, 6, "success card shown")
        success = json.loads(cdp.ev("""(function(){var s=""" + SR + """;return JSON.stringify({
          title:s.getElementById('patchSuccessTitle').textContent, meta:s.getElementById('patchSuccessMeta').textContent,
          restart:s.getElementById('patchSuccessRestart').textContent});})()"""))
        assert success["title"] == tr("zh-Hant", "patchSuccessTitle"), success
        assert success["meta"] == tr("zh-Hant", "patchSuccessMeta", v="1.2.0", backend="NPU") + variant_suffix, success
        assert success["restart"] == tr("zh-Hant", "patchSuccessRestart"), success
        # Closing/reopening Settings drops the transient success card; the entry stays hidden.
        cdp.ev(SR + ".getElementById('doneBtn').click()")
        cdp.ev(SR + ".getElementById('gearBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('patchArea').hidden") is True, 6, "patch entry stays hidden when handshake ok")
        assert not stage_dir.exists(), "staged patch consumed on apply"
        st_applied = json.loads(cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>JSON.stringify(j.state))"))
        assert st_applied["perHand"] is True, "per-hand back on after patch applied"
        man = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        rels = {e["rel"]: e for e in man["files"]}
        bt = rels[".local/share/frame-hand-tracking/bin/fht-trackerd"]
        bd = rels[".local/share/frame-hand-tracking/driver/fht/bin/linuxarm64/driver_fht.so"]
        assert bt["existed"] and bd["existed"], "backup tracks both binaries"
        assert bt["sha256"] == pfx.sha256(fixture["old_tracker"]), "backup holds pristine tracker"
        assert bd["sha256"] == pfx.sha256(fixture["old_driver"]), "backup holds pristine driver"
        print("ok: apply backs up pristine binaries, replaces both, verifies hashes, hides entry")
        # Restore: patched binaries revert byte-for-byte; offer reappears for a re-apply.
        cdp.ev(SR + ".getElementById('restoreBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('restoreBackdrop').classList.contains('show')"), 5, "restore confirm modal")
        cdp.ev(SR + ".getElementById('restoreConfirm').click()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.modifiedApplied === false)"), 10, "restore after patch done")
        assert tracker_path.read_bytes() == fixture["old_tracker"], "restore reverts fht-trackerd"
        assert driver_path.read_bytes() == fixture["old_driver"], "restore reverts driver_fht.so"
        wait(lambda: cdp.ev(SR + ".getElementById('patchArea').hidden") is False, 8, "patch area returns after restore")
        wait(lambda: cdp.ev(SR + ".getElementById('patchOffer').hidden") is False, 8, "patch offer returns after restore")
        print("ok: restore reverts both patched binaries byte-for-byte and re-offers patch")
        # No matching entry: notice + 检查更新; binaries are never touched.
        unmatched = b"UNMATCHED-BUILD-" + fixture["old_tracker"]
        write(tracker_path, unmatched, True)
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.patchFlow.phase === 'no_entry')"), 10, "no_entry degrade")
        wait(lambda: cdp.ev(SR + ".getElementById('patchNotice').hidden") is False, 8, "no-entry notice shown")
        notice = json.loads(cdp.ev("""(function(){var s=""" + SR + """;return JSON.stringify({
          text:s.getElementById('patchNoticeText').textContent, btn:s.getElementById('patchRecheckBtn').textContent,
          btnDisabled:s.getElementById('patchRecheckBtn').disabled, remoteHidden:s.getElementById('patchRemoteNote').hidden,
          offerHidden:s.getElementById('patchOffer').hidden});})()"""))
        assert notice["text"] == tr("zh-Hant", "patchNoticeText", v="1.2.0"), notice
        assert notice["btn"] == tr("zh-Hant", "patchRecheck") and notice["btnDisabled"] is False, notice
        assert notice["offerHidden"] is True, notice
        cdp.ev(SR + ".getElementById('patchRecheckBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('toast').textContent") == tr("zh-Hant", "patchRecheckStill", v="1.2.0"), 10, "recheck toast")
        wait(lambda: cdp.ev(SR + ".getElementById('patchNotice').hidden") is False, 6, "notice stays after recheck")
        assert tracker_path.read_bytes() == unmatched, "no-entry/recheck never touches binaries"
        assert driver_path.read_bytes() == fixture["old_driver"]
        # while rechecking the query spinner state is rendered
        assert notice["remoteHidden"] is True, "no offline hint when remote index is disabled"
        print("ok: no-entry degrade notice + 检查更新 recheck, binaries untouched")
        write(tracker_path, fixture["old_tracker"], True)
        wait(lambda: cdp.ev(SR + ".getElementById('patchOffer').hidden") is False, 8, "offer returns after unmatched binary restored")
        cdp.ev(SR + ".getElementById('doneBtn').click()")

        # 9d) MED-4: patch-mismatch safe mode recovers through a verified staged
        #     patch. Old 0.6.7-handshake binaries anchor a patch entry:
        #     defer -> safe mode -> download -> ready -> apply -> safe mode cleared.
        qp_old = b"0.6.7"
        old6_tracker = fixture["old_tracker"] + b" QP_PATCH_VERSION=" + qp_old + b" PATCHED-0.6.7-BROWSER-TRACKER"
        old6_driver = fixture["old_driver"] + b" QP_PATCH_VERSION=" + qp_old + b" PATCHED-0.6.7-BROWSER-DRIVER"
        entry2, diffs2 = pfx.make_entry(old6_tracker, fixture["new_tracker"], old6_driver, fixture["new_driver"],
                                        entry_id="browser-recovery-1.2.0-arm64", variant="zymooll",
                                        upstream="zymooll/UmeFrame", version="1.2.0", backend="npu",
                                        flavor="browser-test", builtin=True)
        pfx.write_prebuilt(fixture["fixture"], [entry2], diffs2, flavor="browser-test")
        write(tracker_path, old6_tracker, True)
        write(driver_path, old6_driver, True)
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.patchMismatch === true && j.state.patchStatus === 'mismatch' && j.state.patchFlow.phase === 'offer' && j.state.showPatchMismatchDialog === true)"), 10, "old-handshake binaries -> mismatch dialog + offer")
        wait(lambda: cdp.ev(SR + ".getElementById('mismatchBackdrop').classList.contains('show')"), 8, "patch mismatch dialog shown")
        cdp.ev(SR + ".getElementById('mismatchDeferBtn').click()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.safeMode === true && j.state.safeModeReason === 'patchMismatch' && j.state.patchSafeMode === true)"), 10, "defer enters patch-mismatch safe mode")
        wait(lambda: cdp.ev(SR + ".getElementById('safeBar').classList.contains('show')"), 6, "safe mode banner shown after defer")
        assert cdp.ev(SR + ".getElementById('applyBtn').disabled") is True, "apply disabled before a patch is ready in safe mode"
        if not cdp.ev(SR + ".getElementById('settingsBackdrop').classList.contains('show')"):
            cdp.ev(SR + ".getElementById('gearBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('patchOffer').hidden") is False, 8, "patch offer visible in safe mode")
        assert cdp.ev(SR + ".getElementById('applyBtn').disabled") is True, "apply still disabled without a staged patch"
        cdp.ev(SR + ".getElementById('patchDownloadBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('patchReady').hidden") is False, 12, "patch ready during safe mode")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.patchFlow.phase === 'ready' && j.state.safeModeReason === 'patchMismatch')"), 8, "state: staged ready + patchMismatch safe mode")
        wait(lambda: cdp.ev(SR + ".getElementById('applyBtn').disabled === false && getComputedStyle(" + SR + ".getElementById('applyBtn')).display !== 'none'"), 8, "apply enabled for staged patch recovery in safe mode")
        cdp.ev(SR + ".getElementById('applyBtn').click()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.safeMode === false && j.state.patchStatus === 'ok' && j.state.safeModeReason === null)"), 12, "apply clears safe mode")
        assert tracker_path.read_bytes() == fixture["new_tracker"], "recovery apply wrote tracker"
        assert driver_path.read_bytes() == fixture["new_driver"], "recovery apply wrote driver"
        wait(lambda: cdp.ev(SR + ".getElementById('safeBar').classList.contains('show') === false"), 6, "safe mode banner cleared")
        print("ok: patch-mismatch safe mode recovered through defer -> download -> ready -> apply")

        # 9e) LOW-2: binary-only restore warning is translated (not raw English) in zh-Hant UI.
        #     An externally replaced tracker is skipped; the driver is rolled back to the backup.
        write(tracker_path, b"EXTERNAL-UPDATED-TRACKER", True)
        cdp.ev(SR + ".getElementById('restoreBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('restoreBackdrop').classList.contains('show')"), 5, "restore confirm modal for binary warning")
        cdp.ev(SR + ".getElementById('restoreConfirm').click()")
        wait(lambda: cdp.ev("fetch('/api/state').then(r=>r.json()).then(j=>j.state.modifiedApplied === false)"), 10, "restore with skipped binary done")
        wait(lambda: cdp.ev(SR + ".getElementById('toast').textContent") == tr("zh-Hant", "mismatchRestoreBinaryWarning"), 6, "binary-only restore warning translated")
        assert tracker_path.read_bytes() == b"EXTERNAL-UPDATED-TRACKER", "externally changed tracker must be skipped, not clobbered"
        assert driver_path.read_bytes() == old6_driver, "driver rolled back to the backup (old-handshake) binary"
        print("ok: binary-only restore warning translated and external binary left alone")

        # 10) uninstall progress: staged bar/step polling, then completion toast
        wait(lambda: cdp.ev(SR + ".getElementById('uninstallBtn').disabled") is False, 5, "uninstall enabled")
        cdp.ev("window.__fhtNoReloadProbe = 'alive'")
        assert cdp.ev("!!(document.getElementById('fht-qam-tab') && document.getElementById('fht-qam-panel') && document.getElementById('fht-qam-root'))"), "uninstall test setup"
        cdp.ev(SR + ".getElementById('uninstallBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('uninstallBackdrop').classList.contains('show')"), 5, "uninstall modal")
        cdp.ev(SR + ".getElementById('uninstallConfirm').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('uninstallProgress').classList.contains('show')"), 5, "uninstall progress")
        notice_hidden = cdp.ev(SR + ".getElementById('uninstallNotice').hidden")
        notice_text = cdp.ev(SR + ".getElementById('uninstallNotice').textContent")
        assert notice_hidden is False and "面板將自動消失" in notice_text, (notice_hidden, notice_text)
        seen_pcts = []
        uninstall_final = None
        deadline = time.time() + 10
        while time.time() < deadline:
            snapshot = cdp.ev("(function(){var s=" + SR + ";return JSON.stringify({pct:Number(s.getElementById('uninstallBar').getAttribute('aria-valuenow')),step:s.getElementById('uninstallStep').textContent,done:!s.getElementById('uninstallProgressActions').hidden,error:!s.getElementById('uninstallError').hidden,toast:s.getElementById('toast').textContent});})()")
            snap = json.loads(snapshot)
            if not seen_pcts or seen_pcts[-1] != snap["pct"]:
                seen_pcts.append(snap["pct"])
            if snap["done"]:
                uninstall_final = snap
                break
            time.sleep(0.1)
        assert uninstall_final is not None, ("uninstall did not finish", seen_pcts)
        assert not uninstall_final["error"], uninstall_final
        assert uninstall_final["pct"] == 100, (seen_pcts, uninstall_final)
        assert len(seen_pcts) >= 3, seen_pcts
        assert "正在卸載" in cdp.ev(SR + ".getElementById('uninstallProgressTitle').textContent"), "localized progress title"
        assert "完成" in uninstall_final["step"], uninstall_final
        assert "已解除安裝" in uninstall_final["toast"], uninstall_final
        cdp.ev(SR + ".getElementById('uninstallDismiss').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('uninstallBackdrop').classList.contains('show')") is False, 5, "uninstall modal closed")
        assert cdp.ev(SR + ".getElementById('gearBtn').disabled") is False, "panel still usable"
        print("ok: uninstall progress stages, completion toast, and dismiss flow", seen_pcts)

        # 11) injector teardown removes the tab, panel and root without a page reload
        wait(lambda: cdp.ev("['fht-qam-tab','fht-qam-panel','fht-qam-root'].every(function(id){return !document.getElementById(id);})"), 6, "CDP teardown removes injected UI")
        assert cdp.ev("window.__fhtNoReloadProbe") == "alive", "page reloaded during uninstall"
        assert cdp.ev("!window.__fhtQam"), "adapter handle remained after teardown"
        assert cdp.ev("!document.getElementById('fht-qam-light-style') && !document.querySelector('#qam-tablist .fht-qam-owning')"), "light-DOM tab overrides not cleaned up"
        print("ok: uninstall teardown removes tab/panel/root without reload")

        # 12) offline self-removal: re-inject, kill the daemon, heartbeat must tear down
        cdp.ev((ROOT / "device" / "fht_qam.js").read_text(encoding="utf-8"))
        wait(lambda: cdp.ev("!!(window.__fhtQam && document.getElementById('fht-qam-tab') && document.getElementById('fht-qam-panel') && document.getElementById('fht-qam-root'))"), 8, "re-injected adapter")
        daemon.terminate()
        try:
            daemon.wait(timeout=5)
        except subprocess.TimeoutExpired:
            daemon.kill()
            daemon.wait(timeout=3)
        wait(lambda: cdp.ev("['fht-qam-tab','fht-qam-panel','fht-qam-root'].every(function(id){return !document.getElementById(id);}) && !window.__fhtQam"), 12, "offline heartbeat teardown")
        assert cdp.ev("window.__fhtNoReloadProbe") == "alive", "page reloaded during offline teardown"
        print("ok: offline daemon failure triggers adapter heartbeat self-removal")

        print("ALL BROWSER CHECKS PASSED")
        return 0
    finally:
        try:
            chrome.terminate()
        except Exception:
            pass
        daemon.terminate()
        site.shutdown()
        time.sleep(0.5)
        if os.environ.get("KEEP_TMP") != "1":
            shutil.rmtree(home, ignore_errors=True)
            shutil.rmtree(profile, ignore_errors=True)
            try:
                (ROOT / "device" / "harness.html").unlink()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
