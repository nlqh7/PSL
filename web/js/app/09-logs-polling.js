import { $, POLL_INTERVAL_MS, SECONDARY_POLL_EVERY, escapeHtml, showToast, store, svgIcon } from './01-core-state-ui.js';
import { fetchBackups, fetchLogs, fetchPlayers, fetchState } from './02-theme-data.js';

  /* =========================================================================
   * 16. Page 7: 运行日志 & 总览最近日志
   * ========================================================================= */
  export function parseLogLine(raw, lineNo) {
    const str = String(raw ?? '');
    // 典型格式：[22Dec2026 00:55:40.619] [main/INFO] [MixinExtras|Service/]: ...
    const m = str.match(/^\[([^\]]+)\]\s+\[([^\]/]+)\/([A-Z]+)\]\s*(.*)$/);
    let time = '';
    let lvl = 'INFO';
    let msg = str;

    if (m) {
      time = m[1];
      const rawLvl = m[3].toUpperCase();
      if (rawLvl.includes('ERR') || rawLvl.includes('FATAL')) lvl = 'ERROR';
      else if (rawLvl.includes('WARN')) lvl = 'WARN';
      else lvl = 'INFO';
      msg = `[${m[2]}/${m[3]}] ${m[4]}`;
    } else {
      // 无标准前缀（堆栈 / Exception / Caused by / WARN）
      if (/(Exception|Error|Caused by:|^\s+at\s+|\bFATAL\b|\bERROR\b)/i.test(str)) {
        lvl = 'ERROR';
      } else if (/\bWARN(ING)?\b/i.test(str)) {
        lvl = 'WARN';
      }
    }

    return { lineNo, time, lvl, msg, raw: str };
  }

  export function logLineClass(lvl) {
    if (lvl === 'ERROR') return 'gf-log-line--error';
    if (lvl === 'WARN') return 'gf-log-line--warn';
    return 'gf-log-line--info';
  }

  export function renderOverviewLogs() {
    const body = $('overview-logs-body');
    if (!body) return;

    const tail = store.logsParsed.slice(-6);
    if (tail.length === 0) {
      body.innerHTML = `
        <div class="gf-log-line gf-log-line--info">
          <span class="gf-log-no">--</span>
          <span class="gf-log-text">暂无服务端日志输出</span>
        </div>
      `;
      return;
    }

    body.innerHTML = tail.map((item) => `
      <div class="gf-log-line ${logLineClass(item.lvl)}">
        <span class="gf-log-no">${item.lineNo}</span>
        <span class="gf-log-text">${escapeHtml(item.raw)}</span>
      </div>
    `).join('');
    body.scrollTop = body.scrollHeight;
  }

  export function getFilteredLogs() {
    if (store.logsClearedDisplay) return [];
    const level = store.logLevel;
    const q = store.logSearch.trim().toLowerCase();
    return store.logsParsed.filter((item) => {
      if (level !== 'all' && item.lvl.toLowerCase() !== level) return false;
      if (q && !item.raw.toLowerCase().includes(q)) return false;
      return true;
    });
  }

  export function renderLogsPage() {
    const body = $('logs-body');
    const countTag = $('logs-count-tag');
    if (!body) return;

    const rows = getFilteredLogs();
    if (countTag) countTag.textContent = `${rows.length} 行`;

    if (rows.length === 0) {
      const hint = store.logsClearedDisplay
        ? '已清空当前视图，等待新日志到达…'
        : '没有匹配当前筛选条件的日志';
      body.innerHTML = `
        <div class="gf-log-line gf-log-line--info">
          <span class="gf-log-no">--</span>
          <span class="gf-log-text">${hint}</span>
        </div>
      `;
      return;
    }

    body.innerHTML = rows.map((item) => `
      <div class="gf-log-line ${logLineClass(item.lvl)}">
        <span class="gf-log-no">${item.lineNo}</span>
        <span class="gf-log-text">${escapeHtml(item.raw)}</span>
      </div>
    `).join('');

    if (store.logAutoScroll) scrollLogsToBottom();
  }

  export function scrollLogsToBottom() {
    const body = $('logs-body');
    if (body) body.scrollTop = body.scrollHeight;
  }

  export function clearLogsView() {
    store.logsClearedDisplay = true;
    store.logsClearedSig = store.logsRawSig;
    renderLogsPage();
    showToast('已清空当前日志视图（新日志到达后自动恢复）', 'info', 2200);
  }

  export function exportLogsFile() {
    const rows = getFilteredLogs();
    const content = (rows.length > 0 ? rows.map((r) => r.raw) : store.logsRaw).join('\n');
    if (!content) {
      showToast('当前没有可导出的日志内容', 'warn');
      return;
    }
    const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'latest.log';
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast('已导出 latest.log', 'ok', 2200);
  }

  export function injectLogExportButton() {
    const copyBtn = $('btn-logs-copy');
    if (!copyBtn || $('btn-logs-export')) return;
    const exportBtn = document.createElement('button');
    exportBtn.type = 'button';
    exportBtn.id = 'btn-logs-export';
    exportBtn.className = 'gf-btn gf-btn--ghost gf-btn--sm';
    exportBtn.title = '导出当前日志为 latest.log';
    exportBtn.innerHTML = `${svgIcon('save', 'gf-icon--sm')}<span>导出日志</span>`;
    exportBtn.addEventListener('click', exportLogsFile);
    copyBtn.insertAdjacentElement('afterend', exportBtn);
  }

  /* =========================================================================
   * 17. 轮询调度
   * ========================================================================= */
  export function startPolling() {
    if (store.pollTimer) window.clearInterval(store.pollTimer);
    store.pollTimer = window.setInterval(async () => {
      if (store.pollInFlight || document.hidden) return;
      store.pollInFlight = true;
      store.pollTick += 1;
      try {
        await fetchState();

        const status = store.state?.status;
        if (store.view === 'logs' || status === 'starting' || status === 'stopping' || status === 'running') {
          await fetchLogs();
        }

        if (store.pollTick % SECONDARY_POLL_EVERY === 0) {
          await Promise.allSettled([fetchPlayers(), fetchBackups()]);
        }
      } catch (err) {
        if (!store.offlineNotified) {
          store.offlineNotified = true;
          showToast(`无法连接本地服务：${err.message}`, 'error', 4000);
        }
      } finally {
        store.pollInFlight = false;
      }
    }, POLL_INTERVAL_MS);
  }
