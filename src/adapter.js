/* UmeFrame Quick Panel — QAM injected frontend (adapter).
 * Built into device/fht_qam.js by tools/build.py (PANEL_CSS / PANEL_HTML prepended).
 *
 * Real QAM DOM (verified on the Frame, SteamVR GamepadUI overlay
 * valve.steam.gamepadui.barpopup):
 *   #QuickAccess-Menu
 *     [role="tablist"] > [role="tab"] ... last tab is the "?" help tab
 *     scroll container > wrapper(s) > [id^="quickaccess_content_"] ...
 * We clone the "?" tab, insert ours right after it (like steam-frame-fan-panel),
 * and add our own content wrapper with the same wrapper classes as the stock
 * ones. Our UI lives in a Shadow DOM host inside that wrapper, so its CSS and
 * ids cannot collide with native QAM nodes or other QAM plugins.
 *
 * All persistent state lives in fht_qamd.py; this file renders it and posts
 * actions to http://127.0.0.1:17872.
 */
(function () {
  'use strict';

  var QP_VERSION = '0.6.0';
  var API = window.__FHT_QAM_API__ || 'http://127.0.0.1:17872';
  var POLL_OPEN_MS = 1200;
  var TAB_ID = 'fht-qam-tab';
  var PANEL_ID = 'fht-qam-panel';
  var HOST_ID = 'fht-qam-root';

  if (window.__fhtQam && window.__fhtQam.v === 1) {
    if (window.__fhtQam.version === QP_VERSION) { window.__fhtQam.ensure(); return; }
    /* a newer bundle replaced an older injected build: tear the old one down cleanly */
    try { if (typeof window.__fhtQam.teardown === 'function') window.__fhtQam.teardown(); } catch (e) {}
  }

  var i18n = BUILT_I18N;

  /* ------------------------------------------------------------------ state */
  var srv = null;
  var skew = 0;
  var disposed = false;
  var ui = {
    armedEnableSide: null, bothPresses: 0,
    riskClicks: 0, riskRemaining: 3, riskTimer: null,
    tickTimer: null, pollTimer: null,
    firstRunPending: false, bootStarted: false, bootTimer: null,
    uninstallRunning: false, uninstallProgress: null,
    uninstallPollTimer: null, uninstallPollInFlight: false
  };

  /* ------------------------------------------------------------------ DOM refs (filled by initPanelDom) */
  var shadow = null, host = null, el = null, forceBtns = [];
  var wrapperEl = null, tabEl = null, tpl = null, active = false;

  function $(id) { return shadow ? shadow.getElementById(id) : null; }
  function qsa(sel) { return shadow ? Array.prototype.slice.call(shadow.querySelectorAll(sel)) : []; }

  /* ------------------------------------------------------------------ helpers */
  function viewLang() { var l = srv ? srv.lang : 'en'; return i18n[l] ? l : 'en'; }
  function t(key) { return (i18n[viewLang()] && i18n[viewLang()][key]) || (i18n.en[key] || key); }
  function now() { return Date.now() + skew; }
  function toast(msg) {
    if (!el) return;
    el.toast.textContent = msg;
    el.toast.classList.add('show');
    clearTimeout(el.toast._tid);
    el.toast._tid = setTimeout(function () { el.toast.classList.remove('show'); }, 2200);
  }
  function jelly(node) {
    node.classList.remove('jelly');
    void node.offsetWidth;
    node.classList.add('jelly');
  }
  function remaining() {
    if (!srv || !srv.force || !srv.master) return 0;
    return Math.max(0, srv.force.endsAt - now());
  }
  function canModify() { return !!(srv && srv.modifiedApplied && srv.backupExists); }
  function rendered(node) {
    if (!node) return false;
    var r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }
  function classList(node) {
    return String((node && node.className) || '').split(/\s+/).filter(Boolean);
  }

  /* ------------------------------------------------------------------ API */
  var reqSeq = 0, appliedSeq = 0, pollInFlight = false;
  function request(method, path, body, cb) {
    var my = ++reqSeq;
    var opts = { method: method, headers: { 'Content-Type': 'application/json' }, cache: 'no-store' };
    if (body) opts.body = JSON.stringify(body);
    var ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    var timer = null;
    if (ctrl) {
      opts.signal = ctrl.signal;
      timer = setTimeout(function () { try { ctrl.abort(); } catch (e) {} }, 8000);
    }
    fetch(API + path, opts).then(function (r) { return r.json(); }).then(function (data) {
      if (timer) clearTimeout(timer);
      if (disposed) return;
      if (data && typeof data.now === 'number') skew = data.now - Date.now();
      if (data && data.state && my >= appliedSeq) { srv = data.state; appliedSeq = my; }
      if (cb) cb(null, data);
      render();
    }).catch(function (err) {
      if (timer) clearTimeout(timer);
      if (disposed) return;
      if (cb) cb(err);
    });
  }
  function refresh(cb) {
    // Under lag, never pile up polls: one state request at a time.
    if (pollInFlight) { if (cb) cb(new Error('busy')); return; }
    pollInFlight = true;
    request('GET', '/api/state', null, function (err, data) {
      pollInFlight = false;
      if (cb) cb(err, data);
    });
  }
  function act(action, payload, cb) {
    var body = { action: action };
    if (payload) for (var k in payload) if (Object.prototype.hasOwnProperty.call(payload, k)) body[k] = payload[k];
    request('POST', '/api/action', body, function (err, data) {
      if (err || (data && data.ok === false)) {
        if (data && data.error) toast(String(data.error));
        else if (err && el) toast(t('netError'));
      }
      if (cb) cb(err, data);
    });
  }

  /* ------------------------------------------------------------------ uninstall progress */
  var UNINSTALL_PHASE_KEYS = {
    stopping_injector: 'uninstallPhaseStopping',
    restoring_files: 'uninstallPhaseRestoring',
    cleaning_config: 'uninstallPhaseCleaning',
    removing_service: 'uninstallPhaseRemoving',
    done: 'uninstallPhaseDone',
    error: 'uninstallError'
  };

  function uninstallPhaseText(progress) {
    if (!progress) return '';
    var key = UNINSTALL_PHASE_KEYS[progress.phase];
    return key ? t(key) : (progress.detail || progress.phase || '');
  }

  function stopUninstallPoll() {
    if (ui.uninstallPollTimer) {
      clearInterval(ui.uninstallPollTimer);
      ui.uninstallPollTimer = null;
    }
  }

  function setUninstallProgressView(progress) {
    if (!el || !el.uninstallProgress) return;
    var p = progress || { phase: 'stopping_injector', pct: 0, done: false, error: null };
    var pct = Math.max(0, Math.min(100, Number(p.pct) || 0));
    var failed = p.phase === 'error' || !!p.error;
    var finished = !!(p.done || failed);
    el.uninstallWarning.hidden = true;
    el.uninstallActions.hidden = true;
    el.uninstallProgress.classList.add('show');
    el.uninstallProgress.classList.toggle('error', failed);
    el.uninstallProgressTitle.textContent = failed ? t('uninstallError') : t('uninstallProgressTitle');
    el.uninstallBarFill.style.width = pct + '%';
    el.uninstallBar.setAttribute('aria-valuenow', String(pct));
    var step = uninstallPhaseText(p);
    el.uninstallStep.textContent = step;
    if (!finished && !failed) {
      var pctSpan = document.createElement('span');
      pctSpan.className = 'uninstall-pct';
      pctSpan.textContent = pct + '%';
      el.uninstallStep.appendChild(pctSpan);
    }
    if (el.uninstallNotice) el.uninstallNotice.hidden = finished;
    if (failed) {
      el.uninstallError.hidden = false;
      el.uninstallErrorText.textContent = p.error || p.detail || step;
    } else {
      el.uninstallError.hidden = true;
      el.uninstallErrorText.textContent = '';
    }
    el.uninstallProgressActions.hidden = !finished;
    el.uninstallClose.disabled = !finished;
    el.uninstallCancel.disabled = !finished;
    el.uninstallConfirm.disabled = !finished;
  }

  function resetUninstallModal() {
    stopUninstallPoll();
    ui.uninstallRunning = false;
    ui.uninstallPollInFlight = false;
    ui.uninstallProgress = null;
    if (!el || !el.uninstallProgress) return;
    el.uninstallWarning.hidden = false;
    el.uninstallActions.hidden = false;
    el.uninstallProgress.classList.remove('show', 'error');
    el.uninstallProgressTitle.textContent = t('uninstallProgressTitle');
    el.uninstallBarFill.style.width = '0%';
    el.uninstallBar.setAttribute('aria-valuenow', '0');
    el.uninstallStep.textContent = '';
    if (el.uninstallNotice) el.uninstallNotice.hidden = false;
    el.uninstallError.hidden = true;
    el.uninstallErrorText.textContent = '';
    el.uninstallProgressActions.hidden = true;
    el.uninstallClose.disabled = false;
    el.uninstallCancel.disabled = false;
    el.uninstallConfirm.disabled = false;
  }

  function finishUninstall(progress) {
    stopUninstallPoll();
    ui.uninstallRunning = false;
    ui.uninstallPollInFlight = false;
    ui.uninstallProgress = progress;
    setUninstallProgressView(progress);
    if (progress && (progress.error || progress.phase === 'error')) {
      toast(t('uninstallError') + ': ' + (progress.error || progress.detail || ''));
    } else {
      toast((progress && progress.warning) || t('uninstallDone'));
    }
    render();
  }

  function pollUninstallProgress() {
    if (!ui.uninstallRunning || ui.uninstallPollInFlight) return;
    ui.uninstallPollInFlight = true;
    request('POST', '/api/action', { action: 'uninstall_progress' }, function (err, data) {
      ui.uninstallPollInFlight = false;
      if (!ui.uninstallRunning) return;
      if (err) return;
      if (!data || data.ok === false) {
        finishUninstall({ phase: 'error', pct: 0, detail: '', done: true, error: (data && data.error) || t('netError') });
        return;
      }
      var p = data.uninstallProgress;
      if (!p) return;
      ui.uninstallProgress = p;
      setUninstallProgressView(p);
      if (p.done || p.error || p.phase === 'error') finishUninstall(p);
    });
  }

  function startUninstallPoll() {
    stopUninstallPoll();
    ui.uninstallPollTimer = setInterval(pollUninstallProgress, 500);
    pollUninstallProgress();
  }

  /* ------------------------------------------------------------------ render */
  function render() {
    if (!srv || !el) return;
    qsa('[data-i18n]').forEach(function (n) { n.textContent = t(n.getAttribute('data-i18n')); });
    qsa('[data-i18n-aria]').forEach(function (n) { n.setAttribute('aria-label', t(n.getAttribute('data-i18n-aria'))); });
    el.gearBtn.title = t('settings');

    var can = canModify();
    var hz90 = srv.umeframeHz === 90;
    var streamSusp = !!srv.streaming;  // PC stream active: Force/Permanently Enable suspended
    var installed = srv.umeInstalled !== false;
    /* "UmeFrame is not installed" banner (created once, shown above the title block) */
    var noUme = shadow.getElementById('noUmeWarning');
    if (!noUme) {
      noUme = document.createElement('div');
      noUme.id = 'noUmeWarning';
      noUme.className = 'no-backup-warning';
      noUme.style.display = 'none';
      if (el.noBackupWarning.parentNode) el.noBackupWarning.parentNode.insertBefore(noUme, el.noBackupWarning);
    }
    noUme.style.display = installed ? 'none' : '';
    noUme.textContent = installed ? '' : t('notInstalled');
    el.applyBtn.disabled = !installed;
    el.applyBtn.classList.toggle('needs-backup', !srv.modifiedApplied);
    el.noBackupWarning.classList.toggle('hidden', !!srv.backupExists || !installed);
    el.masterSwitch.disabled = !can || hz90;
    el.masterSwitch.classList.toggle('on', !!srv.master);
    el.masterSwitch.setAttribute('aria-checked', String(!!srv.master));

    var perHand = !!srv.perHand;
    el.permLeft.disabled = !can || !perHand || hz90;
    el.permRight.disabled = !can || !perHand || hz90;
    el.permLeft.classList.toggle('on', !!srv.permanentOffLeft);
    el.permRight.classList.toggle('on', !!srv.permanentOffRight);
    el.permLeft.setAttribute('aria-checked', String(!!srv.permanentOffLeft));
    el.permRight.setAttribute('aria-checked', String(!!srv.permanentOffRight));

    el.permOnLeft.classList.toggle('on', !!srv.permanentEnableLeft);
    el.permOnRight.classList.toggle('on', !!srv.permanentEnableRight);
    el.permOnLeft.classList.toggle('armed', ui.armedEnableSide === 'left');
    el.permOnRight.classList.toggle('armed', ui.armedEnableSide === 'right');
    el.permOnLeft.disabled = !can || !perHand || !srv.master || hz90 || streamSusp;
    el.permOnRight.disabled = !can || !perHand || !srv.master || hz90 || streamSusp;
    el.permOnLeft.setAttribute('aria-checked', String(!!srv.permanentEnableLeft));
    el.permOnRight.setAttribute('aria-checked', String(!!srv.permanentEnableRight));

    var rem = remaining();
    var shielding = rem > 0;
    if (el.cooldownRow) {
      el.cooldownRow.classList.toggle('cancellable', shielding);
      el.cooldownRow.setAttribute('role', shielding ? 'button' : 'group');
      el.cooldownRow.title = shielding ? t('cancelLockout') : '';
      el.cooldownRow.setAttribute('aria-label', shielding ? t('cancelLockout') : t('cooldownLabel'));
      if (el.cooldownText) el.cooldownText.textContent = shielding ? t('cancelLockout') : t('cooldownLabel');
    }
    forceBtns.forEach(function (btn) {
      var side = btn.getAttribute('data-force');
      var act = shielding && srv.force && srv.force.mode === side;
      btn.classList.toggle('active', act);
      var blocked = !can || !srv.master || shielding || hz90 || streamSusp ||
        (side === 'left' && (srv.permanentOffLeft || !perHand)) ||
        (side === 'right' && (srv.permanentOffRight || !perHand)) ||
        (side === 'both' && (srv.permanentOffLeft || srv.permanentOffRight));
      btn.disabled = blocked;
      btn.setAttribute('aria-pressed', String(act));
    });

    updateCountdown();

    var bothActive = shielding && srv.force && srv.force.mode === 'both';
    var presses = bothActive ? 3 : ui.bothPresses;
    el.forceBothBtn.setAttribute('data-progress', String(presses));
    el.bothCount.textContent = presses + '/3';

    var status;
    if (!installed) status = t('statusNoInstall');
    else if (!srv.master) status = t('off');
    else if (shielding && srv.force.mode === 'left') status = t('leftForced');
    else if (shielding && srv.force.mode === 'right') status = t('rightForced');
    else if (shielding && srv.force.mode === 'both') status = t('bothForced');
    else status = t('auto');
    el.statusText.textContent = status;
    el.serviceState.textContent = !installed ? t('notInstalledShort') : (srv.service === 'running' ? t('running') : t('stopped'));
    el.serviceState.className = (installed && srv.service === 'running') ? 'ok' : 'bad';
    el.statusDot.classList.toggle('off', !srv.master || !installed);

    /* settings */
    var LANG_NAMES = { en: 'English', zh: '中文（简体）', 'zh-Hant': '繁體中文（台灣）' };
    if (el.languageLabel) el.languageLabel.textContent = LANG_NAMES[srv.lang] || 'English';
    if (el.languageBtn) el.languageBtn.disabled = false;
    Array.prototype.slice.call(el.languageList ? el.languageList.querySelectorAll('.fht-dd-item') : []).forEach(function (it) {
      var on = it.getAttribute('data-lang') === srv.lang;
      it.classList.toggle('on', on);
      it.setAttribute('aria-selected', String(on));
    });
    el.languageSyncBtn.disabled = !can || srv.lang === srv.umeLang || !!srv.syncingLang;
    el.languageSyncBtn.classList.toggle('ready', can && srv.lang !== srv.umeLang && !srv.syncingLang);
    el.applyBtn.style.display = srv.modifiedApplied ? 'none' : '';
    el.backupWarning.classList.toggle('hidden', !!srv.modifiedApplied);
    el.restoreBtn.disabled = !can;
    el.updateBtn.disabled = !can;
    el.uninstallBtn.disabled = !srv.backupExists || ui.uninstallRunning;
    el.cooldownRange.disabled = !can || hz90;
    el.cooldownInput.disabled = !can || hz90;
    if (el.cooldownUp) el.cooldownUp.disabled = !can || hz90;
    if (el.cooldownDown) el.cooldownDown.disabled = !can || hz90;
    el.protectionSwitch.disabled = !can;
    if (el.findBoostSwitch) {
      el.findBoostSwitch.disabled = !can;
      var fbOn = srv.findBoost === true;
      el.findBoostSwitch.classList.toggle('on', fbOn);
      el.findBoostSwitch.setAttribute('aria-checked', String(fbOn));
      if (el.findBoostStatus) el.findBoostStatus.textContent = fbOn ? t('findBoostOn') : t('findBoostOff');
      if (el.findBoostRisk) el.findBoostRisk.textContent = t('findBoostRisk');
    }
    var secs = Math.round((srv.cooldownMs || 0) / 1000);
    el.cooldownRange.value = String(Math.min(10, secs));
    if (shadow.activeElement !== el.cooldownInput) el.cooldownInput.value = String(secs);
    el.protectionSwitch.classList.toggle('on', !srv.protectionDisabled);
    el.protectionSwitch.setAttribute('aria-checked', String(!srv.protectionDisabled));
    el.protectionStatus.textContent = srv.protectionDisabled ? t('protectionOff') : t('protectionOn');
    if (el.updateChannelLabel) el.updateChannelLabel.textContent = srv.updateChannel === 'beta' ? t('channelBeta') : t('channelStable');
    if (el.updateChannelBtn) el.updateChannelBtn.disabled = !installed;
    Array.prototype.slice.call(el.updateChannelList ? el.updateChannelList.querySelectorAll('.fht-dd-item') : []).forEach(function (it) {
      var on = it.getAttribute('data-channel') === (srv.updateChannel || 'stable');
      it.classList.toggle('on', on);
      it.setAttribute('aria-selected', String(on));
    });
    var uinfo = srv.updateInfo;
    el.updateStatus.textContent = (uinfo && typeof uinfo === 'object')
      ? (uinfo.available ? t('updateAvailable').replace('{v}', uinfo.latestVersion || '?') : t('upToDate'))
      : '';
    if (el.versionNote) el.versionNote.textContent = 'v' + (srv.version || '0.2.1') + ' · by 无色之羽';
    if (el.backupPathNote) el.backupPathNote.textContent = t('backupPathLabel').replace('{p}', srv.backupPath || '~/.local/share/umeframe-quick-panel-backup');
    if (ui.uninstallProgress && (ui.uninstallProgress.error || ui.uninstallProgress.phase === 'error')) {
      el.uninstallProgressTitle.textContent = t('uninstallError');
    }

    /* per-hand capability note */
    var note = shadow.getElementById('perHandNote');
    if (!perHand) {
      if (!note) {
        note = document.createElement('div');
        note.id = 'perHandNote';
        note.className = 'perhand-note';
        var scroll = shadow.getElementById('scrollArea');
        if (scroll) scroll.appendChild(note);
      }
      note.textContent = t('perHandUnavailable');
    } else if (note && note.parentNode) {
      note.parentNode.removeChild(note);
    }

    if (active && shielding && !ui.tickTimer) ui.tickTimer = setInterval(onTick, 100);
    else if ((!shielding || !active) && ui.tickTimer) stopTick();
  }

  function updateCountdown() {
    var rem = remaining();
    var total = Math.max(1, srv.force ? srv.force.totalMs : (srv.cooldownMs || 5000));
    el.lockBar.style.width = Math.min(100, rem / total * 100) + '%';
    el.lockLabel.textContent = (rem / 1000).toFixed(1) + 's';
  }
  function stopTick() { if (ui.tickTimer) { clearInterval(ui.tickTimer); ui.tickTimer = null; } }
  function onTick() {
    if (disposed || !active) { stopTick(); return; }
    if (remaining() > 0) { updateCountdown(); return; }
    stopTick();
    ui.bothPresses = 0;
    refresh();
  }

  function requireApplied() {
    if (srv && srv.umeInstalled === false) { toast(t('umeNotInstalledToast')); return false; }
    if (canModify()) return true;
    toast(t('needApplyBackup'));
    return false;
  }
  function resetArmed() { ui.armedEnableSide = null; }
  function forceBlockedReason(side) {
    if (!requireApplied()) return true;
    if (srv && srv.umeframeHz === 90) return true;
    if (srv && srv.streaming) return true;
    if (!srv.master) { toast(t('masterOffToast')); return true; }
    if (side === 'left' && srv.permanentOffLeft) { toast(t('sideDisabled')); return true; }
    if (side === 'right' && srv.permanentOffRight) { toast(t('sideDisabled')); return true; }
    if (side === 'both' && (srv.permanentOffLeft || srv.permanentOffRight)) { toast(t('sideDisabled')); return true; }
    if (side !== 'both' && !srv.perHand) { toast(t('perHandUnavailable')); return true; }
    if (remaining() > 0) return true;
    return false;
  }
  function doForce(side) {
    if (forceBlockedReason(side)) return;
    resetArmed(); ui.bothPresses = 0;
    act('force', { side: side });
  }

  /* ------------------------------------------------------------------ panel DOM (once) */
  function initPanelDom() {
    if (shadow) return;
    host = document.createElement('div');
    host.id = HOST_ID;
    host.style.cssText = 'display:flex;flex-direction:column;flex:0 0 auto;min-height:0;min-width:0;transform-origin:top left;';
    shadow = host.attachShadow ? host.attachShadow({ mode: 'open' }) : host;
    var OVERRIDE_CSS =
      ':host{all:initial;color-scheme:dark;font-family:"Segoe UI","Noto Sans SC","Microsoft YaHei",system-ui,sans-serif}' +
      '.stage{height:100%;padding:0;display:block}' +
      '.device{width:100%;height:100%;border-radius:0;border:0;box-shadow:none;background:#0a0d12}' +
      '.qam{margin:0}' +
      '.panel{margin-top:0;height:100%;border-radius:0;border:0}' +
      '.panel-head{padding:22px 26px 8px}' +
      '.title{font-size:34px}' +
      '.subtitle{font-size:18px;margin-top:6px}' +
      '.scroll{padding:8px 26px 96px}' +
      '.row-label{font-size:20px}' +
      '.section{font-size:20px;margin:20px 0 8px}' +
      '.force-btn{font-size:20px;min-height:56px}' +
      '.force-row-second{margin-top:18px}' +
      '.note{font-size:14px}' +
      '.no-backup-warning{font-size:14px}' +
      '.perhand-note{margin:8px 0 0;color:#ffb35c;font-size:14px;line-height:1.5}' +
      '.toast{position:absolute;bottom:24px}' +
      /* The host is a transformed (scaled) box, so position:fixed children are
       * laid out against the host, not against the real viewport. Size the
       * settings/dialog modals against the host too (vh would be unscaled and
       * push the top of the modal, e.g. the backup button, out of view). */
      '.backdrop{padding:10px}' +
      '.modal{width:100%;max-width:100%;max-height:100%;box-sizing:border-box;padding:22px 24px 48px}' +
      'input[type=number]::-webkit-inner-spin-button,input[type=number]::-webkit-outer-spin-button{-webkit-appearance:none;margin:0}' +
      '.fht-num{position:relative;display:flex;width:112px;flex:0 0 auto}' +
      '.fht-num input[type=number]{width:100%;padding-right:42px;text-align:center;appearance:textfield;-moz-appearance:textfield;box-sizing:border-box}' +
      '.fht-num-btns{position:absolute;right:4px;top:4px;bottom:4px;width:36px;display:flex;flex-direction:column;border-radius:9px;overflow:hidden;border:1px solid #3a4a61;background:#0b1119}' +
      '.fht-num-btns button{flex:1 1 50%;border:0;background:transparent;color:#cbd7e8;font-size:13px;line-height:1;cursor:pointer;padding:0;display:flex;align-items:center;justify-content:center}' +
      '.fht-num-btns button:first-child{border-bottom:1px solid #233247}' +
      '.fht-num-btns button:hover:not(:disabled){background:#17395c;color:#fff}' +
      '.fht-num-btns button:active:not(:disabled){background:#20558c}' +
      '.fht-num-btns button:disabled{opacity:.35;cursor:not-allowed}' +
      '.closed-overlay{padding:10px}' +
      '.closed-box{max-height:100%;overflow:auto}' +
      '.fht-dd{position:relative;width:100%}' +
      '.fht-dd-btn{width:100%;height:52px;border-radius:14px;border:1px solid #3a4a61;background:#0b1119;color:#eef4ff;font:inherit;font-size:20px;display:flex;align-items:center;justify-content:space-between;padding:0 14px;cursor:pointer}' +
      '.fht-dd-btn:disabled{opacity:.45;cursor:not-allowed}' +
      '.fht-dd.open .fht-dd-caret{transform:rotate(180deg)}' +
      '.fht-dd-list{display:none;margin-top:8px;border:1px solid #3a4a61;border-radius:14px;background:#0b1119;overflow:hidden}' +
      '.fht-dd.open .fht-dd-list{display:block}' +
      '.fht-dd-item{display:block;width:100%;text-align:left;padding:13px 14px;font:inherit;font-size:19px;color:#dfe9f7;background:transparent;border:0;border-bottom:1px solid #1c2635;cursor:pointer}' +
      '.fht-dd-item:last-child{border-bottom:0}' +
      '.fht-dd-item.on{color:#fff;background:#17395c}' +
      '.fht-dd-item:hover{background:#132a40}';
    shadow.innerHTML = '<style>' + PANEL_CSS + OVERRIDE_CSS + '</style>' + PANEL_HTML;
    var mockTabbar = shadow.querySelector('.tabbar');
    if (mockTabbar) mockTabbar.remove();

    el = {
      masterSwitch: $('masterSwitch'), forceBothBtn: $('forceBothBtn'), bothCount: $('bothCount'),
      lockLabel: $('lockLabel'), lockBar: $('lockBar'), cooldownRow: $('cooldownRow'), cooldownText: $('cooldownText'),
      statusDot: $('statusDot'), statusText: $('statusText'),
      serviceState: $('serviceState'), permLeft: $('permLeft'), permRight: $('permRight'),
      permOnLeft: $('permOnLeft'), permOnRight: $('permOnRight'), gearBtn: $('gearBtn'),
      openUmeFrameBtn: $('openUmeFrameBtn'), toast: $('toast'),
      settingsBackdrop: $('settingsBackdrop'), closeSettings: $('closeSettings'),
      language: $('language'), languageSyncBtn: $('languageSyncBtn'), applyBtn: $('applyBtn'),
      backupWarning: $('backupWarning'), restoreBtn: $('restoreBtn'),
      cooldownRange: $('cooldownRange'), cooldownInput: $('cooldownInput'), cooldownUp: $('cooldownUp'), cooldownDown: $('cooldownDown'),
      protectionSwitch: $('protectionSwitch'), protectionStatus: $('protectionStatus'),
      findBoostSwitch: $('findBoostSwitch'), findBoostStatus: $('findBoostStatus'), findBoostRisk: $('findBoostRisk'), doneBtn: $('doneBtn'),
      riskBackdrop: $('riskBackdrop'), riskClose: $('riskClose'), riskCancel: $('riskCancel'),
      riskConfirm: $('riskConfirm'), riskCount: $('riskCount'), riskCountdown: $('riskCountdown'),
      bothOffBackdrop: $('bothOffBackdrop'), bothOffClose: $('bothOffClose'), bothOffOk: $('bothOffOk'),
      noBackupWarning: $('noBackupWarning'),
      restoreBackdrop: $('restoreBackdrop'), restoreClose: $('restoreClose'), restoreCancel: $('restoreCancel'), restoreConfirm: $('restoreConfirm'),
      updateBtn: $('updateBtn'), uninstallBtn: $('uninstallBtn'), uninstallBackdrop: $('uninstallBackdrop'), uninstallClose: $('uninstallClose'), uninstallCancel: $('uninstallCancel'), uninstallConfirm: $('uninstallConfirm'),
      uninstallWarning: $('uninstallWarning'), uninstallActions: $('uninstallActions'), uninstallProgress: $('uninstallProgress'),
      uninstallProgressTitle: $('uninstallProgressTitle'), uninstallBar: $('uninstallBar'), uninstallBarFill: $('uninstallBarFill'),
      uninstallStep: $('uninstallStep'), uninstallNotice: $('uninstallNotice'), uninstallError: $('uninstallError'), uninstallErrorText: $('uninstallErrorText'),
      uninstallProgressActions: $('uninstallProgressActions'), uninstallDismiss: $('uninstallDismiss'),
      damagedBackdrop: $('damagedBackdrop'), damagedClose: $('damagedClose'), damagedOk: $('damagedOk'),
      residualBackdrop: $('residualBackdrop'), residualClose: $('residualClose'), residualCancel: $('residualCancel'), residualConfirm: $('residualConfirm'),
      versionBackdrop: $('versionBackdrop'), versionClose: $('versionClose'), versionCancel: $('versionCancel'), versionConfirm: $('versionConfirm'), ignoreVersionCheck: $('ignoreVersionCheck'), closedOverlay: $('closedOverlay'),
      updateStatus: $('updateStatus'), versionNote: $('versionNote'), backupPathNote: $('backupPathNote'),
      languageDD: $('languageDD'), languageBtn: $('languageBtn'), languageLabel: $('languageLabel'), languageList: $('languageList'),
      updateChannelDD: $('updateChannelDD'), updateChannelBtn: $('updateChannelBtn'), updateChannelLabel: $('updateChannelLabel'), updateChannelList: $('updateChannelList')
    };
    forceBtns = qsa('.force-btn');
    bindEvents();
    boot();
  }

  /* ------------------------------------------------------------------ events (bound once) */
  function bindEvents() {
    el.masterSwitch.addEventListener('click', function () {
      if (srv && srv.umeframeHz === 90) return;
      if (!requireApplied()) return;
      resetArmed(); ui.bothPresses = 0;
      act('set_master', { on: !srv.master });
    });
    forceBtns.forEach(function (btn) {
      btn.addEventListener('click', function () {
        var side = btn.getAttribute('data-force');
        if (side === 'both') {
          if (forceBlockedReason('both')) return;
          resetArmed();
          ui.bothPresses = Math.min(3, ui.bothPresses + 1);
          jelly(el.forceBothBtn);
          if (ui.bothPresses >= 3) doForce('both'); else render();
        } else {
          doForce(side);
        }
      });
    });
    el.openUmeFrameBtn.addEventListener('click', function () {
      toast(t('opening'));
      act('open_umeframe');
    });

    function togglePermanentOff(side) {
      if (srv && srv.umeframeHz === 90) return;
      if (!requireApplied()) return;
      if (!srv.perHand) { toast(t('perHandUnavailable')); return; }
      resetArmed(); ui.bothPresses = 0;
      act('set_perm_off', { side: side, on: side === 'left' ? !srv.permanentOffLeft : !srv.permanentOffRight });
    }
    el.permLeft.addEventListener('click', function () { togglePermanentOff('left'); });
    el.permRight.addEventListener('click', function () { togglePermanentOff('right'); });

    function togglePermanentEnable(side) {
      if (srv && srv.umeframeHz === 90) return;
      if (srv && srv.streaming) return;
      if (!requireApplied()) return;
      if (!srv.perHand) { toast(t('perHandUnavailable')); return; }
      if (!srv.master) return;
      ui.bothPresses = 0;
      var isOn = side === 'left' ? srv.permanentEnableLeft : srv.permanentEnableRight;
      var otherOn = side === 'left' ? srv.permanentEnableRight : srv.permanentEnableLeft;
      if (isOn) { resetArmed(); act('set_perm_on', { side: side, on: false }); return; }
      if (otherOn && ui.armedEnableSide !== side) {
        ui.armedEnableSide = side; render(); toast(t('enableConfirm')); return;
      }
      resetArmed();
      act('set_perm_on', { side: side, on: true });
    }
    el.permOnLeft.addEventListener('click', function () { togglePermanentEnable('left'); });
    if (el.cooldownRow) el.cooldownRow.addEventListener('click', function () {
      if (remaining() <= 0 || !srv || !srv.force) return;
      act('cancel_force', {});
    });
    el.permOnRight.addEventListener('click', function () { togglePermanentEnable('right'); });

    el.gearBtn.addEventListener('click', function () { el.settingsBackdrop.classList.add('show'); refresh(); });
    el.closeSettings.addEventListener('click', function () { el.settingsBackdrop.classList.remove('show'); });
    el.doneBtn.addEventListener('click', function () { el.settingsBackdrop.classList.remove('show'); });
    el.settingsBackdrop.addEventListener('click', function (e) { if (e.target === el.settingsBackdrop) el.settingsBackdrop.classList.remove('show'); });

    function closeDDs(except) {
      [el.languageDD, el.updateChannelDD].forEach(function (dd) {
        if (!dd || dd === except) return;
        dd.classList.remove('open');
        var b = dd.querySelector('.fht-dd-btn');
        if (b) b.setAttribute('aria-expanded', 'false');
      });
    }
    function toggleDD(dd, btn) {
      if (!dd || !btn || btn.disabled) return;
      var open = !dd.classList.contains('open');
      closeDDs(dd);
      dd.classList.toggle('open', open);
      btn.setAttribute('aria-expanded', String(open));
    }
    if (el.languageBtn) el.languageBtn.addEventListener('click', function (e) {
      e.preventDefault(); e.stopPropagation();
      toggleDD(el.languageDD, el.languageBtn);
    });
    if (el.languageList) el.languageList.addEventListener('click', function (e) {
      var it = e.target && e.target.closest ? e.target.closest('[data-lang]') : null;
      if (!it) return;
      e.preventDefault(); e.stopPropagation();
      closeDDs();
      var next = it.getAttribute('data-lang');
      if (next !== 'zh' && next !== 'en' && next !== 'zh-Hant') return;
      resetArmed();
      act('set_lang', { lang: next });
    });
    el.languageSyncBtn.addEventListener('click', function () {
      if (!requireApplied()) return;
      if (srv.lang === srv.umeLang) return;
      resetArmed();
      act('lang_sync');
    });

    el.applyBtn.addEventListener('click', function () {
      if (srv && srv.umeInstalled === false) { toast(t('umeNotInstalledToast')); return; }
      if (!srv || srv.modifiedApplied) return;
      act('backup_apply', null, function (err, data) {
        if (data && data.ok) toast(data.hadBackup ? t('applyBackupOverwrite') : t('applyBackupDone'));
      });
    });

    el.restoreBtn.addEventListener('click', function () {
      if (!srv || !srv.modifiedApplied) return;
      el.restoreBackdrop.classList.add('show');
    });
    el.restoreClose.addEventListener('click', function () { el.restoreBackdrop.classList.remove('show'); });
    el.restoreCancel.addEventListener('click', function () { el.restoreBackdrop.classList.remove('show'); });
    el.restoreBackdrop.addEventListener('click', function (e) { if (e.target === el.restoreBackdrop) el.restoreBackdrop.classList.remove('show'); });
    el.restoreConfirm.addEventListener('click', function () {
      el.restoreBackdrop.classList.remove('show');
      act('restore', null, function (err, data) {
        if (!err && data && data.ok) toast(data.warning || t('restoreDone'));
        else if (!err) toast(t('restoreFailed'));
      });
    });

    if (el.updateChannelBtn) el.updateChannelBtn.addEventListener('click', function (e) {
      e.preventDefault(); e.stopPropagation();
      toggleDD(el.updateChannelDD, el.updateChannelBtn);
    });
    if (el.updateChannelList) el.updateChannelList.addEventListener('click', function (e) {
      var it = e.target && e.target.closest ? e.target.closest('[data-channel]') : null;
      if (!it) return;
      e.preventDefault(); e.stopPropagation();
      closeDDs();
      var ch = it.getAttribute('data-channel');
      if (ch !== 'stable' && ch !== 'beta') return;
      act('set_update_channel', { channel: ch }, function () { refresh(); });
    });
    /* clicking anywhere else (in the panel) closes open dropdowns */
    if (shadow) shadow.addEventListener('click', function (e) {
      var dd = e.target && e.target.closest ? e.target.closest('.fht-dd') : null;
      closeDDs(dd);
    });
    el.updateBtn.addEventListener('click', function () {
      if (!requireApplied()) return;
      toast(t('checkingUpdate'));
      act('check_update', null, function (err, data) {
        if (err || !data || data.ok === false) {
          toast(t('updateFailed') + (data && data.error ? ': ' + data.error : ''));
          return;
        }
        var info = data.updateInfo || (srv && srv.updateInfo);
        render();
        if (info && info.available) {
          toast(t('updateInstalling'));
          act('update_install', null, function (err2, data2) {
            if (err2 || !data2 || data2.ok === false) {
              toast(t('updateFailed') + (data2 && data2.error ? ': ' + data2.error : ''));
              return;
            }
            toast(t('updateInstalled'));
          });
        } else {
          toast(t('updateUpToDate'));
        }
      });
    });
    el.uninstallBtn.addEventListener('click', function () {
      if (!srv || !srv.backupExists || ui.uninstallRunning) return;
      resetUninstallModal();
      el.uninstallBackdrop.classList.add('show');
    });
    function closeUninstall() {
      if (ui.uninstallRunning) return;
      el.uninstallBackdrop.classList.remove('show');
      resetUninstallModal();
    }
    el.uninstallClose.addEventListener('click', closeUninstall);
    el.uninstallCancel.addEventListener('click', closeUninstall);
    el.uninstallBackdrop.addEventListener('click', function (e) { if (e.target === el.uninstallBackdrop) closeUninstall(); });
    if (el.uninstallDismiss) el.uninstallDismiss.addEventListener('click', closeUninstall);
    el.uninstallConfirm.addEventListener('click', function () {
      if (ui.uninstallRunning) return;
      el.settingsBackdrop.classList.remove('show');
      ui.uninstallRunning = true;
      ui.uninstallPollInFlight = false;
      ui.uninstallProgress = { phase: 'stopping_injector', pct: 0, detail: '', done: false, error: null };
      setUninstallProgressView(ui.uninstallProgress);
      request('POST', '/api/action', { action: 'uninstall' }, function (err, data) {
        if (!ui.uninstallRunning) return;
        if (err || !data || data.ok === false) {
          finishUninstall({ phase: 'error', pct: 0, detail: '', done: true,
            error: (data && data.error) || (err && err.message) || t('netError') });
          return;
        }
        if (data.uninstallProgress) {
          ui.uninstallProgress = data.uninstallProgress;
          setUninstallProgressView(data.uninstallProgress);
          if (data.uninstallProgress.done || data.uninstallProgress.error || data.uninstallProgress.phase === 'error') {
            finishUninstall(data.uninstallProgress);
            return;
          }
        }
        startUninstallPoll();
      });
    });

    function stepCooldown(delta) {
      if (!srv || !canModify() || srv.umeframeHz === 90) return;
      var v = Number(el.cooldownInput.value);
      if (!Number.isFinite(v)) v = Math.round((srv.cooldownMs || 0) / 1000);
      v = Math.max(0, Math.min(60, Math.round(v) + delta));
      el.cooldownInput.value = String(v);
      el.cooldownRange.value = String(Math.min(10, v));
      act('set_cooldown', { sec: v });
    }
    if (el.cooldownUp) el.cooldownUp.addEventListener('click', function (e) { e.preventDefault(); stepCooldown(1); });
    if (el.cooldownDown) el.cooldownDown.addEventListener('click', function (e) { e.preventDefault(); stepCooldown(-1); });
    el.cooldownRange.addEventListener('input', function (e) {
      var v = Math.max(0, Math.min(10, Number(e.target.value) || 0));
      el.cooldownInput.value = String(v);
    });
    el.cooldownRange.addEventListener('change', function (e) {
      if (srv && srv.umeframeHz === 90) return;
      var v = Math.max(0, Math.min(10, Number(e.target.value) || 0));
      act('set_cooldown', { sec: v });
    });
    el.cooldownInput.addEventListener('change', function (e) {
      if (srv && srv.umeframeHz === 90) { render(); return; }
      var v = Number(e.target.value);
      if (!Number.isFinite(v)) v = 5;
      v = Math.max(0, Math.min(60, Math.round(v)));
      e.target.value = String(v);
      act('set_cooldown', { sec: v });
    });

    function updateRiskUi() {
      el.riskCount.textContent = ui.riskClicks + '/3';
      el.riskCountdown.textContent = ui.riskRemaining + 's';
      el.riskConfirm.disabled = ui.riskRemaining > 0;
    }
    function closeRisk() {
      if (ui.riskTimer) { clearInterval(ui.riskTimer); ui.riskTimer = null; }
      el.riskBackdrop.classList.remove('show');
    }
    function openRisk() {
      ui.riskClicks = 0; ui.riskRemaining = 3; updateRiskUi();
      el.riskBackdrop.classList.add('show');
      if (ui.riskTimer) clearInterval(ui.riskTimer);
      ui.riskTimer = setInterval(function () {
        ui.riskRemaining = Math.max(0, ui.riskRemaining - 1);
        updateRiskUi();
        if (ui.riskRemaining <= 0) { clearInterval(ui.riskTimer); ui.riskTimer = null; }
      }, 1000);
    }
    if (el.findBoostSwitch) el.findBoostSwitch.addEventListener('click', function () {
      if (!srv || !canModify()) return;
      act('set_find_boost', { on: srv.findBoost !== true });
    });
    el.protectionSwitch.addEventListener('click', function () {
      if (!srv || !canModify()) return;
      if (srv.protectionDisabled) {
        act('set_protection', { disabled: false }, function () { toast(t('protectionEnabledToast')); });
      } else {
        openRisk();
      }
    });
    el.riskClose.addEventListener('click', closeRisk);
    el.riskCancel.addEventListener('click', closeRisk);
    el.riskBackdrop.addEventListener('click', function (e) { if (e.target === el.riskBackdrop) closeRisk(); });
    el.riskConfirm.addEventListener('click', function () {
      if (ui.riskRemaining > 0) return;
      jelly(el.riskConfirm);
      ui.riskClicks += 1; updateRiskUi();
      if (ui.riskClicks >= 3) {
        closeRisk();
        act('set_protection', { disabled: true }, function () { toast(t('protectionDisabledToast')); });
      }
    });

    function closeBothOff() { el.bothOffBackdrop.classList.remove('show'); }
    el.bothOffClose.addEventListener('click', closeBothOff);
    el.bothOffOk.addEventListener('click', closeBothOff);
    el.bothOffBackdrop.addEventListener('click', function (e) { if (e.target === el.bothOffBackdrop) closeBothOff(); });

    function closeResidual() { el.residualBackdrop.classList.remove('show'); }
    function cancelResidual() { closeResidual(); el.closedOverlay.classList.add('show'); }
    el.residualClose.addEventListener('click', cancelResidual);
    el.residualCancel.addEventListener('click', cancelResidual);
    el.residualBackdrop.addEventListener('click', function (e) { if (e.target === el.residualBackdrop) cancelResidual(); });
    el.residualConfirm.addEventListener('click', function () {
      closeResidual();
      act('restore_residual', null, function (err, data) {
        if (!err && data && data.ok) {
          toast(data.warning || t('restoreDone'));
          el.settingsBackdrop.classList.add('show');
        } else {
          el.damagedBackdrop.classList.add('show');
        }
      });
    });

    function closeDamaged() { el.damagedBackdrop.classList.remove('show'); }
    el.damagedClose.addEventListener('click', closeDamaged);
    el.damagedOk.addEventListener('click', closeDamaged);
    el.damagedBackdrop.addEventListener('click', function (e) { if (e.target === el.damagedBackdrop) closeDamaged(); });
    function closeVersion() { el.versionBackdrop.classList.remove('show'); }
    el.versionClose.addEventListener('click', function () { closeVersion(); if (ui.firstRunPending) { ui.firstRunPending = false; el.settingsBackdrop.classList.add('show'); } });
    el.versionCancel.addEventListener('click', function () { closeVersion(); el.closedOverlay.classList.add('show'); });
    el.versionConfirm.addEventListener('click', function () {
      var ignore = !!el.ignoreVersionCheck.checked;
      closeVersion();
      act('set_ignore_version_warning', { value: ignore });
      ui.firstRunPending = false;
      if (!ignore) act('ack_version_boot');
      if (!ignore && srv && !srv.backupExists) el.settingsBackdrop.classList.add('show');
    });
    el.ignoreVersionCheck.addEventListener('change', function (e) {
      act('set_ignore_version_warning', { value: !!e.target.checked });
    });
  }

  /* ------------------------------------------------------------------ boot */
  function boot() {
    if (disposed || ui.bootStarted) return;
    ui.bootStarted = true;
    refresh(function (err) {
      if (disposed) return;
      if (err || !srv) { ui.bootStarted = false; ui.bootTimer = setTimeout(boot, 2000); return; }
      if (srv.restartNotice) toast(t('restartNotice'));
      if (srv.popupBothOff) el.bothOffBackdrop.classList.add('show');
      act('ack_popups');
      var versionOk = srv.compatible !== false;
      if (srv.residual) { el.residualBackdrop.classList.add('show'); }
      else if (srv.damaged) { el.damagedBackdrop.classList.add('show'); }
      else if (!versionOk && !srv.ignoreVersionWarning) {
        el.ignoreVersionCheck.checked = false;
        el.versionBackdrop.classList.add('show');
        ui.firstRunPending = true;
      } else if (!srv.hasOpened && !srv.backupExists && srv.umeInstalled !== false) {
        el.settingsBackdrop.classList.add('show');
      }
      if (!srv.hasOpened) act('opened');
      if (ui.pollTimer) clearInterval(ui.pollTimer);
      ui.pollTimer = setInterval(function () { if (active && !disposed) refresh(); }, POLL_OPEN_MS);
      render();
    });
  }

  /* ------------------------------------------------------------------ QAM discovery (real DOM) */
  function qamParts() {
    var root = document.getElementById('QuickAccess-Menu');
    if (!root) return null;
    var tablist = root.querySelector('[role="tablist"]');
    if (!tablist) return null;
    var bodies = Array.prototype.slice.call(root.querySelectorAll('[id^="quickaccess_content_"]'));
    if (!bodies.length) return null;
    var wrappers = [];
    bodies.forEach(function (b) { if (b.parentElement && wrappers.indexOf(b.parentElement) < 0) wrappers.push(b.parentElement); });
    var scroll = wrappers[0] && wrappers[0].parentElement;
    if (!scroll) return null;
    return { root: root, tablist: tablist, bodies: bodies, wrappers: wrappers, scroll: scroll };
  }

  function grabTpl(p) {
    if (!p.wrappers.length) return null;
    var shown = null, hidden = null;
    p.wrappers.forEach(function (w) {
      if (rendered(w)) { if (!shown) shown = w; }
      else if (!hidden) hidden = w;
    });
    var base = shown || p.wrappers[0];
    var baseCls = classList(base);
    var activeExtra = '';
    if (shown && hidden) {
      var hSet = classList(hidden);
      activeExtra = baseCls.filter(function (c) { return hSet.indexOf(c) < 0; }).join(' ');
    }
    var aSet = activeExtra ? activeExtra.split(' ') : [];
    var wrapperCls = baseCls.filter(function (c) { return aSet.indexOf(c) < 0; }).join(' ');
    var tabExtra = '';
    var sel = p.tablist.querySelector('[role="tab"][aria-selected="true"]');
    if (sel) {
      var selSet = classList(sel);
      var tabs = Array.prototype.slice.call(p.tablist.querySelectorAll('[role="tab"]'));
      for (var i = 0; i < tabs.length; i++) {
        if (tabs[i] === sel) continue;
        var tSet = classList(tabs[i]);
        var diff = selSet.filter(function (c) { return tSet.indexOf(c) < 0; });
        if (diff.length) { tabExtra = diff.join(' '); break; }
      }
    }
    return { wrapperCls: wrapperCls, activeExtra: activeExtra, tabExtra: tabExtra };
  }

  function stockTabSelected(p) {
    var tabs = Array.prototype.slice.call(p.tablist.querySelectorAll('[role="tab"]'));
    for (var i = 0; i < tabs.length; i++) {
      if (tabs[i].id === TAB_ID) continue;
      if (tabs[i].getAttribute('aria-selected') === 'true') return true;
    }
    return false;
  }

  function bindTabHandlers(tab) {
    if (tab._fhtBound) return;
    tab._fhtBound = true;
    tab.addEventListener('click', function (e) {
      e.preventDefault(); e.stopPropagation();
      activate(true);
    }, true);
    tab.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') {
        e.preventDefault(); e.stopPropagation();
        activate(true);
      }
    }, true);
  }

  function buildTab(p) {
    var existing = document.getElementById(TAB_ID);
    if (existing && existing.isConnected) { tabEl = existing; bindTabHandlers(existing); return; }
    var tabs = Array.prototype.slice.call(p.tablist.querySelectorAll('[role="tab"]')).filter(function (t) { return t.id !== TAB_ID; });
    if (!tabs.length) return;
    var anchor = tabs[tabs.length - 1]; /* the "?" help tab */
    var tab = anchor.cloneNode(true);
    tab.id = TAB_ID;
    tab.setAttribute('data-fht-qam', 'tab');
    tab.removeAttribute('aria-labelledby');
    tab.setAttribute('aria-label', 'UmeFrame Quick Panel');
    tab.setAttribute('aria-controls', PANEL_ID);
    tab.setAttribute('aria-selected', 'false');
    tab.title = 'UmeFrame Quick Panel';
    var svg = tab.querySelector('svg');
    var ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36" fill="none">' +
      '<path d="M12 20V8a2 2 0 0 1 4 0v7" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>' +
      '<path d="M16 14V7a2 2 0 0 1 4 0v7" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>' +
      '<path d="M20 14V9a2 2 0 0 1 4 0v9a8 8 0 0 1-8 8h-.6a7 7 0 0 1-6-3.2l-2.6-4.1a2 2 0 0 1 3.3-2.2L12 20" ' +
      'stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    if (svg) svg.outerHTML = ICON;
    else tab.insertAdjacentHTML('afterbegin', ICON);
    bindTabHandlers(tab);
    anchor.parentNode.insertBefore(tab, anchor.nextSibling);
    tabEl = tab;
  }

  function buildPanel(p) {
    var existing = document.getElementById(PANEL_ID);
    if (existing && existing.isConnected) {
      /* A stale/cloned wrapper may contain a host copy without a shadow root:
       * drop such copies and re-attach our real host. */
      var dups = existing.querySelectorAll('[id="' + HOST_ID + '"]');
      for (var i = 0; i < dups.length; i++) if (dups[i] !== host && dups[i].parentNode) dups[i].parentNode.removeChild(dups[i]);
      wrapperEl = existing;
      if (shadow && host && host.parentNode !== wrapperEl) wrapperEl.appendChild(host);
      return;
    }
    initPanelDom();
    var w = document.createElement('div');
    w.id = PANEL_ID;
    w.setAttribute('data-fht-qam', 'panel');
    w.className = 'fht-qam-panel-wrap ' + (tpl ? tpl.wrapperCls : '');
    w.style.cssText = 'display:none;flex-direction:column;flex:1 1 auto;min-height:0;min-width:0;overflow:hidden;';
    w.appendChild(host);
    p.scroll.appendChild(w);
    wrapperEl = w;
    if (typeof ResizeObserver !== 'undefined') {
      try {
        if (wrapperEl._fhtRO) wrapperEl._fhtRO.disconnect();
        wrapperEl._fhtRO = new ResizeObserver(function () { if (active) applyScale(); });
        wrapperEl._fhtRO.observe(wrapperEl);
      } catch (e) {}
    }
  }

  function showMine(p) {
    if (!wrapperEl || !shadow) initPanelDom();
    p.wrappers.forEach(function (w) {
      if (w === wrapperEl) return;
      if (w.style.display !== 'none') w.style.display = 'none';
    });
    if (wrapperEl) {
      wrapperEl.style.display = 'flex';
      var cls = classList(wrapperEl).filter(function (c) { return c !== 'fht-qam-panel-wrap'; });
      if (tpl && tpl.activeExtra) tpl.activeExtra.split(' ').forEach(function (c) { if (c && cls.indexOf(c) < 0) cls.push(c); });
      wrapperEl.className = cls.join(' ');
    }
    if (tabEl) {
      tabEl.setAttribute('aria-selected', 'true');
      var tcls = classList(tabEl);
      if (tpl && tpl.tabExtra) tpl.tabExtra.split(' ').forEach(function (c) { if (c && tcls.indexOf(c) < 0) tcls.push(c); });
      tabEl.className = tcls.join(' ');
    }
    /* unselect the stock tabs visually */
    Array.prototype.slice.call(p.tablist.querySelectorAll('[role="tab"]')).forEach(function (tb) {
      if (tb === tabEl) return;
      tb.setAttribute('aria-selected', 'false');
      if (tpl && tpl.tabExtra) {
        tb.className = classList(tb).filter(function (c) { return tpl.tabExtra.split(' ').indexOf(c) < 0; }).join(' ');
      }
    });
    applyScale();
    syncBlockingModals();
  }

  /* The panel is laid out for a 540px-wide QAM pane (same as preview.html).
   * Real QAM panes come in other widths/heights, so scale the whole shadow UI
   * uniformly to fit instead of letting the CSS crush/wrap into each other. */
  var DESIGN_W = 540;
  function applyScale() {
    if (!wrapperEl || !host) return;
    var w = wrapperEl.clientWidth || 0;
    var h = wrapperEl.clientHeight || 0;
    if (w < 80) return;
    var k = Math.max(0.45, Math.min(1.6, w / DESIGN_W));
    if (h < 80) h = Math.round(DESIGN_W * 1.6);
    var next = { k: k, w: Math.round(w / k), h: Math.round(h / k) };
    if (host._fhtScale && host._fhtScale.k === next.k && host._fhtScale.w === next.w && host._fhtScale.h === next.h) return;
    host._fhtScale = next;
    host.style.transform = 'scale(' + k.toFixed(4) + ')';
    host.style.transformOrigin = 'top left';
    host.style.width = next.w + 'px';
    host.style.height = next.h + 'px';
  }

  /* Panel state lives in this closure across QAM open/close, so dialogs must
   * not stay "shown" while the panel is closed or another tab is selected —
   * otherwise every reopen lands on the Settings (or another) dialog.
   * Blocking dialogs (residual / damaged / incompatible version) are re-shown
   * by syncBlockingModals() whenever the panel is opened again. */
  function closeTransientModals() {
    /* Closing the panel or switching to a native tab cancels every multi-press
     * progress and pending confirmation. None of it is persisted anywhere. */
    resetArmed();
    ui.bothPresses = 0;
    if (ui.riskTimer) { clearInterval(ui.riskTimer); ui.riskTimer = null; }
    ui.riskClicks = 0; ui.riskRemaining = 3;
    if (!el) return;
    ['settingsBackdrop', 'restoreBackdrop', 'uninstallBackdrop', 'riskBackdrop', 'bothOffBackdrop',
     'residualBackdrop', 'damagedBackdrop', 'versionBackdrop'].forEach(function (k) {
      if (k === 'uninstallBackdrop' && ui.uninstallRunning) return;
      if (el[k]) el[k].classList.remove('show');
    });
  }

  function syncBlockingModals() {
    if (!el || !srv) return;
    if (ui.uninstallRunning && el.uninstallBackdrop) {
      el.uninstallBackdrop.classList.add('show');
    }
    if (srv.residual) {
      el.residualBackdrop.classList.add('show');
    } else if (srv.damaged) {
      el.damagedBackdrop.classList.add('show');
    } else if (srv.compatible === false && !srv.ignoreVersionWarning) {
      el.ignoreVersionCheck.checked = false;
      el.versionBackdrop.classList.add('show');
    }
  }

  function hideMine(p) {
    active = false;
    stopTick();
    closeTransientModals();
    if (p) {
      p.wrappers.forEach(function (w) {
        if (w !== wrapperEl && w.style.display === 'none') w.style.display = '';
      });
    }
    if (wrapperEl) {
      wrapperEl.style.display = 'none';
      wrapperEl.className = 'fht-qam-panel-wrap ' + (tpl ? tpl.wrapperCls : '');
    }
    if (tabEl) {
      tabEl.setAttribute('aria-selected', 'false');
      if (tpl && tpl.tabExtra) {
        tabEl.className = classList(tabEl).filter(function (c) { return tpl.tabExtra.split(' ').indexOf(c) < 0; }).join(' ');
      }
    }
  }

  function activate(on) {
    var p = qamParts();
    if (!p) return;
    if (!tpl) tpl = grabTpl(p);
    if (!document.getElementById(TAB_ID)) buildTab(p);
    if (!document.getElementById(PANEL_ID)) buildPanel(p);
    active = !!on;
    if (on) {
      showMine(p);
      refresh();
    } else {
      hideMine(p);
    }
  }

  /* ------------------------------------------------------------------ sync loop */
  var observer = null, scheduled = false, syncTimer = null, syncDebounce = null;
  function onResize() { try { if (active) applyScale(); } catch (e) {} }

  function sync() {
    var p = qamParts();
    if (!p) {
      if (wrapperEl && !wrapperEl.isConnected) { wrapperEl = null; closeTransientModals(); }
      if (tabEl && !tabEl.isConnected) tabEl = null;
      return;
    }
    if (!tpl) tpl = grabTpl(p);
    if (!document.getElementById(TAB_ID) || !tabEl || !tabEl.isConnected) buildTab(p);
    if (!document.getElementById(PANEL_ID) || !wrapperEl || !wrapperEl.isConnected) buildPanel(p);
    if (!active) {
      if (wrapperEl && wrapperEl.style.display !== 'none') wrapperEl.style.display = 'none';
      return;
    }
    if (stockTabSelected(p)) { /* user clicked a native tab */
      hideMine(p);
      return;
    }
    showMine(p);
  }

  function scheduleSync() {
    if (scheduled || disposed) return;
    scheduled = true;
    syncDebounce = setTimeout(function () {
      scheduled = false; syncDebounce = null;
      if (disposed) return;
      try { sync(); } catch (e) { /* never break GamepadUI */ }
    }, 80);
  }

  function onTablistClick(e) {
    var node = e.target;
    while (node && node !== document) {
      if (node.getAttribute && node.getAttribute('role') === 'tab') {
        if (node.id !== TAB_ID && active) {
          var p = qamParts();
          if (p) hideMine(p);
        }
        break;
      }
      node = node.parentNode;
    }
  }

  function startObserver() {
    if (observer) return;
    observer = new MutationObserver(scheduleSync);
    observer.observe(document.body || document.documentElement, { childList: true, subtree: true });
    document.addEventListener('click', onTablistClick, true);
    window.addEventListener('resize', onResize);
    syncTimer = setInterval(function () { try { sync(); } catch (e) {} }, 1500);
  }

  function ensure() {
    try { sync(); } catch (e) {}
  }

  window.__fhtQam = {
    v: 1, version: QP_VERSION, api: API, ensure: ensure, activate: activate,
    open: function () { activate(true); },
    close: function () { activate(false); },
    debug: function () { return { active: active, hasTab: !!document.getElementById(TAB_ID), hasPanel: !!document.getElementById(PANEL_ID), tpl: tpl, scale: host && host._fhtScale || null }; },
    teardown: function () {
      disposed = true;
      stopTick();
      active = false;
      clearInterval(ui.pollTimer);
      clearInterval(ui.riskTimer);
      clearTimeout(ui.bootTimer);
      clearTimeout(syncDebounce);
      if (el && el.toast && el.toast._tid) { clearTimeout(el.toast._tid); el.toast._tid = null; }
      if (observer) { try { observer.disconnect(); } catch (e) {} observer = null; }
      if (syncTimer) { clearInterval(syncTimer); syncTimer = null; }
      try { document.removeEventListener('click', onTablistClick, true); } catch (e) {}
      try { window.removeEventListener('resize', onResize); } catch (e) {}
      var p = qamParts();
      if (p) p.wrappers.forEach(function (w) { if (w.style.display === 'none') w.style.display = ''; });
      [PANEL_ID, TAB_ID, HOST_ID].forEach(function (id) {
        var n = document.getElementById(id);
        if (n && n.parentNode) n.parentNode.removeChild(n);
      });
      try { window.__fhtQam = null; } catch (e) {}
    }
  };
  startObserver();
  sync();
})();
