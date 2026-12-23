/* Framely QuickPage bundle for umeframe-quick-panel (plain JS, no build step).
 * Runs inside the host iframe after plugin-bootstrap.js; the only bridge is
 * window.__framelyBridge.request(op, params). Renders plugin info, zh/en
 * toggle-semantics notice, daemon health, and a staged uninstall flow. */
(function () {
  'use strict';

  var LANG = (navigator.language || 'en').toLowerCase().indexOf('zh') === 0 ? 'zh' : 'en';
  var HEALTH_URL = 'http://127.0.0.1:17872/health';
  var STATE_URL = 'http://127.0.0.1:17872/api/state';
  var ACTION_URL = 'http://127.0.0.1:17872/api/action';
  var STAGES = [
    { key: 'stopping_injector', zh: '停止注入', en: 'Stopping injector' },
    { key: 'restoring_files', zh: '还原文件', en: 'Restoring files' },
    { key: 'cleaning_config', zh: '清理配置', en: 'Cleaning config' },
    { key: 'removing_service', zh: '移除服务', en: 'Removing service' },
    { key: 'done', zh: '完成', en: 'Complete' }
  ];
  var T = {
    title: { zh: 'UmeFrame 快捷面板', en: 'UmeFrame Quick Panel' },
    version: { zh: '版本', en: 'Version' },
    noticeTitle: { zh: '⚠ 开关语义（请先阅读）', en: '⚠ Toggle semantics (read first)' },
    noticeBody: {
      zh: '关闭面板 = 从备份还原 UmeFrame，并重置所有面板设置；重新开启 = 全新初始状态，设置不会保留。',
      en: 'Turning the panel OFF restores UmeFrame from backup and resets all panel settings; turning it ON again starts from a fresh initial state — settings are NOT preserved.'
    },
    uninstallNote: {
      zh: '卸载会执行分阶段流程：停止注入 → 还原文件 → 清理配置 → 移除服务与文件。卸载后备份会被清理。',
      en: 'Uninstall runs a staged flow: stop injector → restore files → clean config → remove service/files. The backup is removed after uninstall.'
    },
    healthLabel: { zh: '守护进程状态', en: 'Daemon status' },
    healthOk: { zh: '运行中', en: 'running' },
    healthDown: { zh: '未运行', en: 'not running' },
    uninstallBtn: { zh: '卸载 UmeFrame 快捷面板', en: 'Uninstall UmeFrame Quick Panel' },
    uninstalling: { zh: '正在卸载…', en: 'Uninstalling…' },
    uninstallFailed: { zh: '卸载失败', en: 'Uninstall failed' },
    uninstallDone: { zh: '卸载完成：文件已还原，服务与备份已移除。', en: 'Uninstall complete: files restored, service and backup removed.' },
    uninstallRetry: { zh: '卸载已中止，可重试。备份已保留。', en: 'Uninstall aborted; you can retry. The backup was kept.' }
  };
  var root = document.getElementById('root');
  if (!root) return;

  function t(key) { return T[key][LANG]; }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  var style = document.createElement('style');
  style.textContent = [
    '*{box-sizing:border-box}body{margin:0;padding:20px;background:#101820;color:#edf2fa;font:20px system-ui}',
    '.qam-title{font-size:24px;font-weight:800;margin:0 0 14px}',
    '.qam-meta{color:#acb9cf;font-size:16px;margin-bottom:18px}',
    '.qam-notice{padding:16px;border-radius:8px;background:#443b1e;color:#ffe0a3;margin-bottom:18px;line-height:1.55}',
    '.qam-notice strong{display:block;margin-bottom:6px;font-size:17px}',
    '.qam-warning{padding:16px;border-radius:8px;background:#442b33;color:#ffc1c6;margin:14px 0;display:none;line-height:1.55;white-space:pre-line}',
    '.qam-warning.visible{display:block}',
    '.qam-status{display:flex;align-items:center;gap:10px;margin-bottom:20px}',
    '.qam-dot{width:12px;height:12px;border-radius:50%;background:#666}',
    '.qam-dot.ok{background:#57d17a}.qam-dot.down{background:#ff5c5c}',
    '.qam-btn{padding:12px 18px;border:1px solid #52627a;border-radius:6px;background:#24333e;color:#edf2fa;font:inherit;cursor:pointer;min-height:48px}',
    '.qam-btn.danger{background:#5a2330;border-color:#8a3340;color:#ffd3d3}',
    '.qam-btn:disabled{opacity:.5;cursor:default}',
    '.qam-progress{margin-top:18px;display:none}',
    '.qam-progress.visible{display:block}',
    '.qam-bar{height:10px;border-radius:5px;background:#24333e;overflow:hidden;margin:8px 0}',
    '.qam-bar-fill{height:100%;width:0;background:#4a9bd6;transition:width .3s}',
    '.qam-steps{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px;font-size:14px;color:#acb9cf}',
    '.qam-step.active{color:#b6dfff}.qam-step.complete{color:#57d17a}.qam-step.failed{color:#ff8f8f}'
  ].join('\n');
  document.head.appendChild(style);

  root.appendChild(el('h1', 'qam-title', t('title')));
  root.appendChild(el('p', 'qam-meta', t('version') + ': 0.6.0 · UmeFrame 1.2.0+ · ' + (LANG === 'zh' ? '无需 sudo' : 'no sudo')));

  var notice = el('div', 'qam-notice');
  notice.appendChild(el('strong', null, t('noticeTitle')));
  notice.appendChild(el('div', null, t('noticeBody')));
  notice.appendChild(el('div', null, t('uninstallNote')));
  root.appendChild(notice);

  var warning = el('div', 'qam-warning');
  root.appendChild(warning);

  var statusRow = el('div', 'qam-status');
  var dot = el('span', 'qam-dot');
  var statusText = el('span', null, t('healthLabel') + ': …');
  statusRow.appendChild(dot);
  statusRow.appendChild(statusText);
  root.appendChild(statusRow);

  var uninstallBtn = el('button', 'qam-btn danger', t('uninstallBtn'));
  root.appendChild(uninstallBtn);

  var progress = el('div', 'qam-progress');
  var stepText = el('div', null, '');
  var pctText = el('div', null, '0%');
  var bar = el('div', 'qam-bar');
  var barFill = el('div', 'qam-bar-fill');
  bar.appendChild(barFill);
  var stepsRow = el('div', 'qam-steps');
  progress.appendChild(stepText);
  progress.appendChild(bar);
  progress.appendChild(pctText);
  progress.appendChild(stepsRow);
  root.appendChild(progress);

  function showWarning(msg) {
    warning.textContent = msg;
    warning.classList.add('visible');
  }
  function hideWarning() {
    warning.classList.remove('visible');
  }
  function renderStage(phase, pct, isError) {
    progress.classList.add('visible');
    var stageIndex = STAGES.findIndex(function (s) { return s.key === phase; });
    if (stageIndex < 0) stageIndex = 0;
    stepText.textContent = t('uninstalling') + ' ' + STAGES[stageIndex][LANG];
    pctText.textContent = (pct || 0) + '%';
    barFill.style.width = (pct || 0) + '%';
    barFill.style.background = isError ? '#ff5c5c' : '#4a9bd6';
    stepsRow.textContent = '';
    STAGES.forEach(function (stage, index) {
      var cls = 'qam-step';
      if (isError && index === stageIndex) cls += ' failed';
      else if (index < stageIndex || phase === 'done') cls += ' complete';
      else if (index === stageIndex) cls += ' active';
      stepsRow.appendChild(el('span', cls, stage[LANG]));
    });
  }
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
  function pollProgress() {
    fetch(STATE_URL, { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (body) {
        var progress = body && body.state && body.state.uninstallProgress;
        if (!progress) { setTimeout(pollProgress, 400); return; }
        renderStage(progress.phase, progress.pct, !!progress.error);
        if (progress.error) {
          showWarning(t('uninstallFailed') + ': ' + progress.error + '\n' + t('uninstallRetry'));
          uninstallBtn.disabled = false;
          uninstallBtn.textContent = t('uninstallBtn');
          return;
        }
        if (progress.done) {
          hideWarning();
          stepText.textContent = t('uninstallDone');
          return;
        }
        setTimeout(pollProgress, 400);
      })
      .catch(function () { setTimeout(pollProgress, 600); });
  }
  uninstallBtn.addEventListener('click', function () {
    hideWarning();
    uninstallBtn.disabled = true;
    renderStage('stopping_injector', 0, false);
    fetch(ACTION_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'uninstall' })
    })
      .then(function (r) { return r.json(); })
      .then(function (body) {
        if (!body || body.ok !== true) {
          showWarning(t('uninstallFailed') + ': ' + ((body && body.error) || 'unknown') + '\n' + t('uninstallRetry'));
          uninstallBtn.disabled = false;
          renderStage('stopping_injector', 0, true);
          return;
        }
        pollProgress();
      })
      .catch(function (error) {
        showWarning(t('uninstallFailed') + ': ' + error + '\n' + t('uninstallRetry'));
        uninstallBtn.disabled = false;
        renderStage('stopping_injector', 0, true);
      });
  });
  checkHealth();
  if (window.__framelyBridge && typeof window.__framelyBridge.request === 'function') {
    window.__framelyBridge.request('ui.launchContext').catch(function () {});
  }
  console.log('FRAMELY_PLUGIN_READY');
})();
