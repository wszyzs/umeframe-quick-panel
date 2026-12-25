/* Framely QuickPage bundle for umeframe-quick-panel (plain JS, no build step).
 * Runs inside the host iframe after plugin-bootstrap.js; the bridge is
 * window.__framelyBridge.request(op, params). Renders plugin info, zh-CN/en
 * toggle-semantics notice, native-menu uninstall hint, daemon health and
 * diagnostics export. Uninstall lives in Framely's native plugin menu. */
(function () {
  'use strict';

  var HEALTH_URL = 'http://127.0.0.1:17872/health';
  var ACTION_URL = 'http://127.0.0.1:17872/api/action';
  var DIAG_DOWNLOAD_URL = 'http://127.0.0.1:17872/api/diagnostics';
  var VERSION = '0.7.0-beta.1';

  function normLang(tag) {
    var v = String(tag || '').trim().toLowerCase().replace(/_/g, '-');
    if (!v) return '';
    if (v.indexOf('zh') === 0 || v === 'chinese' || v === 'cn') return 'zh';
    if (v.indexOf('en') === 0) return 'en';
    return '';
  }
  /* Default to Chinese for this user base; navigator.language is revisited once
   * Framely answers language.get (its effective language wins, e.g. zh-CN even
   * when the CEF navigator reports en-US). */
  var LANG = normLang(navigator.language) || normLang((navigator.languages || [])[0]) || 'zh';

  var T = {
    title: { zh: 'UmeFrame 快捷面板', en: 'UmeFrame Quick Panel' },
    version: { zh: '版本', en: 'Version' },
    noticeTitle: { zh: '⚠ 开关语义（请先阅读）', en: '⚠ Toggle semantics (read first)' },
    noticeBody: {
      zh: '关闭插件开关 = 从备份还原 UmeFrame，并重置所有面板设置；重新开启 = 全新初始状态，设置不会保留。',
      en: 'Turning the plugin OFF restores UmeFrame from backup and resets all panel settings; turning it ON again starts from a fresh initial state — settings are NOT preserved.'
    },
    nativeMenuHint: {
      zh: '卸载请使用 Framely 插件菜单（⋮）中的原生卸载，它会执行完整的分阶段清理并解除配置修改。',
      en: 'To uninstall, use Framely\'s native plugin menu (⋮); it runs the full staged cleanup and removes configuration changes.'
    },
    healthLabel: { zh: '守护进程状态', en: 'Daemon status' },
    healthOk: { zh: '运行中', en: 'running' },
    healthDown: { zh: '未运行', en: 'not running' },
    exportDiag: { zh: '导出诊断', en: 'Export Diagnostics' },
    exportDiagRunning: { zh: '正在打包诊断信息…', en: 'Collecting diagnostics…' },
    exportDiagDone: { zh: '诊断包已生成', en: 'Diagnostics archive ready' },
    exportDiagFailed: { zh: '导出诊断失败', en: 'Export diagnostics failed' },
    exportDiagDownload: { zh: '下载诊断包', en: 'Download Diagnostics' },
    exportDiagMore: { zh: '其他取回方式', en: 'Other ways to retrieve' },
    exportDiagPath: { zh: '归档路径', en: 'Archive path' },
    exportDiagRetrieve: { zh: '在电脑上执行以下命令取回归档：', en: 'Run this on your PC to fetch the archive:' },
    exportDiagCopyCmd: { zh: '复制命令', en: 'Copy command' },
    exportDiagCopied: { zh: '已复制', en: 'Copied' },
    exportDiagSavedTo: { zh: '已导出到：下载文件夹', en: 'Saved to: Downloads' },
    exportDiagCopyPath: { zh: '复制路径', en: 'Copy path' },
    exportDiagNote: {
      zh: '打包最近日志、状态与配置，便于排查问题；不会自动上传。',
      en: 'Package recent logs, state and config for troubleshooting. Nothing is uploaded automatically.'
    },
    exportDiagPrivacy: {
      zh: '隐私提示：诊断包包含最近日志（journal / qam.log），其中可能含有局域网 URL 等本地网络信息。不会自动上传；请仅发送给可信的维护者，并在附加到 GitHub issue 前自行检查。',
      en: 'Privacy note: the archive includes recent logs (journal / qam.log), which may contain LAN URLs or other local network details. Nothing is uploaded automatically — only share it with trusted maintainers and review it before attaching to a GitHub issue.'
    }
  };

  var root = document.getElementById('root');
  if (!root) return;

  function t(key) { return (T[key] && (T[key][LANG] || T[key].zh)) || key; }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function detectLanguage(done) {
    var bridge = window.__framelyBridge;
    var finished = false;
    function finish() { if (finished) return; finished = true; done(); }
    var timer = setTimeout(finish, 300);
    if (bridge && typeof bridge.request === 'function') {
      try {
        bridge.request('language.get', {}).then(function (res) {
          var tag = res && typeof res === 'object'
            ? (res.language || res.preference || res.lang || res.locale || '')
            : res;
          var mapped = normLang(tag);
          if (mapped) LANG = mapped;
          clearTimeout(timer);
          finish();
        }, function () {
          clearTimeout(timer);
          finish();
        });
        return;
      } catch (e) {}
    }
    clearTimeout(timer);
    finish();
  }

  function initPage() {
    var style = document.createElement('style');
    style.textContent = [
      '*{box-sizing:border-box}body{margin:0;padding:20px;background:#101820;color:#edf2fa;font:20px system-ui}',
      '.qam-title{font-size:24px;font-weight:800;margin:0 0 14px}',
      '.qam-meta{color:#acb9cf;font-size:16px;margin-bottom:18px}',
      '.qam-notice{padding:16px;border-radius:8px;background:#443b1e;color:#ffe0a3;margin-bottom:18px;line-height:1.55}',
      '.qam-notice strong{display:block;margin-bottom:6px;font-size:17px}',
      '.qam-notice .qam-notice-line{margin-top:8px}',
      '.qam-status{display:flex;align-items:center;gap:10px;margin-bottom:20px}',
      '.qam-dot{width:12px;height:12px;border-radius:50%;background:#666}',
      '.qam-dot.ok{background:#57d17a}.qam-dot.down{background:#ff5c5c}',
      '.qam-btn{padding:12px 18px;border:1px solid #52627a;border-radius:6px;background:#24333e;color:#edf2fa;font:inherit;cursor:pointer;min-height:48px}',
      '.qam-btn:disabled{opacity:.5;cursor:default}',
      '.qam-diag-note{margin:22px 0 8px;padding-top:18px;border-top:1px solid #24333e;color:#acb9cf;font-size:15px;line-height:1.55}',
      '.qam-diag-btn{width:100%;min-height:54px;background:linear-gradient(180deg,#2377c9,#195f9f);border-color:#4d94d8;color:#fff;font-size:19px;font-weight:800}',
      '.qam-diag-btn:hover:not(:disabled){filter:brightness(1.1)}',
      '.qam-diag-btn:disabled{opacity:.55;cursor:default;filter:none}',
      '.qam-report{margin-top:14px;display:none;padding:16px;border-radius:8px;background:#0d141c;border:1px solid #2a3a4d;line-height:1.55}',
      '.qam-report.visible{display:block}',
      '.qam-report-warn{margin-bottom:12px;padding:12px;border-radius:6px;background:#443b1e;color:#ffe0a3;font-size:15px;line-height:1.5;word-break:break-word}',
      '.qam-report-head{display:flex;justify-content:space-between;gap:12px;align-items:baseline;font-size:17px;font-weight:700;margin-bottom:12px;color:#edf2fa}',
      '.qam-report-size{color:#9fd2ff;font-variant-numeric:tabular-nums;flex:0 0 auto}',
      '.qam-saved{margin:0 0 12px;padding:12px;border-radius:6px;background:#101c2b;border:1px solid #2b537d}',
      '.qam-saved-line{font-size:14px;color:#9fd2ff;font-weight:700;margin-bottom:8px}',
      '.qam-saved-path{display:flex;align-items:flex-start;justify-content:space-between;gap:8px;flex-wrap:wrap}',
      '.qam-path-full{flex:1;min-width:0;margin:0;color:#eaf2ff;background:#0b1119;border:1px solid #26384e;border-radius:6px;padding:7px 9px;font-family:ui-monospace,Consolas,"Courier New",monospace;font-size:13px;line-height:1.45;white-space:pre-wrap;word-break:break-all}',
      '.qam-saved-path .qam-copy{flex:0 0 auto}',
      '.qam-download{display:flex;align-items:center;justify-content:center;min-height:52px;border-radius:8px;background:#2e7d32;border:1px solid #4caf50;color:#fff;font-weight:700;font-size:18px;text-decoration:none}',
      '.qam-report-more{margin-top:12px;border:1px solid #2a3a4d;border-radius:6px;background:#0a1017;overflow:hidden}',
      '.qam-report-more summary{cursor:pointer;padding:10px 12px;color:#9fd2ff;font-size:15px;font-weight:600}',
      '.qam-report-more-body{padding:0 12px 12px}',
      '.qam-muted{color:#acb9cf;font-size:14px;margin:4px 0}',
      '.qam-mono{display:block;margin:6px 0 10px;padding:9px 10px;border-radius:6px;background:#111c29;border:1px solid #26384e;color:#9fd2ff;font-family:ui-monospace,Consolas,"Courier New",monospace;font-size:13px;white-space:pre-wrap;word-break:break-all}',
      '.qam-copy{align-self:flex-start;padding:9px 12px;border-radius:6px;border:1px solid #52627a;background:#24333e;color:#edf2fa;font:inherit;font-size:14px;cursor:pointer}',
      '.qam-privacy{margin-top:12px;color:#acb9cf;font-size:13px;line-height:1.55}'
    ].join('\n');
    document.head.appendChild(style);

    root.appendChild(el('h1', 'qam-title', t('title')));
    root.appendChild(el('p', 'qam-meta', t('version') + ': ' + VERSION + ' · UmeFrame 1.2.0+ · ' + (LANG === 'zh' ? '无需 sudo' : 'no sudo')));

    var notice = el('div', 'qam-notice');
    notice.appendChild(el('strong', null, t('noticeTitle')));
    notice.appendChild(el('div', null, t('noticeBody')));
    var hint = el('div', 'qam-notice-line', t('nativeMenuHint'));
    notice.appendChild(hint);
    root.appendChild(notice);

    var statusRow = el('div', 'qam-status');
    var dot = el('span', 'qam-dot');
    var statusText = el('span', null, t('healthLabel') + ': …');
    statusRow.appendChild(dot);
    statusRow.appendChild(statusText);
    root.appendChild(statusRow);

    root.appendChild(el('div', 'qam-diag-note', t('exportDiagNote')));
    var exportDiagBtn = el('button', 'qam-btn qam-diag-btn', t('exportDiag'));
    root.appendChild(exportDiagBtn);
    var diagReport = el('div', 'qam-report');
    var diagWarn = el('div', 'qam-report-warn');
    diagWarn.style.display = 'none';
    diagReport.appendChild(diagWarn);
    var diagHead = el('div', 'qam-report-head');
    var diagHeadTitle = el('span', null, t('exportDiagDone'));
    var diagHeadSize = el('span', 'qam-report-size', '');
    diagHead.appendChild(diagHeadTitle);
    diagHead.appendChild(diagHeadSize);
    diagReport.appendChild(diagHead);
    var diagSaved = el('div', 'qam-saved');
    diagSaved.appendChild(el('div', 'qam-saved-line', t('exportDiagSavedTo')));
    var diagSavedRow = el('div', 'qam-saved-path');
    var diagFullPath = el('code', 'qam-path-full', '-');
    var diagCopyPath = el('button', 'qam-copy', t('exportDiagCopyPath'));
    diagSavedRow.appendChild(diagFullPath);
    diagSavedRow.appendChild(diagCopyPath);
    diagSaved.appendChild(diagSavedRow);
    diagReport.appendChild(diagSaved);
    var diagDownload = el('a', 'qam-download', t('exportDiagDownload'));
    diagDownload.href = DIAG_DOWNLOAD_URL;
    diagDownload.target = '_blank';
    diagDownload.rel = 'noopener';
    diagReport.appendChild(diagDownload);
    var diagMore = document.createElement('details');
    diagMore.className = 'qam-report-more';
    diagMore.appendChild(el('summary', null, t('exportDiagMore')));
    var diagMoreBody = el('div', 'qam-report-more-body');
    diagMoreBody.appendChild(el('div', 'qam-muted', t('exportDiagPath')));
    var diagPath = el('code', 'qam-mono', '-');
    diagMoreBody.appendChild(diagPath);
    diagMoreBody.appendChild(el('div', 'qam-muted', t('exportDiagRetrieve')));
    var diagCmd = el('code', 'qam-mono', '');
    diagMoreBody.appendChild(diagCmd);
    var diagCopy = el('button', 'qam-copy', t('exportDiagCopyCmd'));
    diagMoreBody.appendChild(diagCopy);
    diagMore.appendChild(diagMoreBody);
    diagReport.appendChild(diagMore);
    diagReport.appendChild(el('div', 'qam-privacy', t('exportDiagPrivacy')));
    root.appendChild(diagReport);

    function checkHealth() {
      fetch(HEALTH_URL, { cache: 'no-store' })
        .then(function (r) { return r.ok ? r.json() : Promise.reject(new Error('status ' + r.status)); })
        .then(function () {
          dot.className = 'qam-dot ok';
          statusText.textContent = t('healthLabel') + ': ' + t('healthOk');
        })
        .catch(function () {
          dot.className = 'qam-dot down';
          statusText.textContent = t('healthLabel') + ': ' + t('healthDown');
        });
    }

    var diagCopiedTimer = null;
    var diagPathCopiedTimer = null;
    function formatDiagBytes(n) {
      var v = Number(n);
      if (!isFinite(v) || v < 0) return '';
      if (v < 1024) return v + ' B';
      if (v < 1024 * 1024) return (v / 1024).toFixed(1) + ' KiB (' + v + ' B)';
      return (v / (1024 * 1024)).toFixed(2) + ' MiB (' + v + ' B)';
    }
    function diagFields(body) {
      var src = body && typeof body === 'object' ? body : {};
      var nests = ['result', 'diagnostics', 'diagnostic', 'export', 'report'];
      for (var i = 0; i < nests.length; i++) {
        if (src[nests[i]] && typeof src[nests[i]] === 'object') { src = src[nests[i]]; break; }
      }
      var archive = src.archive;
      var path = src.path || src.archivePath || src.archive_path || src.filePath || src.file_path || src.file ||
        (typeof archive === 'string' ? archive : (archive && (archive.path || archive.file))) || '';
      var bytes = src.bytes;
      if (bytes === undefined || bytes === null) bytes = src.size;
      if ((bytes === undefined || bytes === null) && src.length !== undefined) bytes = src.length;
      if ((bytes === undefined || bytes === null) && archive && typeof archive === 'object') {
        bytes = archive.bytes !== undefined ? archive.bytes : archive.size;
      }
      var warning = src.warning || src.warnings || (archive && typeof archive === 'object' && archive.warning) || '';
      if (Array.isArray(warning)) warning = warning.join('; ');
      var downloadUrl = src.downloadUrl || src.download_url || '';
      var downloadPath = src.downloadPath || src.download_path || '';
      if (!downloadUrl && downloadPath) {
        downloadUrl = /^https?:/i.test(downloadPath) ? downloadPath : ('http://127.0.0.1:17872' + (downloadPath.charAt(0) === '/' ? downloadPath : '/' + downloadPath));
      }
      var num = Number(bytes);
      return {
        path: String(path || ''),
        bytes: bytes === undefined || bytes === null || !isFinite(num) ? null : num,
        warning: String(warning || ''),
        downloadUrl: String(downloadUrl || '')
      };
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
    function copyWith(target, text, idleLabel, which) {
      if (!text || text === '-') return;
      function done() {
        target.textContent = t('exportDiagCopied');
        if (which === 'cmd') {
          clearTimeout(diagCopiedTimer);
          diagCopiedTimer = setTimeout(function () { target.textContent = idleLabel; }, 1600);
        } else {
          clearTimeout(diagPathCopiedTimer);
          diagPathCopiedTimer = setTimeout(function () { target.textContent = idleLabel; }, 1600);
        }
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
    function renderDiagError(msg) {
      diagReport.classList.add('visible');
      diagWarn.style.display = 'block';
      diagWarn.textContent = msg || t('exportDiagFailed');
      diagHead.style.display = 'none';
      diagSaved.style.display = 'none';
      diagFullPath.textContent = '-';
      diagDownload.style.display = 'none';
      diagMore.style.display = 'none';
    }
    function renderDiagResult(info) {
      diagReport.classList.add('visible');
      diagWarn.style.display = info.warning ? 'block' : 'none';
      diagWarn.textContent = info.warning || '';
      diagHead.style.display = 'flex';
      diagHeadTitle.textContent = t('exportDiagDone');
      diagHeadSize.textContent = formatDiagBytes(info.bytes);
      diagPath.textContent = info.path || '-';
      diagSaved.style.display = 'block';
      diagFullPath.textContent = info.path || '-';
      diagCopyPath.textContent = t('exportDiagCopyPath');
      diagCmd.textContent = info.path ? ('scp steamos@<Frame-IP>:' + info.path + ' .') : '';
      diagDownload.style.display = 'flex';
      diagDownload.href = info.downloadUrl || DIAG_DOWNLOAD_URL;
      diagMore.style.display = 'block';
      diagMore.open = false;
      diagCopy.textContent = t('exportDiagCopyCmd');
    }
    diagCopy.addEventListener('click', function () {
      copyWith(diagCopy, diagCmd.textContent || '', t('exportDiagCopyCmd'), 'cmd');
    });
    diagCopyPath.addEventListener('click', function () {
      copyWith(diagCopyPath, diagFullPath.textContent || '', t('exportDiagCopyPath'), 'path');
    });
    exportDiagBtn.addEventListener('click', function () {
      if (exportDiagBtn.disabled) return;
      exportDiagBtn.disabled = true;
      exportDiagBtn.textContent = t('exportDiagRunning');
      diagReport.classList.remove('visible');
      fetch(ACTION_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'export_diagnostics' })
      })
        .then(function (r) { return r.json(); })
        .then(function (body) {
          exportDiagBtn.disabled = false;
          exportDiagBtn.textContent = t('exportDiag');
          if (!body || body.ok === false) {
            renderDiagError((body && body.error) || t('exportDiagFailed'));
            return;
          }
          renderDiagResult(diagFields(body));
        })
        .catch(function (error) {
          exportDiagBtn.disabled = false;
          exportDiagBtn.textContent = t('exportDiag');
          renderDiagError(t('exportDiagFailed') + (error ? ': ' + error : ''));
        });
    });

    checkHealth();
    if (window.__framelyBridge && typeof window.__framelyBridge.request === 'function') {
      try { window.__framelyBridge.request('ui.launchContext').catch(function () {}); } catch (e) {}
    }
    console.log('FRAMELY_PLUGIN_READY');
  }

  detectLanguage(initPage);
})();
