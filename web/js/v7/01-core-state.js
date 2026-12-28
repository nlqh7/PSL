/* MC 开服台 v7 — 多实例信息架构：任务导航 / 当前实例切换 / 状态驱动概览 / 全部实例。
 * 仅使用现有后端接口；不修改后端、不操作真实世界与配置。 */
  export const $ = (s, r = document) => r.querySelector(s);
  export const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  export const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  export const icon = (name, cls = 'gf-icon') => `<svg class="${cls}" aria-hidden="true"><use href="#icon-${name}"></use></svg>`;

  export const MEM_PRESETS = [4, 6, 8, 12];
  export const VIEW_TITLES = {
    overview: '启动',
    invite: '邀请联机',
    backups: '世界与备份',
    mods: '模组管理',
    players: '玩家',
    config: '服务器规则',
    logs: '日志',
    instances: '全部实例',
    tools: '工具箱',
    guide: '使用指南',
  };
  export const NAV_ITEMS = [
    { view: 'overview', label: '启动', icon: 'overview' },
    { view: 'invite', label: '邀请联机', icon: 'invite' },
    { view: 'backups', label: '世界与备份', icon: 'backups', badge: 'backups' },
    { view: 'mods', label: '模组管理', icon: 'mods', badge: 'mods' },
    { view: 'players', label: '玩家', icon: 'players', badge: 'players' },
    { view: 'config', label: '服务器规则', icon: 'config', title: '服务器规则 · 编辑 server.properties（游戏规则与联机认证）' },
    { view: 'logs', label: '日志', icon: 'logs' },
  ];
  export const STATUS_LABEL = { stopped: '已停止', starting: '启动中', running: '运行中', stopping: '停止中' };

  export const S = {
    st: null,
    instances: null,
    memory: null,
    settings: null,
    mods: null,
    backups: [],
    players: null,
    logs: null,
    logsErr: '',
    apiError: '',
    view: 'overview',
    selMem: {},
    busy: { start: false, stop: false, backup: false, clean: false, switch: false, mods: false },
    actionError: '',
    pollCount: 0,
    polling: false,
    homeSig: '',
    sideSig: '',
    instSig: '',
    menuOpen: false,
    menuAnchor: null,
    menuIndex: -1,
    caps: null,
    wiz: { busy: false, result: null, stageId: '', sourcePath: '', error: '', form: null, success: null, lastMessage: '' },
    wizOpener: null,
    modalOpener: null,
    envOpener: null,
    confirmResolve: null,
  };

  /* ---------------- toast ---------------- */
  export function toast(msg, type = 'info', ms = 3200) {
    const stack = $('#v7-toasts');
    if (!stack) return;
    const el = document.createElement('div');
    el.className = 'v7-toast' + (type === 'error' ? ' is-error' : type === 'warn' ? ' is-warn' : type === 'ok' ? ' is-ok' : '');
    el.setAttribute('role', type === 'error' ? 'alert' : 'status');
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => el.remove(), ms);
  }

  /* ---------------- HTTP ---------------- */
  export async function apiGet(path) {
    const r = await fetch(path, { cache: 'no-store' });
    let j = null;
    try { j = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error((j && j.error) || `HTTP ${r.status}`);
    return j;
  }
  export async function apiPost(path, body) {
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    let j = null;
    try { j = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error((j && j.error) || `HTTP ${r.status}`);
    return j;
  }

  /* ---------------- 数据推导 ---------------- */
  export function instList() {
    if (S.instances && Array.isArray(S.instances.list)) return S.instances.list;
    if (S.st && Array.isArray(S.st.instances)) return S.st.instances;
    return [];
  }
  export function curInst() {
    const i = S.st && S.st.instance;
    return i && i.id ? i : null;
  }
  export function usableInfo() {
    const list = instList();
    const inst = curInst();
    if (!list.length || !inst) return { ok: false, reason: 'none', inst: null };
    const meta = (S.st && Array.isArray(S.st.instances) ? S.st.instances : []).find((x) => x && x.id === inst.id);
    if (meta && meta.exists === false) return { ok: false, reason: 'missing', inst };
    return { ok: true, reason: '', inst };
  }
  export function statusOf() {
    if (!S.st) return 'unknown';
    const st = S.st.status;
    if (STATUS_LABEL[st]) return st;
    return 'unknown';
  }
  export function viewStateKey() {
    if (S.apiError) return 'offline';
    if (!S.st) return 'unknown';
    const list = instList();
    const inst = curInst();
    if (!list.length || !inst) return 'none';
    const ui = usableInfo();
    if (!ui.ok && ui.reason === 'missing') return 'missing';
    const st = statusOf();
    if (st === 'unknown') return 'unknown';
    if (st === 'stopped' && isFailed()) return 'failed';
    return st;
  }
  export function topPillMeta() {
    if (S.view === 'instances') return { label: '全局视图', st: 'global' };
    const key = viewStateKey();
    const map = { offline: '后端失联', none: '未选择实例', missing: '目录缺失', unknown: '状态未知', failed: '启动失败' };
    return { label: map[key] || STATUS_LABEL[key] || '状态未知', st: key };
  }
  export function isFailed() {
    return statusOf() === 'stopped' && !!(S.st && String(S.st.error || '').trim());
  }
  export function selectedMem(inst) {
    const id = (inst && inst.id) || '__none';
    if (S.selMem[id] != null) return S.selMem[id];
    const n = Number(inst && inst.mem_gb);
    return Number.isFinite(n) && n > 0 ? n : 8;
  }
  export function memStatus() {
    return (S.memory && S.memory.status) || (S.st && S.st.memory) || null;
  }
  export function samePath(a, b) {
    if (!a || !b) return true;
    return String(a).replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase() === String(b).replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
  }
  export function primaryAddr() {
    const addrs = (S.st && Array.isArray(S.st.addresses)) ? S.st.addresses : [];
    if (!addrs.length) return null;
    const port = (S.st && S.st.port) || '25565';
    const a = addrs.find((x) => x && x.primary) || addrs[0];
    return a && a.ip ? { ip: a.ip, port: a.port || port, primary: true } : null;
  }
  export function metaLine(inst) {
    const parts = [];
    if (inst.pack) parts.push(inst.pack);
    if (inst.mc) parts.push(`Minecraft ${inst.mc}`);
    if (inst.loader) parts.push(inst.loader);
    const port = inst.port || (S.st && S.st.port) || '未读取';
    parts.push(`端口 ${port}`);
    return parts.join(' · ');
  }
  export function serverDirMismatch(inst) {
    const sd = S.settings && S.settings.server_dir;
    const idir = (inst && inst.dir) || (S.st && S.st.server_dir);
    if (!sd || !idir) return null;
    return samePath(sd, idir) ? null : { settingsDir: sd, instanceDir: idir };
  }
  export function startBlockReason(inst) {
    const isolated = !!(S.caps && S.caps.instance_isolation);
    if (!isolated && serverDirMismatch(inst)) {
      const m = serverDirMismatch(inst);
      return `当前运行中的后端未启用实例隔离，启动目录仍指向「${m.settingsDir}」，与当前实例目录不一致；已停用启动以免启动错误目录（重启客户端后端加载隔离能力后再使用）。`;
    }
    const java = (S.st && S.st.java_path) || '';
    if (!java) return '未配置 Java 运行时路径，无法启动。请到实例设置/环境配置检查后重试。';
    return '';
  }
  export function fmtUptime(sec) {
    if (sec == null || !Number.isFinite(Number(sec)) || Number(sec) < 0) return '--:--:--';
    const s = Math.floor(Number(sec));
    const p = (n) => String(n).padStart(2, '0');
    return `${p(Math.floor(s / 3600))}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
  }
  export function parseBool(v) {
    if (v === true || v === 'true') return true;
    if (v === false || v === 'false') return false;
    return null;
  }
