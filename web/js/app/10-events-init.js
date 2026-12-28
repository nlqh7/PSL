import '../icons/icons.js';
import './00-fetch-auth.js';
import { $, $$, MEM_STORAGE_KEY, THEME_STORAGE_KEY, bindButtonSpotlight, bindConfirmDialog, copyToClipboard, getPrimaryAddressText, showToast, store } from './01-core-state-ui.js';
import { applyTheme, fetchBackups, fetchLogs, fetchMods, fetchState, refreshAll, switchView, toggleTheme } from './02-theme-data.js';
import { openLocalDirectory, sendServerCommand, startServer, stopServer, syncServerActionControls } from './03-lifecycle-actions.js';
import { renderInvitePage } from './04-invite.js';
import { createBackup, deleteBackup, restoreBackup } from './05-backups.js';
import { resetConfigForm, saveConfigForm, updateConfigDirtyState } from './06-config.js';
import { addPlayerWhitelist, kickPlayer, renderPlayersPage, togglePlayerOp, togglePlayerWhitelist } from './07-players.js';
import { renderModsPage } from './08-mods.js';
import { clearLogsView, exportLogsFile, getFilteredLogs, injectLogExportButton, renderLogsPage, scrollLogsToBottom, startPolling } from './09-logs-polling.js';

  /* =========================================================================
   * 18. 事件绑定
   * ========================================================================= */
  export function bindEvents() {
    bindButtonSpotlight();
    bindConfirmDialog();

    // 导航与快捷跳转
    $$('[data-nav]').forEach((btn) => {
      btn.addEventListener('click', () => switchView(btn.dataset.nav));
    });
    document.addEventListener('click', (e) => {
      const gotoBtn = e.target?.closest?.('[data-goto]');
      if (gotoBtn) {
        switchView(gotoBtn.dataset.goto);
        return;
      }
      const openBtn = e.target?.closest?.('[data-open]');
      if (openBtn) {
        openLocalDirectory(openBtn.dataset.open);
        return;
      }
      const copyBtn = e.target?.closest?.('[data-copy-text]');
      if (copyBtn) {
        // 若点在行内复制按钮上，高亮反馈框定位到所在地址行；柔和描边光晕不闪背景
        const fb = copyBtn.closest ? (copyBtn.closest('.gf-addr-card') || copyBtn) : null;
        copyToClipboard(copyBtn.dataset.copyText, `已复制 ${copyBtn.dataset.copyText}`, fb);
      }
    });

    // 顶栏按钮
    $('btn-theme-toggle')?.addEventListener('click', toggleTheme);
    $('btn-refresh-all')?.addEventListener('click', () => refreshAll(true));

    // 总览页：错误关闭 / 复制地址 / 内存分段 / 启停 / 快捷备份 / 快捷指令
    $('btn-overview-error-close')?.addEventListener('click', () => {
      store.dismissedError = (store.state?.error || '').trim();
      $('overview-error')?.classList.add('is-hidden');
    });

    $('btn-hero-copy-addr')?.addEventListener('click', () => {
      const addr = getPrimaryAddressText();
      copyToClipboard(addr, `已复制联机地址 ${addr}`, $('hero-addr'));
    });

    $$('#mem-picker [data-mem]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.disabled) return;
        const gb = Number(btn.dataset.mem);
        if (!Number.isFinite(gb)) return;
        store.memGb = gb;
        localStorage.setItem(MEM_STORAGE_KEY, String(gb));
        syncServerActionControls(store.state?.status || 'stopped');
        if (store.state?.status === 'stopped') {
          $('stat-mem-sub').textContent = `待启动 · 预设 ${gb} GB`;
        }
        showToast(`启动分配内存已设为 ${gb} GB`, 'info', 1800);
      });
    });

    $('btn-server-start')?.addEventListener('click', startServer);
    $('btn-server-stop')?.addEventListener('click', stopServer);
    $('btn-quick-backup')?.addEventListener('click', (e) => createBackup(e.currentTarget));

    $('overview-cmd-form')?.addEventListener('submit', (e) => {
      e.preventDefault();
      const input = $('overview-cmd-input');
      sendServerCommand(input.value, input);
    });

    $$('[data-quick-cmd]').forEach((chip) => {
      chip.addEventListener('click', () => sendServerCommand(chip.dataset.quickCmd));
    });

    // 邀请联机页：复制、加白名单与按需诊断统一由 04-invite.js 容器事件委托处理（避免重复监听双触发）

    // 世界备份页
    $('btn-backup-create')?.addEventListener('click', (e) => createBackup(e.currentTarget));
    $('btn-backups-refresh')?.addEventListener('click', async (e) => {
      const btn = e.currentTarget;
      btn.classList.add('is-loading');
      await fetchBackups();
      btn.classList.remove('is-loading');
      showToast('备份列表已刷新', 'info', 1800);
    });

    $('backups-tbody')?.addEventListener('click', (e) => {
      const restoreBtn = e.target?.closest?.('[data-backup-restore]');
      if (restoreBtn && !restoreBtn.disabled) {
        restoreBackup(restoreBtn.dataset.backupRestore);
        return;
      }
      const delBtn = e.target?.closest?.('[data-backup-delete]');
      if (delBtn) deleteBackup(delBtn.dataset.backupDelete);
    });

    // 服务器配置页
    const cfgForm = $('config-form');
    if (cfgForm) {
      cfgForm.addEventListener('input', updateConfigDirtyState);
      cfgForm.addEventListener('change', updateConfigDirtyState);
      cfgForm.addEventListener('submit', (e) => {
        e.preventDefault();
        saveConfigForm();
      });
    }
    $('btn-config-reset')?.addEventListener('click', resetConfigForm);
    $('btn-config-save')?.addEventListener('click', saveConfigForm);

    // 玩家管理页
    $('players-filter')?.addEventListener('click', (e) => {
      const btn = e.target?.closest?.('[data-player-filter]');
      if (!btn) return;
      store.playerFilter = btn.dataset.playerFilter;
      $$('#players-filter [data-player-filter]').forEach((b) => {
        const active = b === btn;
        b.classList.toggle('is-active', active);
        b.setAttribute('aria-selected', String(active));
      });
      renderPlayersPage(true);
    });

    $('players-search')?.addEventListener('input', (e) => {
      store.playerSearch = e.target.value || '';
      renderPlayersPage(true);
    });

    $('players-add-wl-form')?.addEventListener('submit', (e) => {
      e.preventDefault();
      addPlayerWhitelist($('players-add-wl-input')?.value);
    });

    $('players-tbody')?.addEventListener('click', (e) => {
      const opBtn = e.target?.closest?.('[data-player-op]');
      if (opBtn) {
        togglePlayerOp(opBtn.dataset.playerOp);
        return;
      }
      const wlBtn = e.target?.closest?.('[data-player-wl]');
      if (wlBtn) {
        togglePlayerWhitelist(wlBtn.dataset.playerWl);
        return;
      }
      const kickBtn = e.target?.closest?.('[data-player-kick]');
      if (kickBtn && !kickBtn.disabled) {
        kickPlayer(kickBtn.dataset.playerKick);
      }
    });

    // 模组对比页
    $('mods-filter')?.addEventListener('click', (e) => {
      const btn = e.target?.closest?.('[data-mod-filter]');
      if (!btn) return;
      store.modFilter = btn.dataset.modFilter;
      $$('#mods-filter [data-mod-filter]').forEach((b) => {
        const active = b === btn;
        b.classList.toggle('is-active', active);
        b.setAttribute('aria-selected', String(active));
      });
      renderModsPage(true);
    });

    $('mods-search')?.addEventListener('input', (e) => {
      store.modSearch = e.target.value || '';
      renderModsPage(true);
    });

    $('btn-mods-refresh')?.addEventListener('click', () => fetchMods(true));

    // 运行日志页
    $('logs-level-filter')?.addEventListener('click', (e) => {
      const btn = e.target?.closest?.('[data-log-level]');
      if (!btn) return;
      store.logLevel = btn.dataset.logLevel;
      $$('#logs-level-filter [data-log-level]').forEach((b) => {
        const active = b === btn;
        b.classList.toggle('is-active', active);
        b.setAttribute('aria-selected', String(active));
      });
      renderLogsPage();
    });

    $('logs-search')?.addEventListener('input', (e) => {
      store.logSearch = e.target.value || '';
      renderLogsPage();
    });

    $('logs-autoscroll')?.addEventListener('change', (e) => {
      store.logAutoScroll = Boolean(e.target.checked);
      if (store.logAutoScroll) scrollLogsToBottom();
    });

    $('btn-logs-copy')?.addEventListener('click', () => {
      const rows = getFilteredLogs();
      const text = rows.map((r) => r.raw).join('\n');
      if (!text) {
        showToast('当前视图没有可复制的日志', 'warn');
        return;
      }
      copyToClipboard(text, `已复制 ${rows.length} 行日志`);
    });

    $('btn-logs-clear')?.addEventListener('click', clearLogsView);

    $('btn-logs-refresh')?.addEventListener('click', async (e) => {
      const btn = e.currentTarget;
      btn.classList.add('is-loading');
      store.logsClearedDisplay = false;
      store.logsRawSig = '';
      await fetchLogs();
      btn.classList.remove('is-loading');
      showToast('日志已更新', 'info', 1600);
    });

    $('logs-cmd-form')?.addEventListener('submit', (e) => {
      e.preventDefault();
      const input = $('logs-cmd-input');
      sendServerCommand(input.value, input);
    });

    // 控制台输入框上下键历史记录
    $('logs-cmd-input')?.addEventListener('keydown', (e) => {
      if (store.cmdHistory.length === 0) return;
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        store.cmdHistoryIdx = Math.max(0, store.cmdHistoryIdx - 1);
        e.target.value = store.cmdHistory[store.cmdHistoryIdx] || '';
      } else if (e.key === 'ArrowDown') {
        e.preventDefault();
        store.cmdHistoryIdx = Math.min(store.cmdHistory.length, store.cmdHistoryIdx + 1);
        e.target.value = store.cmdHistory[store.cmdHistoryIdx] || '';
      }
    });

    // 窗口重新聚焦时立即拉取一次最新状态
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && !store.pollInFlight) {
        fetchState().catch(() => {});
      }
    });
  }

  /* =========================================================================
   * 19. 暴露顶层工具函数（兼容调试与内联调用）并启动
   * ========================================================================= */
  window.GearForge = {
    switchView,
    toggleTheme,
    refreshAll,
    startServer,
    stopServer,
    createBackup,
    restoreBackup,
    deleteBackup,
    sendServerCommand,
    exportLogsFile,
    showToast,
  };

  export function init() {
    if (window.__gfAppInitDone) return;
    window.__gfAppInitDone = true;
    applyTheme(localStorage.getItem(THEME_STORAGE_KEY) || 'light');
    if (![4, 6, 8, 12].includes(store.memGb)) store.memGb = 8;
    injectLogExportButton();
    bindEvents();
    syncServerActionControls('stopped');
    refreshAll(false);
    startPolling();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
