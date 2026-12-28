import { $, $$, LOG_FETCH_LINES, THEME_STORAGE_KEY, VIEW_META, apiGet, flashActed, showToast, store } from './01-core-state-ui.js';
import { renderState, updateBadgesAndOverviewCounters } from './03-lifecycle-actions.js';
import { renderInviteChecklist, renderInvitePage } from './04-invite.js';
import { renderBackupsPage } from './05-backups.js';
import { renderPlayersPage } from './07-players.js';
import { renderModsPage } from './08-mods.js';
import { parseLogLine, renderLogsPage, renderOverviewLogs, scrollLogsToBottom } from './09-logs-polling.js';

  /* =========================================================================
   * 7. 主题切换 & 导航切换
   * ========================================================================= */
  let themeFadeTimer = null;
  let themeAppliedOnce = false;
  export function applyTheme(theme) {
    const next = theme === 'dark' ? 'dark' : 'light';
    const root = document.documentElement;
    const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    // 首次恢复主题不做全屏渐变（避免启动闪一下过渡色），之后用户手动切换开约 700ms 颜色过渡窗口
    if (themeAppliedOnce && !reduced) {
      root.classList.add('v7-theme-fade');
      if (themeFadeTimer) clearTimeout(themeFadeTimer);
      themeFadeTimer = setTimeout(() => { root.classList.remove('v7-theme-fade'); themeFadeTimer = null; }, 760);
    }
    root.setAttribute('data-theme', next);
    localStorage.setItem(THEME_STORAGE_KEY, next);

    const useEl = $('icon-theme-use');
    if (useEl) useEl.setAttribute('href', next === 'dark' ? '#icon-sun' : '#icon-moon');

    const btn = $('btn-theme-toggle');
    if (btn) {
      const tip = next === 'dark' ? '当前深色主题，点击切回浅色' : '当前浅色主题，点击切换深色';
      btn.setAttribute('aria-label', tip);
      btn.setAttribute('title', tip);
      if (themeAppliedOnce && !reduced) {
        const svg = btn.querySelector('svg');
        if (svg && svg.animate) {
          try {
            svg.animate([
              { transform: 'rotate(-38deg) scale(0.72)', opacity: 0.45 },
              { transform: 'rotate(6deg) scale(1.06)', opacity: 1, offset: 0.72 },
              { transform: 'rotate(0deg) scale(1)', opacity: 1 },
            ], { duration: 420, easing: 'cubic-bezier(0.2, 0.85, 0.3, 1)' });
          } catch (_) {}
        }
      }
    }
    themeAppliedOnce = true;
  }

  export function toggleTheme() {
    const cur = document.documentElement.getAttribute('data-theme') || 'light';
    applyTheme(cur === 'dark' ? 'light' : 'dark');
  }

  export function updateTopbarHeading() {
    const meta = VIEW_META[store.view] || VIEW_META.overview;
    const titleEl = $('topbar-title');
    const subEl = $('topbar-sub');
    if (titleEl && titleEl.textContent !== meta.title) {
      titleEl.textContent = meta.title;
    }
    const nextSub = typeof meta.sub === 'function' ? meta.sub() : meta.sub;
    if (subEl && subEl.textContent !== nextSub) {
      subEl.textContent = nextSub;
    }
  }

  export function switchView(viewName) {
    // 若 v7 已接管导航，任何旧模块（如 10-events-init.js 直接 ES import 调用）也统一走 v7 navTo，
    // 避免只切 .gf-view 而留下 #view-tools/#view-guide/#view-instances 造成“标题一个页、下面另一页”或双页叠放。
    if (typeof window !== 'undefined' && window.GearForge && window.GearForge.__v7ActiveNav && !window.GearForge.__v7InRawSwitch) {
      window.GearForge.__v7ActiveNav(viewName);
      return;
    }
    if (!VIEW_META[viewName]) return;
    store.view = viewName;

    $$('[data-nav]').forEach((btn) => {
      const active = btn.dataset.nav === viewName;
      btn.classList.toggle('is-active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });

    $$('.gf-view').forEach((sec) => {
      sec.classList.toggle('is-active', sec.id === `view-${viewName}`);
    });

    updateTopbarHeading();

    // 切页按需同步最新数据
    if (viewName === 'backups') fetchBackups();
    else if (viewName === 'players') fetchPlayers();
    else if (viewName === 'mods') fetchMods();
    else if (viewName === 'logs') {
      fetchLogs().then(() => {
        if (store.logAutoScroll) scrollLogsToBottom();
      });
    } else if (viewName === 'invite') {
      renderInvitePage(true);
    }
  }

  /* =========================================================================
   * 8. 数据拉取 (State / Backups / Players / Mods / Logs)
   * ========================================================================= */
  export async function fetchState() {
    const data = await apiGet('/api/state');
    store.state = data;

    if (store.offlineNotified) {
      store.offlineNotified = false;
      showToast('已重新连接到本地服务', 'ok');
    }

    renderState();
    return data;
  }

  export async function fetchBackups() {
    try {
      const list = await apiGet('/api/backups');
      store.backups = Array.isArray(list) ? list : [];
      renderBackupsPage();
      updateBadgesAndOverviewCounters();
      return store.backups;
    } catch (err) {
      console.error('[GearForge] fetchBackups failed:', err);
      return store.backups;
    }
  }

  export async function fetchPlayers() {
    try {
      const list = await apiGet('/api/players');
      store.players = Array.isArray(list) ? list : [];
      renderPlayersPage();
      updateBadgesAndOverviewCounters();
      return store.players;
    } catch (err) {
      console.error('[GearForge] fetchPlayers failed:', err);
      return store.players;
    }
  }

  export async function fetchMods(showFeedback = false) {
    const btn = $('btn-mods-refresh');
    if (showFeedback && btn) btn.classList.add('is-loading');
    store.busy.modsRefresh = true;
    try {
      const data = await apiGet('/api/mods');
      store.mods = data;
      renderModsPage();
      updateBadgesAndOverviewCounters();
      renderInviteChecklist();
      if (showFeedback) {
        showToast('模组对比已完成', 'ok');
        flashActed($('mods-stat-diff-card'));
      }
      return data;
    } catch (err) {
      if (showFeedback) showToast(`模组比对失败：${err.message}`, 'error');
      return store.mods;
    } finally {
      store.busy.modsRefresh = false;
      if (btn) btn.classList.remove('is-loading');
    }
  }

  export async function fetchLogs() {
    try {
      const data = await apiGet(`/api/logs?lines=${LOG_FETCH_LINES}`);
      const lines = Array.isArray(data?.lines) ? data.lines : [];
      const sig = `${lines.length}|${lines[0] || ''}|${lines[lines.length - 1] || ''}`;

      if (sig === store.logsRawSig) return lines;

      // 若此前清屏过，新日志到达时恢复展示
      if (store.logsClearedDisplay && sig !== store.logsClearedSig) {
        store.logsClearedDisplay = false;
        store.logsClearedSig = null;
      }

      store.logsRaw = lines;
      store.logsRawSig = sig;
      store.logsParsed = lines.map((raw, idx) => parseLogLine(raw, idx + 1));

      renderOverviewLogs();
      renderLogsPage();
      if (store.view === 'logs') updateTopbarHeading();
      return lines;
    } catch (err) {
      console.error('[GearForge] fetchLogs failed:', err);
      return store.logsRaw;
    }
  }

  export async function refreshAll(manual = false) {
    if (store.busy.refreshAll) return;
    store.busy.refreshAll = true;
    const btn = $('btn-refresh-all');
    if (btn) btn.classList.add('is-loading');

    try {
      await Promise.allSettled([
        fetchState(),
        fetchBackups(),
        fetchPlayers(),
        fetchMods(),
        fetchLogs(),
      ]);
      if (manual && btn) {
        btn.title = '已刷新全部状态';
        setTimeout(() => { btn.title = '刷新'; }, 1500);
      }
    } finally {
      store.busy.refreshAll = false;
      if (btn) btn.classList.remove('is-loading');
    }
  }
