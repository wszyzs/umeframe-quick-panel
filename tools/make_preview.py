#!/usr/bin/env python3
"""Build a single-file browser preview (preview.html) of the real injected panel.

It embeds device/fht_qam.js unchanged and replaces window.fetch with an in-page
mock of the daemon API. The page mimics the real QAM DOM (verified on the
Frame): #QuickAccess-Menu / [role=tablist] / quickaccess_content_* wrappers,
so the exact same injection path is exercised (tab cloned after the "?" tab,
own content wrapper, Shadow DOM panel).
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "preview.html"

TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>UmeFrame Quick Panel · local preview (mock daemon)</title>
<style>
  html,body{height:100%;margin:0;background:radial-gradient(1200px 700px at 40% 0%,#0d131c 0%,#06080c 70%);color:#93a0b4;
    font-family:"Segoe UI","Noto Sans SC","Microsoft YaHei",system-ui,sans-serif;overflow:hidden}
  .fakeui{position:fixed;left:0;top:0;bottom:0;right:580px;display:flex;align-items:center;justify-content:center}
  .fakeui .card{width:520px;max-width:86%;background:#0f141c;border:1px solid #1f2836;border-radius:24px;padding:26px 28px}
  .fakeui h1{margin:0 0 8px;color:#e8f0fb;font-size:24px}
  .fakeui p{margin:6px 0;font-size:15px;line-height:1.6}
  .fakeui code{color:#9fd2ff}
  .hint{position:fixed;left:34px;top:24px;font-size:13px;color:#6d7a8d}
  #QuickAccess-Menu{position:fixed;right:24px;top:20px;bottom:20px;width:540px;display:flex;flex-direction:column;
    background:#0a0d12;border:1px solid #1f2836;border-radius:20px;overflow:hidden;box-shadow:0 30px 80px rgba(0,0,0,.5)}
  #qam-scroll{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column}
  .qam-wrapper{flex:1;min-height:0;display:none;flex-direction:column}
  .qam-wrapper.qam-active{display:flex}
  .qam-body{padding:30px;font-size:18px}
  #qam-tablist{display:flex;gap:8px;align-items:center;padding:10px 16px;border-top:1px solid #1c2532;background:#0b0f15;flex:0 0 auto}
  .qam-tab{width:54px;height:46px;border-radius:12px;display:flex;align-items:center;justify-content:center;background:#1a222e;
    color:#c9d4e4;font-size:14px;cursor:pointer;border:1px solid #2a3648;position:relative}
  .qam-tab.qam-tab-active{background:#223b58;color:#8ccaff;border-color:#3d6c9c}
  .qam-tab svg{width:22px;height:22px}
  .qam-note{padding:14px 20px 0;color:#6d7a8d;font-size:13px;line-height:1.6}
</style>
</head>
<body>
<div class="hint">Local preview · real injected frontend · mock daemon API · not the Frame itself</div>
<div class="fakeui">
  <div class="card">
    <h1>Fake QAM (GamepadUI) page</h1>
    <p>Right side is a stand-in for <code>#QuickAccess-Menu</code> with a native-looking tab bar.</p>
    <p>Click the <b>hand tab right of “?”</b> in the bottom-right tab bar to open <b>UmeFrame Quick Panel</b>.</p>
    <p>All actions (Modify and Back Up, master, Force Both 0/3→3/3, permanent switches, language sync,
       Restore…) talk to an in-page mock of <code>fht_qamd.py</code>. Refresh to reset.</p>
    <p>On the device the same script is injected over the CEF/CDP port (≈8081) into
       <code>valve.steam.gamepadui.barpopup</code>.</p>
  </div>
</div>
<div id="QuickAccess-Menu">
  <div id="qam-scroll">
    <div class="qam-wrapper qam-active"><div id="quickaccess_content_1" class="qam-body">Battery (native tab stub)</div></div>
    <div class="qam-wrapper"><div id="quickaccess_content_2" class="qam-body">Settings (native tab stub)</div></div>
  </div>
  <div id="qam-tablist" role="tablist">
    <div role="tab" class="qam-tab qam-tab-active" aria-label="Battery" aria-selected="true" aria-controls="quickaccess_content_1" tabindex="0">B</div>
    <div role="tab" class="qam-tab" aria-label="Settings" aria-selected="false" aria-controls="quickaccess_content_2" tabindex="0">S</div>
    <div role="tab" class="qam-tab" aria-label="?" aria-selected="false" aria-controls="quickaccess_content_3" tabindex="0"><svg viewBox="0 0 36 36" fill="none"><circle cx="18" cy="18" r="13" stroke="currentColor" stroke-width="2.4"/><path d="M14 14a4 4 0 1 1 6 3.5c-1 .8-2 1.5-2 3" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/><circle cx="18" cy="25" r="1.4" fill="currentColor"/></svg></div>
  </div>
</div>
<script>
/* ---------------- mock daemon (same JSON shape as fht_qamd.py) ---------------- */
(function () {
  var S = {
    lang: 'en', umeLang: 'en', modifiedApplied: false, backupExists: false, hasOpened: false,
    compatible: true, ignoreVersionWarning: false, cooldownMs: 5000,
    permanentOffLeft: false, permanentOffRight: false,
    permanentEnableLeft: false, permanentEnableRight: false,
    protectionDisabled: false, force: null, perHand: true,
    master: true, service: 'running', backend: 'CDSP HMX', model: 'Meta Quest 3',
    backupSnapshot: null, residual: false, damaged: false, restartNotice: false, popupBothOff: false,
    umeFrameVersion: '1.2.0', umeInstalled: true, version: '0.7.0-beta.1', updateChannel: 'stable', updateInfo: null,
    patchMismatch: false, patchExpected: '0.7.0', patchActual: '0.7.0', patchStatus: 'ok',
    patchSafeMode: false, patchMismatchHandled: false, safeMode: false, showPatchMismatchDialog: false,
    patchFlow: { visible: false, phase: 'hidden', umeVersion: '1.2.0', backend: 'NPU', variant: 'zymooll',
      entryId: null, entryVersion: null, entryFlavor: null, source: null, diffBytes: null,
      staged: false, downloading: false, progress: null, error: null, remoteCheckedAt: null,
      remoteOk: null, remoteError: null, stage: null, canDownload: false, appliedEntry: null },
    updateLocked: false, updateReplayPending: false, updatePhase: 'idle',
    backupMissing: false, backupMissingChoice: null, safeModeReason: null, showBackupMissingDialog: false,
    umePath: '/home/steamos/.local/share/frame-hand-tracking'
  };
  function snapshot() {
    S.backupSnapshot = { umeLang: S.umeLang, permanentOffLeft: S.permanentOffLeft, permanentOffRight: S.permanentOffRight,
      permanentEnableLeft: S.permanentEnableLeft, permanentEnableRight: S.permanentEnableRight, umeframeHz: 60 };
  }
  var q0 = location.search;
  if (q0.indexOf('mismatch') !== -1 || q0.indexOf('safe') !== -1) {
    S.modifiedApplied = true; S.backupExists = true; S.hasOpened = true; snapshot();
    S.patchMismatch = true; S.patchActual = '0.6.0'; S.patchStatus = 'mismatch';
    if (q0.indexOf('safe') !== -1) { S.patchSafeMode = true; S.patchMismatchHandled = true; }
  }
  if (q0.indexOf('updateLock') !== -1) { S.updateLocked = true; S.updateReplayPending = true; S.updatePhase = 'replaying'; }
  if (q0.indexOf('backupMissing') !== -1) {
    S.modifiedApplied = true; S.backupExists = false; S.hasOpened = true; snapshot();
    if (q0.indexOf('bmNo') !== -1) S.backupMissingChoice = 'safe';
    else if (q0.indexOf('bmYes') !== -1) S.backupMissingChoice = 'continue';
  }
  if (q0.indexOf('patch') !== -1) {
    S.hasOpened = true;
    S.patchStatus = 'unpatched'; S.patchActual = null; S.perHand = false; S.patchMismatch = false;
    S.patchFlow.visible = true;
    var recovery = q0.indexOf('recovery') !== -1;
    if (recovery) {
      S.patchStatus = 'mismatch'; S.patchActual = '0.6.7'; S.patchMismatch = true;
      S.patchSafeMode = true; S.patchMismatchHandled = true;
      S.patchFlow.umeVersion = '1.2.0+cdsp_hmx.182f3b4';
    }
    if (q0.indexOf('legacy') !== -1) {
      S.patchStatus = 'legacy'; S.patchActual = '0.6.7'; S.patchMismatch = true;
      S.patchSafeMode = true; S.patchMismatchHandled = true;
    }
    S.patchFlow.phase = q0.indexOf('legacy') !== -1 ? 'legacy'
      : ((q0.indexOf('patchReady') !== -1 || recovery) ? 'ready'
      : (q0.indexOf('patchNoEntry') !== -1 ? 'no_entry' : 'offer'));
    S.patchFlow.entryId = 'preview-1.2.0-arm64'; S.patchFlow.entryVersion = '1.2.0';
    S.patchFlow.entryFlavor = 'preview'; S.patchFlow.source = 'builtin'; S.patchFlow.diffBytes = 46080;
    S.patchFlow.staged = S.patchFlow.phase === 'ready';
    S.patchFlow.canDownload = S.patchFlow.phase === 'offer';
    S.patchFlow.variant = 'zymooll';
    if (q0.indexOf('patchNoEntry') !== -1) { S.patchFlow.remoteCheckedAt = Date.now(); S.patchFlow.remoteOk = false; S.patchFlow.remoteError = 'offline (preview)'; }
  }
  function state() {
    var now = Date.now();
    if (S.force && S.force.endsAt <= now) S.force = null;
    S.showPatchMismatchDialog = !!(S.patchMismatch && !S.patchMismatchHandled && !S.patchSafeMode);
    S.backupMissing = !!((S.modifiedApplied) && !S.backupExists);
    var bmc = (S.backupMissingChoice === 'safe' || S.backupMissingChoice === 'continue') ? S.backupMissingChoice : null;
    S.safeModeReason = (S.patchMismatch && S.patchSafeMode) ? 'patchMismatch' : ((S.backupMissing && bmc !== 'continue') ? 'backupMissing' : null);
    S.safeMode = S.safeModeReason !== null;
    S.showBackupMissingDialog = !!(S.backupMissing && bmc === null && S.safeModeReason === 'backupMissing' && !S.showPatchMismatchDialog);
    var o = JSON.parse(JSON.stringify(S));
    o.now = now;
    o.markerPresent = S.modifiedApplied;
    if (location.search.indexOf('noume') !== -1) { o.umeInstalled = false; o.master = false; o.showBackupMissingDialog = false; }
    return o;
  }
  function can() { return S.modifiedApplied && (S.backupExists || S.backupMissingChoice === 'continue'); }
  function apply(p) {
    switch (p.action) {
      case 'backup_apply': {
        var had = S.backupExists; snapshot(); S.backupExists = true; S.modifiedApplied = true;
        if (S.patchFlow && S.patchFlow.phase === 'ready') {
          S.patchFlow.visible = false; S.patchFlow.phase = 'hidden'; S.patchFlow.staged = false; S.patchFlow.appliedEntry = S.patchFlow.entryId;
          S.patchStatus = 'ok'; S.patchActual = S.patchExpected; S.perHand = true;
          S.patchMismatch = false; S.patchSafeMode = false;
        }
        return { hadBackup: had };
      }
      case 'set_master': {
        if (!can()) return { ok: false, error: 'Complete Modify and Back Up Original Config in Settings first' };
        S.master = !!p.on;
        if (!S.master) { S.permanentEnableLeft = false; S.permanentEnableRight = false; S.force = null; }
        return {};
      }
      case 'force': {
        if (!can()) return { ok: false, error: 'Complete Modify and Back Up Original Config in Settings first' };
        if (!S.master) return { ok: false, error: 'Camera hand tracking is off' };
        if (p.side === 'left' && S.permanentOffLeft) return { ok: false, error: 'This hand is permanently disabled' };
        if (p.side === 'right' && S.permanentOffRight) return { ok: false, error: 'This hand is permanently disabled' };
        if (p.side === 'both' && (S.permanentOffLeft || S.permanentOffRight)) return { ok: false, error: 'This hand is permanently disabled' };
        if (S.force) return {};
        if (S.cooldownMs <= 0) return {};
        S.force = { mode: p.side, endsAt: Date.now() + S.cooldownMs, totalMs: S.cooldownMs };
        return {};
      }
      case 'set_perm_off': {
        if (!can()) return { ok: false, error: 'Complete Modify and Back Up Original Config in Settings first' };
        var c = p.side === 'left' ? 'Left' : 'Right';
        S['permanentOff' + c] = !!p.on;
        if (p.on) S['permanentEnable' + c] = false;
        if (S.permanentOffLeft && S.permanentOffRight) {
          S.master = false; S.permanentOffLeft = false; S.permanentOffRight = false;
          S.permanentEnableLeft = false; S.permanentEnableRight = false; S.force = null; S.popupBothOff = true;
        }
        return {};
      }
      case 'set_perm_on': {
        if (!can()) return { ok: false, error: 'Complete Modify and Back Up Original Config in Settings first' };
        var c2 = p.side === 'left' ? 'Left' : 'Right';
        if (p.on && !S.master) return { ok: false, error: 'Camera hand tracking is off' };
        S['permanentEnable' + c2] = !!p.on;
        if (p.on) S['permanentOff' + c2] = false;
        return {};
      }
      case 'set_cooldown': { S.cooldownMs = Math.max(0, Math.min(60, Number(p.sec) || 0)) * 1000; return {}; }
      case 'set_protection': { S.protectionDisabled = !!p.disabled; return {}; }
      case 'set_lang': { S.lang = p.lang; return {}; }
      case 'lang_sync': { if (!can()) return { ok: false, error: 'Complete Modify and Back Up Original Config in Settings first' }; S.umeLang = S.lang; return {}; }
      case 'restore': {
        if (!S.backupSnapshot) return { ok: false, error: 'backup snapshot is invalid' };
        var sn = S.backupSnapshot;
        S.umeLang = sn.umeLang; S.permanentOffLeft = sn.permanentOffLeft; S.permanentOffRight = sn.permanentOffRight;
        S.permanentEnableLeft = sn.permanentEnableLeft; S.permanentEnableRight = sn.permanentEnableRight;
        S.modifiedApplied = false; S.force = null; S.popupBothOff = false; S.restartNotice = false;
        S.patchSafeMode = false;
        if (S.patchMismatch) S.patchMismatchHandled = true;
        return {};
      }
      case 'patch_mismatch_defer': {
        if (!S.patchMismatch) return { ok: false, error: 'no patch version mismatch' };
        S.patchSafeMode = true; S.patchMismatchHandled = true;
        return { safeMode: true, patchSafeMode: true, patchMismatchHandled: true };
      }
      case 'backup_missing_choice': {
        if (p.choice !== 'safe' && p.choice !== 'continue') return { ok: false, error: 'invalid backup missing choice' };
        if (!(S.modifiedApplied && !S.backupExists)) return { ok: false, error: 'no missing backup to decide' };
        S.backupMissingChoice = p.choice;
        return { backupMissingChoice: p.choice };
      }
      case 'restore_residual': { if (!S.backupExists) return { ok: false }; S.modifiedApplied = false; return {}; }
      case 'export_diagnostics': {
        return { path: '/home/steamos/Downloads/fht-qam-diagnostics-2026-12-24-133000.tar.gz', bytes: 184320, warning: '' };
      }
      case 'uninstall': { S.modifiedApplied = false; S.backupExists = false; return {}; }
      case 'ack_popups': { S.restartNotice = false; S.popupBothOff = false; return {}; }
      case 'opened': { S.hasOpened = true; return {}; }
      case 'set_ignore_version_warning': { S.ignoreVersionWarning = !!p.value; return {}; }
      case 'open_umeframe': { return {}; }
      case 'set_update_channel': { S.updateChannel = p.channel === 'beta' ? 'beta' : 'stable'; S.updateInfo = null; return {}; }
      case 'check_update': { S.updateInfo = { checkedAt: Date.now(), channel: S.updateChannel, latestVersion: '0.7.0-beta.1', available: false }; return { updateInfo: S.updateInfo }; }
      case 'patch_download': {
        if (!S.patchFlow || S.patchFlow.phase !== 'offer') return { ok: false, error: 'no matching patch entry' };
        S.patchFlow.phase = 'ready'; S.patchFlow.staged = true; S.patchFlow.canDownload = false;
        return { started: true };
      }
      case 'patch_check': {
        S.patchFlow.remoteCheckedAt = Date.now(); S.patchFlow.remoteOk = false; S.patchFlow.remoteError = 'offline (preview)';
        return { patchCheck: { ok: false } };
      }
      case 'update_install': { return { ok: false, error: 'preview only' }; }
      case 'ack_version_boot': { return {}; }
      default: return { ok: false, error: 'unknown action' };
    }
  }
  function respond(obj) { return Promise.resolve({ ok: true, json: function () { return Promise.resolve(obj); } }); }
  var origFetch = window.fetch ? window.fetch.bind(window) : null;
  window.fetch = function (url, opts) {
    url = String(url);
    if (url.indexOf('/health') !== -1) {
      return respond({ ok: true, version: '0.7.0-beta.1' });
    }
    if (url.indexOf('/api/state') !== -1 && (!opts || opts.method !== 'POST')) {
      var st = state(); return respond({ ok: true, state: st, now: st.now });
    }
    if (url.indexOf('/api/action') !== -1) {
      var payload = JSON.parse((opts && opts.body) || '{}');
      var res = { ok: true };
      try { var r = apply(payload) || {}; if (r.ok === false) res = r; else { for (var k in r) res[k] = r[k]; } }
      catch (e) { res = { ok: false, error: String(e) }; }
      var s2 = state(); res.state = s2; res.now = s2.now;
      return respond(res);
    }
    return origFetch ? origFetch.apply(null, arguments) : Promise.reject(new Error('no fetch'));
  };
  window.__FHT_QAM_API__ = 'http://127.0.0.1:17872';
})();
</script>
<script>
__BUNDLE__
</script>
</body>
</html>
"""


def main():
    bundle = (ROOT / "device" / "fht_qam.js").read_text(encoding="utf-8")
    bundle = bundle.replace("</script", "<\\/script")
    OUT.write_text(TEMPLATE.replace("__BUNDLE__", bundle), encoding="utf-8", newline="\n")
    print("built", OUT, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
