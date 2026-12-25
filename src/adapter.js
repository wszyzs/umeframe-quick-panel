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

  var QP_VERSION = '0.7.0-beta.1';
  var API = window.__FHT_QAM_API__ || 'http://127.0.0.1:17872';
  var POLL_OPEN_MS = 1200;
  var HEARTBEAT_MS = 1300;
  var HEARTBEAT_TIMEOUT_MS = 1200;
  var HEARTBEAT_MAX_FAILS = 3;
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
    uninstallPollTimer: null, uninstallPollInFlight: false,
    mismatchBusy: false, mismatchNoticePending: false,
    mismatchRestored: false, mismatchDeferred: false, mismatchTimers: [],
    mismatchRestoreWarning: '', diagBusy: false, diagCopied: false, diagTimer: null,
    diagPathCopied: false, diagPathTimer: null, backupChoiceBusy: false, backupNeverShow: false,
    patchQuerying: false, patchRechecking: false, patchApplying: false, patchJustApplied: false,
    patchPollTimer: null, patchStageKey: ''
  };

  /* ------------------------------------------------------------------ DOM refs (filled by initPanelDom) */
  var shadow = null, host = null, el = null, forceBtns = [];
  var wrapperEl = null, tabEl = null, tpl = null, active = false;
  var hiddenWrappers = [];
  var tornDown = false;
  var hbTimer = null, hbInFlight = false, hbFails = 0, hbCtrl = null;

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
  function canModify() {
    if (!srv || srv.umeInstalled === false) return false;
    if (!srv.modifiedApplied) return false;
    if (srv.backupExists === true) return true;
    /* Backup missing but the user chose 是/continue: writes stay enabled on the
     * live files (restore remains unavailable until re-applied). */
    return !!(srv.backupMissing === true && srv.backupMissingChoice === 'continue');
  }

  /* ------------------------------------------------------------------ daemon status flags
   * Patch-version mismatch / safe mode / update-restore-replay lock.
   * Tolerant readers keep the UI stable while the daemon status schema settles. */
  function mismatchInfo() {
    if (!srv) return null;
    var raw = srv.patchMismatch;
    if (raw === undefined || raw === null) raw = srv.patch_mismatch;
    if (raw === undefined || raw === null) raw = srv.versionMismatch;
    if (!raw) return null;
    if (typeof raw === 'object') return raw;
    return { active: !!raw };
  }
  function patchMismatchActive() {
    if (!srv) return false;
    if (srv.patchMismatch !== undefined) return srv.patchMismatch === true;
    var m = mismatchInfo();
    return !!m;
  }
  function safeModeActive() {
    if (srv && (srv.safeMode === true || (srv.patchSafeMode === true && srv.patchMismatch === true))) return true;
    return !!(ui.mismatchDeferred && patchMismatchActive() && !(srv && srv.patchSafeMode));
  }
  function mismatchDialogPending() {
    if (!srv) return false;
    if (ui.mismatchBusy || ui.mismatchNoticePending) return false;
    if (ui.mismatchDeferred || ui.mismatchRestored) return false;
    if (srv.showPatchMismatchDialog !== undefined) return srv.showPatchMismatchDialog === true;
    return patchMismatchActive() && !safeModeActive() && !srv.patchMismatchHandled;
  }
  /* Backup-missing dialog / degraded mode (0.6.7).
   * showBackupMissingDialog → block until the user picks 否 (safe/read-only) or
   * 是 (continue: writes enabled, restore stays disabled). The choice persists
   * in state.json (backupMissingChoice), so the dialog never re-shows once set. */
  function backupMissingActive() { return !!(srv && srv.backupMissing === true); }
  function backupMissingChoice() {
    var c = srv ? srv.backupMissingChoice : null;
    return (c === 'safe' || c === 'continue') ? c : null;
  }
  function syncBackupMissingModal() {
    if (!el || !el.backupMissingBackdrop) return;
    var show = !!(srv && srv.showBackupMissingDialog === true) || !!ui.backupChoiceBusy;
    if (srv && srv.umeInstalled === false) show = false;
    el.backupMissingBackdrop.classList.toggle('show', show);
    if (el.backupMissingNo) el.backupMissingNo.disabled = !!ui.backupChoiceBusy;
    if (el.backupMissingYes) el.backupMissingYes.disabled = !!ui.backupChoiceBusy;
    if (el.backupMissingNeverBtn) el.backupMissingNeverBtn.setAttribute('aria-checked', String(!!ui.backupNeverShow));
  }
  function answerBackupMissing(choice) {
    if (ui.backupChoiceBusy) return;
    ui.backupChoiceBusy = true;
    render();
    act('backup_missing_choice', { choice: choice, suppress: !!ui.backupNeverShow }, function (err, data) {
      ui.backupChoiceBusy = false;
      if (disposed) return;
      if (err || (data && data.ok === false)) {
        render();
        return;
      }
      render();
    });
  }
  function updateLockActive() {
    if (!srv) return false;
    if (srv.updateLocked === true || srv.updateReplayPending === true) return true;
    var phase = srv.updatePhase;
    return phase === 'restoring' || phase === 'installing' || phase === 'replay_pending';
  }
  /* Differential patch offer (0.7): the daemon decides visibility from the native
   * handshake + pristine binary hashes; the frontend only renders patchFlow.
   *   offer → downloading → ready   (download only stages in the panel dir)
   *   apply happens only through the existing applyBtn (backup_apply)
   *   no_entry → 检查更新 (patch_check) re-queries the remote index      */
  var PATCH_DOWNLOAD_STAGE_KEYS = ['patchStageDownload', 'patchStageVerifySource', 'patchStageMerge', 'patchStageVerifyResult'];
  var PATCH_APPLY_STAGE_KEYS = ['patchStageBackup', 'patchStageReplace'];
  function patchFlow() {
    if (!srv || !srv.patchFlow || typeof srv.patchFlow !== 'object') return null;
    return srv.patchFlow;
  }
  function patchKb(bytes) {
    var n = Number(bytes) || 0;
    return String(Math.max(1, Math.round(n / 1024)));
  }
  function patchIsReady() {
    var f = patchFlow();
    return !!(srv && srv.umeInstalled !== false && f && f.visible === true && f.phase === 'ready');
  }
  /* Patch-mismatch safe mode is recoverable by applying a verified staged
   * patch (server allows backup_apply in that state). backupMissing safe mode
   * stays read-only. */
  function patchMismatchRecovery() {
    return !!(srv && srv.safeModeReason === 'patchMismatch' && patchIsReady() && !updateLockActive());
  }
  var PATCH_VARIANT_LABEL_KEYS = { zymooll: 'patchVariantZymooll', minty: 'patchVariantMinty' };
  function patchVariantSuffix(flow) {
    var key = flow && PATCH_VARIANT_LABEL_KEYS[flow.variant];
    return key ? ' · ' + t(key) : '';
  }
  function setPatchStages(listKey, keys) {
    if (!el || !el.patchStages || ui.patchStageKey === listKey) return;
    ui.patchStageKey = listKey;
    el.patchStages.innerHTML = '';
    keys.forEach(function (key) {
      var li = document.createElement('li');
      li.textContent = t(key);
      el.patchStages.appendChild(li);
    });
  }
  function stopPatchPoll() {
    if (ui.patchPollTimer) { clearInterval(ui.patchPollTimer); ui.patchPollTimer = null; }
  }
  function renderPatchFlow() {
    if (!el || !el.patchArea) return;
    var flow = patchFlow();
    var installed = !!(srv && srv.umeInstalled !== false);
    var visible = !!(installed && flow && flow.visible === true);
    var phase = flow ? flow.phase : 'hidden';
    var querying = !!ui.patchQuerying;
    var applying = !!ui.patchApplying;
    var showSuccess = !!(ui.patchJustApplied && installed && !querying && !applying && (!flow || flow.visible !== true));
    var downloading = !!(visible && phase === 'downloading');
    el.patchArea.hidden = !(visible || querying || applying || showSuccess);
    var v = (flow && flow.umeVersion) || srv.umeVersion || srv.umeFrameVersion || '?';
    var backend = (flow && flow.backend) || srv.backend || '-';
    var showOffer = visible && phase === 'offer' && !querying && !applying;
    var showProgress = (downloading || applying) && !querying;
    var showReady = visible && phase === 'ready' && !querying && !applying;
    var showQuery = querying && !applying;
    var showNotice = visible && phase === 'no_entry' && !querying && !applying;
    var showLegacy = visible && phase === 'legacy' && !querying && !applying;
    var variantSuffix = patchVariantSuffix(flow);
    el.patchOffer.hidden = !showOffer;
    el.patchProgress.hidden = !showProgress;
    el.patchReady.hidden = !showReady;
    el.patchQuery.hidden = !showQuery;
    el.patchNotice.hidden = !showNotice;
    if (el.patchLegacy) el.patchLegacy.hidden = !showLegacy;
    el.patchSuccess.hidden = !showSuccess;
    if (showOffer) {
      el.patchOfferTitle.textContent = t('patchOfferTitle').replace('{v}', v);
      el.patchOfferMeta.textContent = t('patchOfferMeta').replace('{v}', v).replace('{backend}', backend) + variantSuffix;
      var err = flow && flow.error && flow.error.message ? String(flow.error.message) : '';
      el.patchOfferError.hidden = !err;
      el.patchOfferError.textContent = err ? t('patchDownloadFailed').replace('{e}', err) : '';
      var size = flow ? Number(flow.diffBytes) || 0 : 0;
      el.patchDownloadBtn.textContent = size > 0
        ? t('patchDownloadBtn').replace('{kb}', patchKb(size))
        : t('patchDownloadBtnNoSize');
      el.patchDownloadBtn.disabled = !(flow && flow.canDownload === true) || updateLockActive() || applying || querying;
    }
    if (showProgress) {
      var step = 0;
      var pct = 0;
      var list = PATCH_DOWNLOAD_STAGE_KEYS;
      if (applying) {
        list = PATCH_APPLY_STAGE_KEYS;
        el.patchProgressTitle.textContent = t('patchApplyingTitle');
        el.patchProgressSub.textContent = t('patchApplyingSub');
        setPatchStages('apply', PATCH_APPLY_STAGE_KEYS);
        step = 0;
        pct = 0;
      } else {
        setPatchStages('download', PATCH_DOWNLOAD_STAGE_KEYS);
        el.patchProgressTitle.textContent = t('patchDownloadingTitle');
        el.patchProgressSub.textContent = t('patchDownloadingSub');
        var prog = (flow && flow.progress) || null;
        if (prog) {
          step = Math.max(0, Math.min(list.length, Number(prog.step) || 0));
          pct = Math.max(0, Math.min(100, Number(prog.pct) || 0));
        }
      }
      el.patchPct.textContent = pct + '%';
      el.patchBar.style.width = pct + '%';
      Array.prototype.slice.call(el.patchStages.children).forEach(function (li, i) {
        li.classList.toggle('done', i < step);
        li.classList.toggle('active', i === step && step < list.length);
      });
    }
    if (showReady) {
      el.patchReadyTitle.textContent = t('patchReadyTitle');
      el.patchReadyMeta.textContent = t('patchReadyMeta').replace('{v}', v).replace('{backend}', backend) + variantSuffix;
    }
    if (showQuery) {
      el.patchQueryText.textContent = ui.patchRechecking ? t('patchRechecking') : t('patchQuerying');
    }
    if (showNotice) {
      el.patchNoticeText.textContent = t('patchNoticeText').replace('{v}', v);
      el.patchRecheckBtn.textContent = t('patchRecheck');
      el.patchRecheckBtn.disabled = querying || applying;
      var offline = !!(flow && flow.remoteCheckedAt && flow.remoteOk === false);
      el.patchRemoteNote.hidden = !offline;
      el.patchRemoteNote.textContent = offline ? t('patchRecheckOffline') : '';
    }
    if (showLegacy && el.patchLegacy) {
      if (el.patchLegacyTitle) el.patchLegacyTitle.textContent = t('patchLegacyTitle');
      if (el.patchLegacyText) el.patchLegacyText.textContent = t('patchLegacyText').replace('{v}', v);
    }
    if (showSuccess) {
      el.patchSuccessTitle.textContent = t('patchSuccessTitle');
      el.patchSuccessMeta.textContent = t('patchSuccessMeta').replace('{v}', v).replace('{backend}', backend) + variantSuffix;
      el.patchSuccessRestart.textContent = t('patchSuccessRestart');
    }
    if (downloading && !ui.patchPollTimer) {
      ui.patchPollTimer = setInterval(function () {
        var f = patchFlow();
        if (disposed || !f || !f.visible || f.phase !== 'downloading') { stopPatchPoll(); return; }
        refresh();
      }, 250);
    } else if (!downloading && ui.patchPollTimer && !applying) {
      stopPatchPoll();
    }
  }
  function rendered(node) {
    if (!node) return false;
    var r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }
  function classList(node) {
    return String((node && node.className) || '').split(/\s+/).filter(Boolean);
  }
  function rememberHiddenWrapper(node) {
    if (!node) return;
    for (var i = 0; i < hiddenWrappers.length; i++) if (hiddenWrappers[i].el === node) return;
    hiddenWrappers.push({ el: node, prev: node.style.display });
  }
  function restoreStockWrappers() {
    var list = hiddenWrappers;
    hiddenWrappers = [];
    list.forEach(function (rec) {
      try { if (rec.el && rec.el.style) rec.el.style.display = rec.prev; } catch (e) {}
    });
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

  /* ------------------------------------------------------------------ patch version mismatch / safe mode */
  var MISMATCH_RESTORE_ACTION = 'restore';
  var MISMATCH_DEFER_ACTION = 'patch_mismatch_defer';

  function clearMismatchTimers() {
    if (ui.mismatchTimers && ui.mismatchTimers.length) {
      ui.mismatchTimers.forEach(function (id) { clearTimeout(id); });
    }
    ui.mismatchTimers = [];
  }
  function setMismatchView(view) {
    if (!el || !el.mismatchMain) return;
    el.mismatchMain.hidden = view !== 'main';
    el.mismatchProgress.hidden = view !== 'progress';
    el.mismatchDone.hidden = view !== 'done';
  }
  function syncMismatchModal() {
    if (!el || !el.mismatchBackdrop) return;
    if (!patchMismatchActive()) {
      ui.mismatchRestored = false;
      ui.mismatchDeferred = false;
    } else if (srv) {
      if (srv.patchSafeMode === true) ui.mismatchDeferred = false;
      if (srv.patchMismatchHandled === true) ui.mismatchRestored = false;
    }
    if (ui.mismatchBusy || ui.mismatchNoticePending) {
      el.mismatchBackdrop.classList.add('show');
      return;
    }
    if (mismatchDialogPending()) {
      if (!el.mismatchBackdrop.classList.contains('show')) setMismatchView('main');
      el.mismatchBackdrop.classList.add('show');
    } else {
      el.mismatchBackdrop.classList.remove('show');
    }
  }
  function deferMismatch() {
    if (ui.mismatchBusy) return;
    ui.mismatchDeferred = true;
    setMismatchView('main');
    render();
    request('POST', '/api/action', { action: MISMATCH_DEFER_ACTION }, function (err, data) {
      if (disposed) return;
      if (err || (data && data.ok === false)) {
        ui.mismatchDeferred = false;
        if (el) toast((data && data.error) || t('netError'));
        render();
      } else {
        refresh();
      }
    });
  }
  function startMismatchRestore() {
    if (ui.mismatchBusy) return;
    clearMismatchTimers();
    ui.mismatchRestoreWarning = '';
    syncMismatchWarning();
    ui.mismatchBusy = true;
    setMismatchView('progress');
    if (el.mismatchBar) {
      el.mismatchBar.classList.remove('done');
      el.mismatchBar.setAttribute('aria-valuenow', '0');
    }
    if (el.mismatchBarFill) el.mismatchBarFill.style.width = '0%';
    var responded = null, minDone = false, finished = false;
    function setPct(v) {
      if (!el || !el.mismatchBarFill) return;
      el.mismatchBarFill.style.width = v + '%';
      if (el.mismatchBar) el.mismatchBar.setAttribute('aria-valuenow', String(v));
    }
    function finish() {
      if (finished || !responded || !minDone) return;
      finished = true;
      ui.mismatchBusy = false;
      if (responded.ok) {
        ui.mismatchRestored = true;
        ui.mismatchNoticePending = true;
        ui.mismatchRestoreWarning = (responded.data && responded.data.warning) ? String(responded.data.warning) : '';
        syncMismatchWarning();
        if (el.mismatchBar) el.mismatchBar.classList.add('done');
        setMismatchView('done');
        el.mismatchBackdrop.classList.add('show');
        render();
        refresh();
      } else {
        setMismatchView('main');
        if (el) toast(t('mismatchRestoreFailed'));
        render();
      }
    }
    ui.mismatchTimers.push(setTimeout(function () { setPct(10); }, 30));
    ui.mismatchTimers.push(setTimeout(function () { setPct(44); }, 300));
    ui.mismatchTimers.push(setTimeout(function () { setPct(76); }, 650));
    ui.mismatchTimers.push(setTimeout(function () { setPct(100); }, 950));
    ui.mismatchTimers.push(setTimeout(function () { minDone = true; finish(); }, 1000));
    request('POST', '/api/action', { action: MISMATCH_RESTORE_ACTION }, function (err, data) {
      responded = { ok: !err && !!data && data.ok !== false, err: err, data: data };
      finish();
    });
  }
  function dismissMismatchNotice() {
    ui.mismatchNoticePending = false;
    ui.mismatchRestoreWarning = '';
    syncMismatchWarning();
    clearMismatchTimers();
    if (el && el.mismatchBackdrop) el.mismatchBackdrop.classList.remove('show');
    render();
  }
  var RESTORE_UPGRADE_WARNING_MARK = 'UmeFrame was updated';
  var RESTORE_BINARY_WARNING_MARK = 'UmeFrame binaries were updated';
  function mismatchWarningText(raw) {
    var text = String(raw || '').trim();
    if (!text) return '';
    if (text.indexOf(RESTORE_UPGRADE_WARNING_MARK) !== -1) return t('mismatchRestoreWarning');
    if (text.indexOf(RESTORE_BINARY_WARNING_MARK) !== -1) return t('mismatchRestoreBinaryWarning');
    return t('restoreWarningPrefix').replace('{w}', text);
  }
  function restoreToastText(raw) {
    var text = String(raw || '').trim();
    if (!text) return t('restoreDone');
    if (text.indexOf(RESTORE_UPGRADE_WARNING_MARK) !== -1) return t('mismatchRestoreWarning');
    if (text.indexOf(RESTORE_BINARY_WARNING_MARK) !== -1) return t('mismatchRestoreBinaryWarning');
    return text;
  }
  function syncMismatchWarning() {
    if (!el || !el.mismatchRestoreWarning) return;
    var text = mismatchWarningText(ui.mismatchRestoreWarning);
    el.mismatchRestoreWarning.textContent = text;
    el.mismatchRestoreWarning.hidden = !text;
  }

  /* ------------------------------------------------------------------ diagnostics export */
  var DIAG_DOWNLOAD_URL = 'http://127.0.0.1:17872/api/diagnostics';
  function formatBytes(n) {
    var v = Number(n);
    if (!isFinite(v) || v < 0) return '';
    if (v < 1024) return v + ' B';
    if (v < 1024 * 1024) return (v / 1024).toFixed(1) + ' KiB (' + v + ' B)';
    return (v / (1024 * 1024)).toFixed(2) + ' MiB (' + v + ' B)';
  }
  function diagFields(data) {
    var src = data && typeof data === 'object' ? data : {};
    if (src.result && typeof src.result === 'object') src = src.result;
    if (src.diagnostics && typeof src.diagnostics === 'object') src = src.diagnostics;
    var archive = src.archive;
    var path = src.path || src.archivePath || src.filePath || src.file ||
      (typeof archive === 'string' ? archive : (archive && (archive.path || archive.file))) || '';
    var bytes = src.bytes;
    if (bytes === undefined) bytes = src.size;
    if (bytes === undefined && archive && typeof archive === 'object') {
      bytes = archive.bytes !== undefined ? archive.bytes : archive.size;
    }
    var warning = src.warning || src.warnings || (archive && archive.warning) || '';
    if (Array.isArray(warning)) warning = warning.join('; ');
    var downloadUrl = src.downloadUrl || src.download_url || '';
    var downloadPath = src.downloadPath || src.download_path || '';
    if (!downloadUrl && downloadPath) {
      downloadUrl = /^https?:/i.test(downloadPath) ? downloadPath : (API + (downloadPath.charAt(0) === '/' ? downloadPath : '/' + downloadPath));
    }
    return {
      path: String(path || ''),
      bytes: bytes === undefined || bytes === null ? null : Number(bytes),
      warning: String(warning || ''),
      downloadUrl: String(downloadUrl || '')
    };
  }
  function renderDiagResult(info) {
    if (!el || !el.diagBox) return;
    el.diagBox.hidden = false;
    if (el.diagWarning) {
      el.diagWarning.hidden = !info.warning;
      el.diagWarning.textContent = info.warning || '';
    }
    el.diagSize.textContent = formatBytes(info.bytes);
    el.diagPath.textContent = info.path || '-';
    if (el.diagMorePath) el.diagMorePath.textContent = info.path || '-';
    el.diagCmd.textContent = info.path ? ('scp steamos@<Frame-IP>:' + info.path + ' .') : '';
    if (el.diagDownload) el.diagDownload.setAttribute('href', info.downloadUrl || DIAG_DOWNLOAD_URL);
    if (el.diagSaved) el.diagSaved.hidden = false;
    if (el.diagMore) el.diagMore.hidden = false;
    if (el.diagMore) el.diagMore.open = false;
    if (el.diagDownload) el.diagDownload.hidden = false;
    ui.diagCopied = false;
    ui.diagPathCopied = false;
    if (el.diagCopyBtn) el.diagCopyBtn.textContent = t('exportDiagCopyCmd');
    if (el.diagCopyPathBtn) el.diagCopyPathBtn.textContent = t('exportDiagCopyPath');
  }
  function exportDiagnostics() {
    if (ui.diagBusy || !el) return;
    ui.diagBusy = true;
    if (el.diagBox) el.diagBox.hidden = true;
    render();
    request('POST', '/api/action', { action: 'export_diagnostics' }, function (err, data) {
      ui.diagBusy = false;
      if (disposed) return;
      if (err || !data || data.ok === false) {
        var msg = (data && data.error) || t('exportDiagFailed');
        if (el.diagBox) el.diagBox.hidden = false;
        if (el.diagWarning) { el.diagWarning.hidden = false; el.diagWarning.textContent = msg; }
        if (el.diagSize) el.diagSize.textContent = '';
        if (el.diagPath) el.diagPath.textContent = '-';
        if (el.diagMorePath) el.diagMorePath.textContent = '-';
        if (el.diagCmd) el.diagCmd.textContent = '';
        if (el.diagSaved) el.diagSaved.hidden = true;
        if (el.diagMore) el.diagMore.hidden = true;
        if (el.diagDownload) el.diagDownload.hidden = true;
        toast(t('exportDiagFailed'));
        render();
        return;
      }
      renderDiagResult(diagFields(data));
      render();
    });
  }
  function fallbackCopyText(text) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      (document.body || document.documentElement).appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      if (ta.parentNode) ta.parentNode.removeChild(ta);
      return ok;
    } catch (e) { return false; }
  }
  function copyDiagCommand() {
    if (!el || !el.diagCmd) return;
    var text = el.diagCmd.textContent || '';
    if (!text) return;
    function done() {
      ui.diagCopied = true;
      if (el.diagCopyBtn) el.diagCopyBtn.textContent = t('exportDiagCopied');
      if (ui.diagTimer) clearTimeout(ui.diagTimer);
      ui.diagTimer = setTimeout(function () {
        ui.diagCopied = false;
        if (el && el.diagCopyBtn) el.diagCopyBtn.textContent = t('exportDiagCopyCmd');
      }, 1600);
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, function () {
          if (fallbackCopyText(text)) done();
        });
        return;
      }
    } catch (e) {}
    if (fallbackCopyText(text)) done();
  }
  function copyDiagPath() {
    if (!el || !el.diagPath) return;
    var text = el.diagPath.textContent || '';
    if (!text || text === '-') return;
    function done() {
      ui.diagPathCopied = true;
      if (el.diagCopyPathBtn) el.diagCopyPathBtn.textContent = t('exportDiagCopied');
      if (ui.diagPathTimer) clearTimeout(ui.diagPathTimer);
      ui.diagPathTimer = setTimeout(function () {
        ui.diagPathCopied = false;
        if (el && el.diagCopyPathBtn) el.diagCopyPathBtn.textContent = t('exportDiagCopyPath');
      }, 1600);
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, function () {
          if (fallbackCopyText(text)) done();
        });
        return;
      }
    } catch (e) {}
    if (fallbackCopyText(text)) done();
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
    el.uninstallProgress.classList.toggle('done', !failed && !!p.done);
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
    el.uninstallProgress.classList.remove('show', 'error', 'done');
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
    /* Keep the overlay on screen showing the completed state: the daemon holds
     * "done" for ~1.1s before it tears the injected tab down. */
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
    var safe = safeModeActive();
    var lock = updateLockActive();
    var bm = srv.backupMissing === true;
    var bmChoice = backupMissingChoice();
    var bmContinue = bm && bmChoice === 'continue' && installed;
    el.gearBtn.classList.toggle('needs-backup', safe);
    /* Main-page yellow bar only for patch-mismatch safe mode; backup-missing hints live in Settings. */
    if (el.safeBar) el.safeBar.classList.toggle('show', safe && srv.safeModeReason !== 'backupMissing');
    if (el.safeBarText) el.safeBarText.textContent = t('safeModeBanner');
    if (el.backupMissingBar) {
      var showBmBar = installed && bm && !lock;
      el.backupMissingBar.classList.toggle('show', showBmBar);
      if (el.backupMissingBarText) el.backupMissingBarText.textContent = bmContinue ? t('backupMissingBannerContinue') : t('backupMissingBannerSafe');
    }
    if (el.updateLockHint) el.updateLockHint.classList.toggle('show', lock);
    /* "UmeFrame not detected" red banner (created once, shown above the title block) */
    var noUme = shadow.getElementById('noUmeWarning');
    if (!noUme) {
      noUme = document.createElement('div');
      noUme.id = 'noUmeWarning';
      noUme.className = 'ume-missing-banner';
      noUme.style.display = 'none';
      if (el.noBackupWarning.parentNode) el.noBackupWarning.parentNode.insertBefore(noUme, el.noBackupWarning);
    }
    noUme.style.display = installed ? 'none' : '';
    noUme.textContent = installed ? '' : t('umeNotFoundBanner');
    var patchReady = patchIsReady();
    var patchRecovery = patchMismatchRecovery();
    el.applyBtn.disabled = !installed || (safe && !patchRecovery) || lock || !!ui.patchApplying;
    el.applyBtn.classList.toggle('needs-backup', (!srv.modifiedApplied && !patchRecovery) || (patchReady && (!safe || patchRecovery) && !lock));
    el.noBackupWarning.classList.toggle('hidden', !!srv.backupExists || !installed || bm);
    el.masterSwitch.disabled = !can || hz90 || safe || lock;
    el.masterSwitch.classList.toggle('on', !!srv.master);
    el.masterSwitch.setAttribute('aria-checked', String(!!srv.master));

    var perHand = !!srv.perHand;
    el.permLeft.disabled = !can || !perHand || hz90 || safe || lock;
    el.permRight.disabled = !can || !perHand || hz90 || safe || lock;
    el.permLeft.classList.toggle('on', !!srv.permanentOffLeft);
    el.permRight.classList.toggle('on', !!srv.permanentOffRight);
    el.permLeft.setAttribute('aria-checked', String(!!srv.permanentOffLeft));
    el.permRight.setAttribute('aria-checked', String(!!srv.permanentOffRight));

    el.permOnLeft.classList.toggle('on', !!srv.permanentEnableLeft);
    el.permOnRight.classList.toggle('on', !!srv.permanentEnableRight);
    el.permOnLeft.classList.toggle('armed', ui.armedEnableSide === 'left');
    el.permOnRight.classList.toggle('armed', ui.armedEnableSide === 'right');
    el.permOnLeft.disabled = !can || !perHand || !srv.master || hz90 || streamSusp || safe || lock;
    el.permOnRight.disabled = !can || !perHand || !srv.master || hz90 || streamSusp || safe || lock;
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
      var blocked = !can || !srv.master || shielding || hz90 || streamSusp || safe || lock ||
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
    el.languageSyncBtn.disabled = !can || srv.lang === srv.umeLang || !!srv.syncingLang || safe || lock;
    el.languageSyncBtn.classList.toggle('ready', can && srv.lang !== srv.umeLang && !srv.syncingLang);
    el.applyBtn.style.display = (!srv.modifiedApplied || bmContinue || patchReady) ? '' : 'none';
    if (el.baselineNote) el.baselineNote.classList.toggle('show', bmContinue);
    el.backupWarning.classList.toggle('hidden', !!srv.modifiedApplied);
    el.restoreBtn.disabled = !can || lock || bm;
    el.restoreBtn.title = bm ? t('backupMissingRestoreTitle') : '';
    el.updateBtn.disabled = !can;
    el.uninstallBtn.disabled = ui.uninstallRunning || lock || (!srv.backupExists && !bm && installed);
    el.cooldownRange.disabled = !can || hz90 || safe || lock;
    el.cooldownInput.disabled = !can || hz90 || safe || lock;
    if (el.cooldownUp) el.cooldownUp.disabled = !can || hz90 || safe || lock;
    if (el.cooldownDown) el.cooldownDown.disabled = !can || hz90 || safe || lock;
    el.protectionSwitch.disabled = !can || safe || lock;
    if (el.findBoostSwitch) {
      el.findBoostSwitch.disabled = !can || safe || lock;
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
    if (el.updateChannelBtn) el.updateChannelBtn.disabled = !installed || lock;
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
    if (el.exportDiagBtn) {
      el.exportDiagBtn.disabled = !!ui.diagBusy;
      el.exportDiagBtn.textContent = ui.diagBusy ? t('exportLogsBusy') : t('exportLogs');
    }
    if (el.diagCopyBtn) el.diagCopyBtn.textContent = ui.diagCopied ? t('exportDiagCopied') : t('exportDiagCopyCmd');
    if (el.diagCopyPathBtn) el.diagCopyPathBtn.textContent = ui.diagPathCopied ? t('exportDiagCopied') : t('exportDiagCopyPath');
    syncMismatchWarning();
    syncBackupMissingModal();
    renderPatchFlow();

    if (active && shielding && !ui.tickTimer) ui.tickTimer = setInterval(onTick, 100);
    else if ((!shielding || !active) && ui.tickTimer) stopTick();
    syncMismatchModal();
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
    if (safeModeActive() || updateLockActive()) return true;
    if (!requireApplied()) return true;
    if (srv && srv.umeframeHz === 90) return true;
    if (srv && srv.streaming) return true;
    if (!srv.master) { toast(t('masterOffToast')); return true; }
    if (side === 'left' && srv.permanentOffLeft) { toast(t('sideDisabled')); return true; }
    if (side === 'right' && srv.permanentOffRight) { toast(t('sideDisabled')); return true; }
    if (side === 'both' && (srv.permanentOffLeft || srv.permanentOffRight)) { toast(t('sideDisabled')); return true; }
    if (side !== 'both' && !srv.perHand) return true;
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
      '.safe-bar{margin:0 26px 8px;font-size:14px;padding:10px 12px}' +
      '.lock-hint{margin:0 26px 8px;font-size:13px}' +
      '.scroll{padding:8px 26px 96px}' +
      '.row-label{font-size:20px}' +
      '.section{font-size:20px;margin:20px 0 8px}' +
      '.force-btn{font-size:20px;min-height:56px}' +
      '.force-row-second{margin-top:18px}' +
      '.note{font-size:14px}' +
      '.no-backup-warning{font-size:14px}' +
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
      safeBar: $('safeBar'), safeBarText: $('safeBarText'), backupMissingBar: $('backupMissingBar'), backupMissingBarText: $('backupMissingBarText'), updateLockHint: $('updateLockHint'),
      backupMissingBackdrop: $('backupMissingBackdrop'), backupMissingNo: $('backupMissingNo'), backupMissingYes: $('backupMissingYes'), backupMissingNeverBtn: $('backupMissingNeverBtn'),
      baselineNote: $('baselineNote'),
      patchArea: $('patchArea'), patchOffer: $('patchOffer'), patchOfferTitle: $('patchOfferTitle'), patchOfferMeta: $('patchOfferMeta'),
      patchOfferError: $('patchOfferError'), patchDownloadBtn: $('patchDownloadBtn'),
      patchProgress: $('patchProgress'), patchProgressTitle: $('patchProgressTitle'), patchProgressSub: $('patchProgressSub'),
      patchPct: $('patchPct'), patchBar: $('patchBar'), patchStages: $('patchStages'),
      patchReady: $('patchReady'), patchReadyTitle: $('patchReadyTitle'), patchReadyMeta: $('patchReadyMeta'),
      patchQuery: $('patchQuery'), patchQueryText: $('patchQueryText'),
      patchNotice: $('patchNotice'), patchNoticeText: $('patchNoticeText'), patchRemoteNote: $('patchRemoteNote'), patchRecheckBtn: $('patchRecheckBtn'),
      patchLegacy: $('patchLegacy'), patchLegacyTitle: $('patchLegacyTitle'), patchLegacyText: $('patchLegacyText'),
      patchSuccess: $('patchSuccess'), patchSuccessTitle: $('patchSuccessTitle'), patchSuccessMeta: $('patchSuccessMeta'), patchSuccessRestart: $('patchSuccessRestart'),
      mismatchBackdrop: $('mismatchBackdrop'), mismatchMain: $('mismatchMain'), mismatchProgress: $('mismatchProgress'), mismatchDone: $('mismatchDone'),
      mismatchRestoreBtn: $('mismatchRestoreBtn'), mismatchDeferBtn: $('mismatchDeferBtn'), mismatchDoneBtn: $('mismatchDoneBtn'),
      mismatchBar: $('mismatchBar'), mismatchBarFill: $('mismatchBarFill'), mismatchRestoreWarning: $('mismatchRestoreWarning'),
      exportDiagBtn: $('exportDiagBtn'), diagBox: $('diagBox'), diagWarning: $('diagWarning'), diagSize: $('diagSize'),
      diagSaved: $('diagSaved'), diagPath: $('diagPath'), diagMorePath: $('diagMorePath'), diagCmd: $('diagCmd'),
      diagDownload: $('diagDownload'), diagMore: $('diagMore'), diagCopyBtn: $('diagCopyBtn'), diagCopyPathBtn: $('diagCopyPathBtn'),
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
      if (safeModeActive() || updateLockActive()) return;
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
      if (safeModeActive() || updateLockActive()) return;
      if (srv && srv.umeframeHz === 90) return;
      if (!requireApplied()) return;
      if (!srv.perHand) return;
      resetArmed(); ui.bothPresses = 0;
      act('set_perm_off', { side: side, on: side === 'left' ? !srv.permanentOffLeft : !srv.permanentOffRight });
    }
    el.permLeft.addEventListener('click', function () { togglePermanentOff('left'); });
    el.permRight.addEventListener('click', function () { togglePermanentOff('right'); });

    function togglePermanentEnable(side) {
      if (safeModeActive() || updateLockActive()) return;
      if (srv && srv.umeframeHz === 90) return;
      if (srv && srv.streaming) return;
      if (!requireApplied()) return;
      if (!srv.perHand) return;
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
      if (safeModeActive() || updateLockActive()) return;
      if (remaining() <= 0 || !srv || !srv.force) return;
      act('cancel_force', {});
    });
    el.permOnRight.addEventListener('click', function () { togglePermanentEnable('right'); });

    el.gearBtn.addEventListener('click', function () { ui.patchJustApplied = false; el.settingsBackdrop.classList.add('show'); refresh(); });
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
      if (safeModeActive() || updateLockActive()) return;
      if (!requireApplied()) return;
      if (srv.lang === srv.umeLang) return;
      resetArmed();
      act('lang_sync');
    });

    el.applyBtn.addEventListener('click', function () {
      if (updateLockActive()) return;
      var patchRecovery = patchMismatchRecovery();
      if (safeModeActive() && !patchRecovery) return;
      if (srv && srv.umeInstalled === false) { toast(t('umeNotInstalledToast')); return; }
      var bmReapply = !!(srv && srv.backupMissing === true && srv.backupMissingChoice === 'continue');
      var patchReady = patchIsReady() && !updateLockActive() && (!safeModeActive() || patchRecovery);
      if (!srv || (srv.modifiedApplied && !bmReapply && !patchReady)) return;
      if (ui.patchApplying) return;
      ui.patchJustApplied = false;
      ui.patchApplying = patchReady;
      render();
      act('backup_apply', null, function (err, data) {
        ui.patchApplying = false;
        if (data && data.ok) {
          var nowHidden = !!(patchReady && data.state && data.state.patchFlow && data.state.patchFlow.visible !== true);
          if (nowHidden) {
            ui.patchJustApplied = true;
            toast(t('patchSuccessTitle'));
          } else {
            toast(data.hadBackup ? t('applyBackupOverwrite') : t('applyBackupDone'));
          }
        } else if (patchReady) {
          if (data && data.error) toast(t('patchApplyFailed').replace('{e}', String(data.error)));
          else if (err) toast(t('netError'));
        }
        render();
      });
    });

    if (el.patchDownloadBtn) el.patchDownloadBtn.addEventListener('click', function () {
      var flow = patchFlow();
      if (!flow || flow.visible !== true || flow.phase !== 'offer' || ui.patchApplying || ui.patchQuerying) return;
      act('patch_download', null, function (err, data) {
        if (disposed) return;
        if (err || (data && data.ok === false)) { render(); return; }
        render();
      });
      render();
    });
    if (el.patchRecheckBtn) el.patchRecheckBtn.addEventListener('click', function () {
      if (ui.patchQuerying || ui.patchApplying) return;
      ui.patchQuerying = true;
      ui.patchRechecking = true;
      render();
      act('patch_check', null, function (err, data) {
        if (disposed) return;
        ui.patchQuerying = false;
        var flow = data && data.state && data.state.patchFlow;
        if (data && data.ok && flow && flow.visible === true) {
          if (flow.phase === 'offer') toast(t('patchRecheckFound'));
          else if (flow.phase === 'no_entry') {
            if (flow.remoteCheckedAt && flow.remoteOk === false) toast(t('patchRecheckOffline'));
            else toast(t('patchRecheckStill').replace('{v}', flow.umeVersion || (srv && srv.umeVersion) || '?'));
          }
        }
        ui.patchRechecking = false;
        render();
      });
      render();
    });

    el.restoreBtn.addEventListener('click', function () {
      if (updateLockActive()) return;
      if (!srv || !srv.modifiedApplied) return;
      if (srv.backupMissing === true) return;
      el.restoreBackdrop.classList.add('show');
    });
    el.restoreClose.addEventListener('click', function () { el.restoreBackdrop.classList.remove('show'); });
    el.restoreCancel.addEventListener('click', function () { el.restoreBackdrop.classList.remove('show'); });
    el.restoreBackdrop.addEventListener('click', function (e) { if (e.target === el.restoreBackdrop) el.restoreBackdrop.classList.remove('show'); });
    el.restoreConfirm.addEventListener('click', function () {
      if (updateLockActive()) return;
      el.restoreBackdrop.classList.remove('show');
      act('restore', null, function (err, data) {
        if (!err && data && data.ok) toast(restoreToastText(data.warning));
        else if (!err) toast(t('restoreFailed'));
      });
    });

    if (el.updateChannelBtn) el.updateChannelBtn.addEventListener('click', function (e) {
      if (updateLockActive()) return;
      e.preventDefault(); e.stopPropagation();
      toggleDD(el.updateChannelDD, el.updateChannelBtn);
    });
    if (el.updateChannelList) el.updateChannelList.addEventListener('click', function (e) {
      if (updateLockActive()) return;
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
      if (!srv || ui.uninstallRunning || updateLockActive()) return;
      if (!srv.backupExists && !srv.backupMissing && srv.umeInstalled !== false) return;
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
      if (ui.uninstallRunning || updateLockActive()) return;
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
      if (safeModeActive() || updateLockActive()) return;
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
      if (safeModeActive() || updateLockActive()) return;
      if (srv && srv.umeframeHz === 90) return;
      var v = Math.max(0, Math.min(10, Number(e.target.value) || 0));
      act('set_cooldown', { sec: v });
    });
    el.cooldownInput.addEventListener('change', function (e) {
      if (safeModeActive() || updateLockActive()) { render(); return; }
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
      if (!srv || !canModify() || safeModeActive() || updateLockActive()) return;
      act('set_find_boost', { on: srv.findBoost !== true });
    });
    el.protectionSwitch.addEventListener('click', function () {
      if (!srv || !canModify() || safeModeActive() || updateLockActive()) return;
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
      if (updateLockActive()) return;
      closeResidual();
      act('restore_residual', null, function (err, data) {
        if (!err && data && data.ok) {
          toast(restoreToastText(data.warning));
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
    if (el.mismatchRestoreBtn) el.mismatchRestoreBtn.addEventListener('click', startMismatchRestore);
    if (el.mismatchDeferBtn) el.mismatchDeferBtn.addEventListener('click', deferMismatch);
    if (el.mismatchDoneBtn) el.mismatchDoneBtn.addEventListener('click', dismissMismatchNotice);
    if (el.backupMissingNo) el.backupMissingNo.addEventListener('click', function () { answerBackupMissing('safe'); });
    if (el.backupMissingYes) el.backupMissingYes.addEventListener('click', function () { answerBackupMissing('continue'); });
    if (el.backupMissingNeverBtn) el.backupMissingNeverBtn.addEventListener('click', function () {
      ui.backupNeverShow = !ui.backupNeverShow;
      syncBackupMissingModal();
    });
    if (el.exportDiagBtn) el.exportDiagBtn.addEventListener('click', exportDiagnostics);
    if (el.diagCopyBtn) el.diagCopyBtn.addEventListener('click', copyDiagCommand);
    if (el.diagCopyPathBtn) el.diagCopyPathBtn.addEventListener('click', copyDiagPath);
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
      var mismatchPending = mismatchDialogPending();
      if (mismatchPending) { syncMismatchModal(); }
      else if (srv.residual) { el.residualBackdrop.classList.add('show'); }
      else if (srv.damaged) { el.damagedBackdrop.classList.add('show'); }
      else if (!versionOk && !srv.ignoreVersionWarning) {
        el.ignoreVersionCheck.checked = false;
        el.versionBackdrop.classList.add('show');
        ui.firstRunPending = true;
      } else if (!srv.hasOpened && !srv.backupExists && srv.umeInstalled !== false && !srv.backupMissing) {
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

  /* Stock GamepadUI tabs and the tablist belong to React. Never write attributes, classes or
   * style onto stock tabs/tablist: visual deselection is CSS-only via a structural :has()
   * rule in a light-DOM <style>, our own DOM writes are flushed from the observer, and
   * native-tab switches are confirmed across two syncs so transient React renders cannot
   * bounce our view. */
  var LIGHT_STYLE_ID = 'fht-qam-light-style';
  var LIGHT_STYLE_CSS = '#QuickAccess-Menu [role="tablist"]:has(#' + TAB_ID + '[aria-selected="true"]) [role="tab"][aria-selected="true"]:not(#' + TAB_ID + '){opacity:.68 !important;filter:grayscale(.35) !important;}';
  var ownMutationDepth = 0;
  var observedTarget = null;
  var baselineStockSel = '';
  var pendingStockSel = '', pendingStockHits = 0, pendingStockFirstAt = 0, stockSwitchTimer = null;

  function guardOwnMutations(fn) {
    if (ownMutationDepth === 0 && observer) {
      try { var pre = observer.takeRecords(); if (pre && pre.length) scheduleSync(); } catch (e) {}
    }
    ownMutationDepth += 1;
    try { return fn(); }
    finally {
      ownMutationDepth -= 1;
      if (ownMutationDepth === 0 && observer) { try { observer.takeRecords(); } catch (e) {} }
    }
  }
  function ensureLightStyle() {
    var st = document.getElementById(LIGHT_STYLE_ID);
    if (!st) {
      st = document.createElement('style');
      st.id = LIGHT_STYLE_ID;
      st.setAttribute('data-fht-qam', 'style');
      (document.head || document.documentElement).appendChild(st);
    }
    if (st.textContent !== LIGHT_STYLE_CSS) st.textContent = LIGHT_STYLE_CSS;
  }
  function removeLightStyle() {
    var st = document.getElementById(LIGHT_STYLE_ID);
    if (st && st.parentNode) st.parentNode.removeChild(st);
  }
  function stockSelectedKey(p) {
    if (!p || !p.tablist) return '';
    var tabs = p.tablist.querySelectorAll('[role="tab"]');
    for (var i = 0; i < tabs.length; i++) {
      var tab = tabs[i];
      if (tab.id === TAB_ID) continue;
      if (tab.getAttribute('aria-selected') === 'true') {
        return tab.id || tab.getAttribute('aria-label') || ('idx:' + i);
      }
    }
    return '';
  }
  function resetStockSelectionWatch(p) {
    baselineStockSel = p ? stockSelectedKey(p) : '';
    pendingStockSel = '';
    pendingStockHits = 0;
    pendingStockFirstAt = 0;
    if (stockSwitchTimer) { clearTimeout(stockSwitchTimer); stockSwitchTimer = null; }
  }
  function stockTabStableSwitch(p) {
    var key = stockSelectedKey(p);
    if (!key || key === baselineStockSel) {
      pendingStockSel = ''; pendingStockHits = 0; pendingStockFirstAt = 0;
      return false;
    }
    var t = Date.now();
    if (key !== pendingStockSel) {
      pendingStockSel = key; pendingStockHits = 1; pendingStockFirstAt = t;
      if (stockSwitchTimer) clearTimeout(stockSwitchTimer);
      stockSwitchTimer = setTimeout(function () {
        stockSwitchTimer = null;
        if (!disposed) { try { sync(); } catch (e) {} }
      }, 170);
      return false;
    }
    pendingStockHits += 1;
    if (pendingStockHits >= 2 && (t - pendingStockFirstAt) >= 140) {
      pendingStockSel = ''; pendingStockHits = 0; pendingStockFirstAt = 0;
      return true;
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
    guardOwnMutations(function () {
      ensureLightStyle();
      p.wrappers.forEach(function (w) {
        if (w === wrapperEl) return;
        if (w.style.display === 'none') return;
        rememberHiddenWrapper(w);
        w.style.display = 'none';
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
     'residualBackdrop', 'damagedBackdrop', 'versionBackdrop', 'mismatchBackdrop', 'backupMissingBackdrop'].forEach(function (k) {
      if (k === 'uninstallBackdrop' && ui.uninstallRunning) return;
      if (k === 'mismatchBackdrop' && (ui.mismatchBusy || ui.mismatchNoticePending)) return;
      if (k === 'backupMissingBackdrop' && ui.backupChoiceBusy) return;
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
    syncMismatchModal();
    syncBackupMissingModal();
  }

  function hideMine(p) {
    active = false;
    stopTick();
    closeTransientModals();
    pendingStockSel = ''; pendingStockHits = 0; pendingStockFirstAt = 0;
    if (stockSwitchTimer) { clearTimeout(stockSwitchTimer); stockSwitchTimer = null; }
    guardOwnMutations(function () {
      restoreStockWrappers();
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
    });
  }

  function activate(on) {
    if (disposed) return;
    var p = qamParts();
    if (!p) return;
    guardOwnMutations(function () {
      if (!tpl) tpl = grabTpl(p);
      if (!document.getElementById(TAB_ID) || !tabEl || !tabEl.isConnected) buildTab(p);
      if (!document.getElementById(PANEL_ID) || !wrapperEl || !wrapperEl.isConnected) buildPanel(p);
    });
    var wasActive = active;
    active = !!on;
    if (on) {
      if (!wasActive) resetStockSelectionWatch(p);
      showMine(p);
      refresh();
    } else {
      hideMine(p);
    }
  }

  /* ------------------------------------------------------------------ sync loop */
  var observer = null, scheduled = false, syncTimer = null, syncDebounce = null, syncCount = 0;
  function onResize() { try { if (active) applyScale(); } catch (e) {} }

  function onMutations(records) {
    if (ownMutationDepth) return;
    if (!records || !records.length) return;
    scheduleSync();
  }
  function ensureObserver() {
    if (disposed) return;
    var target = document.getElementById('QuickAccess-Menu') || document.body || document.documentElement;
    if (!target) return;
    if (!observer) observer = new MutationObserver(onMutations);
    if (target === observedTarget) return;
    try { observer.disconnect(); } catch (e) {}
    observedTarget = target;
    try { observer.observe(target, { childList: true, subtree: true }); } catch (e) {}
  }

  function sync() {
    if (disposed) return;
    syncCount += 1;
    ensureObserver();
    var p = qamParts();
    if (!p) {
      if (wrapperEl && !wrapperEl.isConnected) { wrapperEl = null; closeTransientModals(); }
      if (tabEl && !tabEl.isConnected) tabEl = null;
      return;
    }
    guardOwnMutations(function () {
      if (!tpl) tpl = grabTpl(p);
      if (!document.getElementById(TAB_ID) || !tabEl || !tabEl.isConnected) buildTab(p);
      if (!document.getElementById(PANEL_ID) || !wrapperEl || !wrapperEl.isConnected) buildPanel(p);
    });
    if (!active) {
      guardOwnMutations(function () {
        if (wrapperEl && wrapperEl.style.display !== 'none') wrapperEl.style.display = 'none';
      });
      return;
    }
    if (stockTabStableSwitch(p)) { /* user switched to a native tab (confirmed across two syncs) */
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
    ensureObserver();
    document.addEventListener('click', onTablistClick, true);
    window.addEventListener('resize', onResize);
    syncTimer = setInterval(function () { try { sync(); } catch (e) {} }, 1500);
  }

  function ensure() {
    if (disposed) return;
    try { sync(); } catch (e) {}
  }

  /* ------------------------------------------------------------------ heartbeat / teardown */
  /* The daemon may vanish without a CDP teardown (kill -9, crashed service,
   * uninstall that could not reach CDP). Probe /health regardless of whether
   * the panel is active and remove the injected UI after 3 consecutive misses. */
  function stopHeartbeat() {
    if (hbTimer) { clearInterval(hbTimer); hbTimer = null; }
    if (hbCtrl) { try { hbCtrl.abort(); } catch (e) {} hbCtrl = null; }
    hbInFlight = false;
    hbFails = 0;
  }

  function probeHealth() {
    if (disposed || hbInFlight) return;
    hbInFlight = true;
    var settled = false;
    var ctrl = null;
    var timer = null;
    function settle(ok) {
      if (settled) return;
      settled = true;
      if (timer) { clearTimeout(timer); timer = null; }
      hbInFlight = false;
      if (ctrl && hbCtrl === ctrl) hbCtrl = null;
      if (disposed) return;
      if (ok) { hbFails = 0; return; }
      hbFails += 1;
      if (hbFails >= HEARTBEAT_MAX_FAILS) {
        hbFails = 0;
        teardown();
      }
    }
    try {
      var opts = { method: 'GET', cache: 'no-store' };
      if (typeof AbortController !== 'undefined') {
        ctrl = new AbortController();
        hbCtrl = ctrl;
        opts.signal = ctrl.signal;
        timer = setTimeout(function () { try { ctrl.abort(); } catch (e) {} settle(false); }, HEARTBEAT_TIMEOUT_MS);
      }
      fetch(API + '/health', opts)
        .then(function (r) {
          if (!r || !r.ok) throw new Error('health ' + (r ? r.status : 'failed'));
          return r.json();
        })
        .then(function (data) { settle(!!data && data.ok !== false); })
        .catch(function () { settle(false); });
    } catch (e) {
      settle(false);
    }
  }

  function startHeartbeat() {
    if (hbTimer || disposed) return;
    hbTimer = setInterval(probeHealth, HEARTBEAT_MS);
    probeHealth();
  }

  function teardown() {
    if (tornDown) return;
    tornDown = true;
    disposed = true;
    try { stopHeartbeat(); } catch (e) {}
    try { stopTick(); } catch (e) {}
    active = false;
    if (ui.pollTimer) { clearInterval(ui.pollTimer); ui.pollTimer = null; }
    if (ui.riskTimer) { clearInterval(ui.riskTimer); ui.riskTimer = null; }
    if (ui.bootTimer) { clearTimeout(ui.bootTimer); ui.bootTimer = null; }
    if (ui.uninstallPollTimer) { clearInterval(ui.uninstallPollTimer); ui.uninstallPollTimer = null; }
    stopPatchPoll();
    ui.patchApplying = false;
    ui.patchQuerying = false;
    ui.patchRechecking = false;
    clearMismatchTimers();
    if (ui.diagTimer) { clearTimeout(ui.diagTimer); ui.diagTimer = null; }
    if (ui.diagPathTimer) { clearTimeout(ui.diagPathTimer); ui.diagPathTimer = null; }
    ui.uninstallRunning = false;
    ui.uninstallPollInFlight = false;
    ui.mismatchBusy = false;
    ui.mismatchNoticePending = false;
    ui.diagBusy = false;
    if (syncDebounce) { clearTimeout(syncDebounce); syncDebounce = null; }
    if (stockSwitchTimer) { clearTimeout(stockSwitchTimer); stockSwitchTimer = null; }
    scheduled = false;
    if (el && el.toast && el.toast._tid) { clearTimeout(el.toast._tid); el.toast._tid = null; }
    if (observer) { try { observer.disconnect(); } catch (e) {} observer = null; }
    observedTarget = null;
    ownMutationDepth = 0;
    pendingStockSel = ''; pendingStockHits = 0; pendingStockFirstAt = 0;
    if (syncTimer) { clearInterval(syncTimer); syncTimer = null; }
    try { document.removeEventListener('click', onTablistClick, true); } catch (e) {}
    try { window.removeEventListener('resize', onResize); } catch (e) {}
    if (wrapperEl && wrapperEl._fhtRO) {
      try { wrapperEl._fhtRO.disconnect(); } catch (e) {}
      wrapperEl._fhtRO = null;
    }
    restoreStockWrappers();
    removeLightStyle();
    try {
      var stale = document.querySelectorAll(
        '[id="' + PANEL_ID + '"], [id="' + TAB_ID + '"], [id="' + HOST_ID + '"], [data-fht-qam]'
      );
      for (var i = 0; i < stale.length; i++) {
        var node = stale[i];
        if (node && node.parentNode) node.parentNode.removeChild(node);
      }
    } catch (e) {}
    wrapperEl = null; tabEl = null; host = null; shadow = null; el = null; tpl = null;
    try { if (window.__fhtQam && window.__fhtQam.teardown === teardown) window.__fhtQam = null; } catch (e) {}
  }

  window.__fhtQam = {
    v: 1, version: QP_VERSION, api: API, ensure: ensure, activate: activate,
    open: function () { activate(true); },
    close: function () { activate(false); },
    debug: function () { return { active: active, hasTab: !!document.getElementById(TAB_ID), hasPanel: !!document.getElementById(PANEL_ID), tpl: tpl, scale: host && host._fhtScale || null, syncs: syncCount, hbFails: hbFails, hbInFlight: hbInFlight }; },
    teardown: teardown
  };
  startHeartbeat();
  startObserver();
  sync();
})();
