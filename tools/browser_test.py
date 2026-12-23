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
import urllib.request
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "device"))
import fht_qamd  # noqa: E402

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
    write(install / "lang" / "zh" / "fht_settings", "ZH", True)
    write(install / "lang" / "zh" / "settings.rml", "ZH-RML")
    write(install / "lang" / "zh-Hant" / "fht_settings", "HANTSETTINGS", True)
    write(install / "lang" / "zh-Hant" / "settings.rml", "HANT-RML")
    write(install / "lang" / "zh-Hant" / "simhei.ttf", "HANT-FONT", True)
    write(install / "driver_dummy.so", "hand_off_left controllers_with_hands_left", True)
    cfg = home / ".config" / "frame-hand-tracking"
    write(cfg / "handtracking.conf", "enabled = 1\nbackend = meta\numetrack_backbone = cdsp_hmx\n")
    write(cfg / "driver.txt", "controllers_with_hands = true\n")
    write(cfg / "fast_hands", "60")
    share = home / ".local" / "share" / "frame-hand-tracking"
    write(share / "bin" / "fht_settings", "EN", True)
    write(share / "bin" / "fht-trackerd", "hand_off_left hand_force_left", True)
    write(share / "share" / "fht_settings" / "settings.rml", "EN-RML")
    write(share / "VERSION", "UmeFrame 1.2.0\n")
    return home, install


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
  window.__FHT_QAM_API__ = "http://127.0.0.1:%d";
</script>
<script src="/fht_qam.js"></script>
</body></html>""" % DAEMON_PORT


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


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
    home, install = make_home()
    env = dict(os.environ)
    env.update({
        "FHT_QAM_HOME": str(home), "FHT_QAM_NO_SYSTEMCTL": "1", "FHT_QAM_NO_INJECTOR": "1",
        "FHT_QAM_TEST_NO_UNINSTALL": "1", "FHT_QAM_UME_VERSION": "1.2.0",
        "FHT_QAM_DRIVER_PATH": str(install / "driver_dummy.so"), "FHT_QAM_PORT": str(DAEMON_PORT),
        "FHT_QAM_UNINSTALL_STAGE_DELAY": "0.35",
    })
    daemon = subprocess.Popen([sys.executable, str(ROOT / "device" / "fht_qamd.py"), "--home", str(home),
                               "--port", str(DAEMON_PORT), "--no-injector"],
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

        # 3) apply backup through a real button click
        conf_path = home / ".config" / "frame-hand-tracking" / "handtracking.conf"
        orig_conf = conf_path.read_text(encoding="utf-8")
        cdp.ev(SR + ".getElementById('applyBtn').click()")
        wait(lambda: cdp.ev("fetch('http://127.0.0.1:%d/api/state').then(r=>r.json()).then(j=>j.state.backupExists)" % DAEMON_PORT), 8, "backup applied")
        print("ok: Modify and Back Up works")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is False, 8, "unlocked after backup")
        assert cdp.ev(SR + ".getElementById('forceBothBtn').disabled") is False
        assert cdp.ev(SR + ".getElementById('protectionSwitch').disabled") is False
        print("ok: controls unlock after backup")

        # 4) close settings, toggle master off
        cdp.ev(SR + ".getElementById('doneBtn').click()")
        # open Settings via the gear, switch to a native tab and back: the Settings dialog must not stay/reopen
        cdp.ev(SR + ".getElementById('gearBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('settingsBackdrop').classList.contains('show')"), 5, "settings opened by gear")
        cdp.ev("document.querySelector('#qam-tablist [aria-label=\"Settings\"]').click()")
        wait(lambda: cdp.ev("document.getElementById('fht-qam-panel').style.display") == "none", 5, "native tab hides panel")
        cdp.ev("document.getElementById('fht-qam-tab').click()")
        wait(lambda: cdp.ev("document.getElementById('fht-qam-panel').style.display") == "flex", 5, "panel reopened")
        assert cdp.ev(SR + ".getElementById('settingsBackdrop').classList.contains('show')") is False, "settings dialog reopened unexpectedly"
        print("ok: reopening panel does not reopen Settings")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is False, 5, "master enabled")
        cdp.ev(SR + ".getElementById('masterSwitch').click()")
        time.sleep(1.0)
        m_off = cdp.ev("fetch('http://127.0.0.1:%d/api/state').then(r=>r.json()).then(j=>j.state.master)" % DAEMON_PORT)
        if m_off is not False:
            print("DEBUG master click did not apply; toast=", cdp.ev(SR + ".getElementById('toast').textContent"),
                  "disabled=", cdp.ev(SR + ".getElementById('masterSwitch').disabled"),
                  "toastShown=", cdp.ev(SR + ".getElementById('toast').className"))
        assert m_off is False, "master off"
        print("ok: master switch writes UmeFrame config")

        # 5) force both: three presses
        cdp.ev("(function(){" + SR + ".getElementById('masterSwitch').click()})()")
        wait(lambda: cdp.ev("fetch('http://127.0.0.1:%d/api/state').then(r=>r.json()).then(j=>j.state.master)" % DAEMON_PORT) is True, 8, "master on")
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
        wait(lambda: cdp.ev("fetch('http://127.0.0.1:%d/api/state').then(r=>r.json()).then(j=>j.state.force && j.state.force.mode)" % DAEMON_PORT) == "both", 8, "force active")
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
        right_on = cdp.ev("fetch('http://127.0.0.1:%d/api/state').then(r=>r.json()).then(j=>j.state.permanentEnableRight)" % DAEMON_PORT)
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
        wait(lambda: cdp.ev("fetch('http://127.0.0.1:%d/api/state').then(r=>r.json()).then(j=>j.state.umeLang)" % DAEMON_PORT) == "zh-Hant", 8, "lang sync")
        # zh-Hant assets missing in this dummy install -> sync must fail cleanly; accept either error or success
        print("note: umeLang after sync attempt:", cdp.ev("fetch('http://127.0.0.1:%d/api/state').then(r=>r.json()).then(j=>j.state.umeLang)" % DAEMON_PORT))

        # 9) restore: second-level confirmation, files restored byte-for-byte, marker cleared
        cdp.ev(SR + ".getElementById('restoreBtn').click()")
        wait(lambda: cdp.ev(SR + ".getElementById('restoreBackdrop').classList.contains('show')"), 5, "restore confirm modal")
        cdp.ev(SR + ".getElementById('restoreConfirm').click()")
        time.sleep(0.8)
        wait(lambda: cdp.ev("fetch('http://127.0.0.1:%d/api/state').then(r=>r.json()).then(j=>j.state.modifiedApplied === false && j.state.markerPresent === false)" % DAEMON_PORT), 8, "restore done")
        assert conf_path.read_text(encoding="utf-8") == orig_conf, "conf not restored byte-for-byte"
        wait(lambda: cdp.ev(SR + ".getElementById('applyBtn').style.display") == "", 5, "apply button reappears")
        wait(lambda: cdp.ev(SR + ".getElementById('masterSwitch').disabled") is True, 5, "panel locked after restore")
        print("ok: restore restores files byte-for-byte and re-locks the panel")

        # 10) uninstall progress: staged bar/step polling, then completion toast
        wait(lambda: cdp.ev(SR + ".getElementById('uninstallBtn').disabled") is False, 5, "uninstall enabled")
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

        cdp.ev("window.__fhtQam.close()")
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
