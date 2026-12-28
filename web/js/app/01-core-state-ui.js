import { refreshAll } from './02-theme-data.js';
import { getModDiffTotal } from './08-mods.js';

/**
 * MC 开服台 — 本地服务端控制台 (app.js)
 * 纯原生 ES2020+，零外链依赖，严格对齐 Batch 1 styles.css 与 Batch 2 index.html
 */
  /* =========================================================================
   * 1. 常量与静态元数据
   * ========================================================================= */
  export const POLL_INTERVAL_MS = 1500;
  export const SECONDARY_POLL_EVERY = 4; // 每 4 次轮询顺带刷新 backups & players
  export const LOG_FETCH_LINES = 400;
  export const THEME_STORAGE_KEY = 'gf-theme';
  export const MEM_STORAGE_KEY = 'gf-mem-gb';

  export const VIEW_META = {
    overview: {
      title: '总览',
      sub: () => {
        const port = store.state?.port || '25565';
        const inst = store.state?.instance || {};
        const motd = inst.name || store.state?.props?.motd || '未命名服务器';
        return `${inst.loader || '加载器未知'} · ${motd} · 端口 ${port}`;
      },
    },
    invite: {
      title: '邀请联机',
      sub: () => '局域网直连与异地公网联机',
    },
    backups: {
      title: '世界备份',
      sub: () => {
        const w = store.state?.world?.name || 'world';
        const cnt = store.backups.length;
        return `当前世界 ${w} · 共 ${cnt} 份历史快照`;
      },
    },
    config: {
      title: '服务器配置',
      sub: () => (store.configDirtyCount > 0
        ? `server.properties · 有 ${store.configDirtyCount} 项未保存更改`
        : '可视化编辑 server.properties 核心联机与性能参数'),
    },
    players: {
      title: '玩家管理',
      sub: () => {
        const online = countOnlinePlayers();
        return `共记录 ${store.players.length} 名玩家 · 当前在线 ${online} 人`;
      },
    },
    mods: {
      title: '模组管理',
      sub: () => {
        if (!store.mods) return '比对服务端与本地客户端模组一致性';
        const s = store.mods.server_count ?? 0;
        const c = store.mods.client_count ?? 0;
        const diff = getModDiffTotal(store.mods);
        return `服务端 ${s} / 客户端 ${c} · ${diff === 0 ? '双端完全一致' : `发现 ${diff} 项差异`}`;
      },
    },
    logs: {
      title: '运行日志',
      sub: () => `实时控制台输出与指令交互 · 已加载 ${store.logsRaw.length} 行`,
    },
  };

  export const STATUS_META = {
    stopped: {
      label: '已停止',
      desc: '服务端当前未运行，选择分配内存后点击右侧按钮启动。',
    },
    starting: {
      label: '启动中',
      desc: '正在启动服务端，实际耗时取决于整合包与模组数量…',
    },
    running: {
      label: '运行中',
      desc: '服务端运行正常，同学可通过局域网地址直接加入世界。',
    },
    stopping: {
      label: '停止中',
      desc: '正在保存世界区块并安全关闭服务端进程，请勿强制结束…',
    },
  };

  export const EDITABLE_PROP_SPECS = [
    { key: 'motd', id: 'cfg-motd', type: 'text' },
    { key: 'gamemode', id: 'cfg-gamemode', type: 'select' },
    { key: 'difficulty', id: 'cfg-difficulty', type: 'select' },
    { key: 'max-players', id: 'cfg-max-players', type: 'select' },
    { key: 'view-distance', id: 'cfg-view-distance', type: 'select' },
    { key: 'simulation-distance', id: 'cfg-simulation-distance', type: 'select' },
    { key: 'online-mode', id: 'cfg-online-mode', type: 'bool' },
    { key: 'white-list', id: 'cfg-white-list', type: 'bool' },
    { key: 'enforce-whitelist', id: 'cfg-enforce-whitelist', type: 'bool' },
    { key: 'spawn-protection', id: 'cfg-spawn-protection', type: 'select' },
    { key: 'pvp', id: 'cfg-pvp', type: 'bool' },
    { key: 'allow-flight', id: 'cfg-allow-flight', type: 'bool' },
    { key: 'allow-nether', id: 'cfg-allow-nether', type: 'bool' },
    { key: 'enable-command-block', id: 'cfg-enable-command-block', type: 'bool' },
  ];

  /* =========================================================================
   * 2. 全局状态容器
   * ========================================================================= */
  export const store = {
    view: 'overview',
    memGb: Number(localStorage.getItem(MEM_STORAGE_KEY)) || 8,
    state: null,
    backups: [],
    players: [],
    mods: null,
    logsRaw: [],
    logsParsed: [],
    logsRawSig: '',
    logsClearedSig: null,
    logsClearedDisplay: false,

    // 筛选 & 搜索状态
    playerFilter: 'all',
    playerSearch: '',
    modFilter: 'all',
    modSearch: '',
    logLevel: 'all',
    logSearch: '',
    logAutoScroll: true,

    // 配置编辑状态
    savedProps: null,
    configDirtyCount: 0,

    // 交互锁 & 轮询控制
    busy: {
      startStop: false,
      backupCreate: false,
      configSave: false,
      refreshAll: false,
      modsRefresh: false,
    },
    dismissedError: '',
    offlineNotified: false,
    pollTick: 0,
    pollInFlight: false,
    pollTimer: null,

    // 渲染差分缓存（防抖动 / 防闪烁）
    sig: {
      status: '',
      heroMeta: '',
      invite: '',
      backups: '',
      players: '',
      mods: '',
      env: '',
      error: '',
    },

    // 控制台指令历史
    cmdHistory: [],
    cmdHistoryIdx: -1,
  };

  /* =========================================================================
   * 3. DOM 工具与安全转义
   * ========================================================================= */
  export const $ = (id) => document.getElementById(id);
  export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  export function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  export function svgIcon(name, sizeClass = 'gf-icon--sm') {
    return `<svg class="gf-icon ${sizeClass}" aria-hidden="true"><use href="#icon-${name}"></use></svg>`;
  }

  export function formatUptime(seconds) {
    if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '--:--:--';
    const s = Math.floor(seconds);
    const hrs = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const secs = s % 60;
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(hrs)}:${pad(mins)}:${pad(secs)}`;
  }

  export function formatKb(kb) {
    if (kb == null || !Number.isFinite(Number(kb))) return '--';
    const n = Number(kb);
    if (n >= 1024) return `${(n / 1024).toFixed(2)} MB`;
    return `${Math.round(n)} KB`;
  }

  export function getPrimaryAddress() {
    const addrs = store.state?.addresses;
    if (!Array.isArray(addrs) || addrs.length === 0) return null;
    return addrs.find((a) => a && a.primary) || addrs[0];
  }

  export function getPrimaryAddressText() {
    const p = getPrimaryAddress();
    const port = store.state?.port || store.state?.props?.['server-port'] || '25565';
    return p ? `${p.ip}:${p.port || port}` : `127.0.0.1:${port}`;
  }

  export function countOnlinePlayers() {
    if (store.state?.status !== 'running') return 0;
    return store.players.filter((p) => p && p.online).length;
  }

  /* =========================================================================
   * 4. 动效原语工具 (Roll / Just-Acted / Button Spotlight)
   * ========================================================================= */
  export function rollText(el, nextText) {
    if (!el) return;
    const text = String(nextText ?? '');
    if (el.textContent === text) return;

    const slot = el.closest('.gf-roll-slot');
    if (!slot || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      el.textContent = text;
      return;
    }

    // 清理尚未结束的旧影子
    slot.querySelectorAll('.gf-roll-val.is-rolling-out').forEach((n) => n.remove());

    const ghost = document.createElement('span');
    ghost.className = 'gf-roll-val is-rolling-out';
    ghost.textContent = el.textContent;
    ghost.setAttribute('aria-hidden', 'true');
    slot.appendChild(ghost);

    el.textContent = text;
    el.classList.remove('is-rolling-in');
    void el.offsetWidth;
    el.classList.add('is-rolling-in');

    window.setTimeout(() => {
      ghost.remove();
      el.classList.remove('is-rolling-in');
    }, 280);
  }

  export function flashActed(el) {
    if (!el) return;
    el.classList.remove('is-just-acted');
    void el.offsetWidth;
    el.classList.add('is-just-acted');
    window.setTimeout(() => el.classList.remove('is-just-acted'), 1450);
  }

  export function bindButtonSpotlight() {
    document.addEventListener('pointermove', (e) => {
      const btn = e.target?.closest?.('.gf-btn');
      if (!btn || btn.disabled) return;
      const rect = btn.getBoundingClientRect();
      btn.style.setProperty('--mx', `${Math.round(e.clientX - rect.left)}px`);
      btn.style.setProperty('--my', `${Math.round(e.clientY - rect.top)}px`);
    }, { passive: true });
  }

  /* =========================================================================
   * 5. 网络请求封装
   * ========================================================================= */
  export async function apiGet(url) {
    const res = await fetch(url, {
      method: 'GET',
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    });
    const text = await res.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      throw new Error(`接口返回非 JSON (${res.status})`);
    }
    if (!res.ok || (data && data.ok === false)) {
      throw new Error(data?.error || data?.message || `请求失败 (${res.status})`);
    }
    return data;
  }

  export async function apiPost(url, payload = {}) {
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify(payload),
    });
    const text = await res.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      throw new Error(`接口返回非 JSON (${res.status})`);
    }
    if (!res.ok || (data && data.ok === false)) {
      throw new Error(data?.error || data?.message || `操作失败 (${res.status})`);
    }
    return data;
  }

  /* =========================================================================
   * 6. Toast 通知 & 原生 <dialog> 确认弹窗 & 剪贴板
   * ========================================================================= */
  export function showToast(message, type = 'info', duration = 3200) {
    const stack = $('toast-stack');
    if (!stack) return;

    const normalizedType = type === 'error' ? 'danger' : type;
    const iconMap = {
      ok: 'check',
      warn: 'alert',
      danger: 'alert',
      info: 'info',
    };
    const iconName = iconMap[normalizedType] || 'info';

    const el = document.createElement('div');
    el.className = `gf-toast gf-toast--${normalizedType}`;
    el.setAttribute('role', normalizedType === 'danger' ? 'alert' : 'status');
    el.innerHTML = `${svgIcon(iconName, 'gf-icon--md')}<span>${escapeHtml(message)}</span>`;
    stack.appendChild(el);

    // 控制最大同时显示数量
    const items = stack.querySelectorAll('.gf-toast:not(.is-closing)');
    if (items.length > 4) dismissToast(items[0]);

    const timer = window.setTimeout(() => dismissToast(el), duration);
    el.addEventListener('click', () => {
      window.clearTimeout(timer);
      dismissToast(el);
    });
  }

  export function dismissToast(el) {
    if (!el || el.classList.contains('is-closing')) return;
    el.classList.add('is-closing');
    window.setTimeout(() => el.remove(), 160);
  }

  export let dialogResolver = null;

  export async function openConfirmDialog({
    title = '确认操作',
    message = '确定要执行此操作吗？',
    target = '',
    confirmText = '确认',
    cancelText = '取消',
    tone = 'primary', // 'primary' | 'warn' | 'danger'
  }) {
    // 收编到全站唯一确认弹窗 #v7-confirm-dialog（动态导入避免静态模块环）
    const { askConfirm } = await import('../v7/08-dialogs.js');
    const body = target ? String(message || '') + '\n\n' + String(target) : String(message || '');
    return askConfirm({
      title,
      message: body,
      okText: confirmText,
      cancelText,
      tone: tone === 'danger' ? 'danger' : (tone === 'warn' ? 'warn' : 'primary'),
    });
  }

  export function closeConfirmDialog(accepted) {
    const dlg = $('v7-confirm-dialog');
    if (dlg && dlg.open) dlg.close(accepted ? 'ok' : 'cancel');
    else if (dialogResolver) {
      const r = dialogResolver;
      dialogResolver = null;
      r(Boolean(accepted));
    }
  }

  export function bindConfirmDialog() {
    // #dlg-confirm 已合并到 #v7-confirm-dialog，事件由 v7/10-events.js 统一处理
  }

  export async function copyToClipboard(text, okMessage = '已复制到剪贴板', feedbackEl = null) {
    const value = String(text ?? '');
    if (!value) return false;
    let ok = false;

    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(value);
        ok = true;
      } catch {
        ok = false;
      }
    }

    if (!ok) {
      try {
        const ta = document.createElement('textarea');
        ta.value = value;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        ta.style.pointerEvents = 'none';
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand('copy');
        ta.remove();
      } catch {
        ok = false;
      }
    }

    if (ok) {
      showToast(okMessage, 'ok', 2200);
      if (feedbackEl) flashActed(feedbackEl);
    } else {
      showToast('复制失败，请手动选中文本复制', 'error');
    }
    return ok;
  }
