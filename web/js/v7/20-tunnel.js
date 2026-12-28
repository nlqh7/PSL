// v7 异地联机穿透卡：默认樱花穿透，完全在软件内对齐樱花官方启动器流程。
// 主流程：访问密钥登录 -> 隧道卡片列表（名称/节点/远程->本地/TCP/右上开关 + 新建/刷新）-> 公网连接地址直接复制。
// 其它线路（自建 frps / OpenFrp / 自定义 frpc）收进默认收起的高级抽屉，不占第一屏、不干扰小白。
// 分层职责：本文件只管状态、接口与 DOM 结构；视觉表现全部在 css/v7/09-pcl-clean.css 的 .vtn-* 区块。
import { apiGet, apiPost, esc, toast } from './01-core-state.js';
import { askConfirm } from './08-dialogs.js';
import { navTo } from './05-chrome-nav.js';
import { animateFold, updateFoldContent, softEnter } from './22-smooth-folds.js';

const escapeHtml = esc;
const GLOBE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18M12 3a15 15 0 0 0 0 18"/></svg>';
const EYE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>';
const EYE_OFF_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3l18 18M10.6 5.1A11 11 0 0 1 12 5c6.4 0 10 7 10 7a18 18 0 0 1-3.1 3.9M6.5 6.5C3.7 8.4 2 12 2 12s3.6 7 10 7c1.8 0 3.4-.5 4.7-1.2"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/></svg>';
const SHIELD_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l8 3v6c0 4.5-3.2 8.2-8 9-4.8-.8-8-4.5-8-9V6l8-3z"/><path d="M8.5 12l2.3 2.3 4.7-4.6"/></svg>';
const CHECK_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
const PLUS_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>';
const REFRESH_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/></svg>';

const SAKURA_HOME_URL = 'https://www.natfrp.com/user/';
const SAKURA_PROFILE_URL = 'https://www.natfrp.com/user/profile';
const SAKURA_TUNNELS_URL = 'https://www.natfrp.com/tunnel/';

// 默认只用 Sakura；其它线路保留在「其他线路」抽屉里，不摆在第一屏让用户纠结
const PROVIDERS = [
  { id: 'sakura', label: 'SakuraFrp（樱花穿透）', short: '樱花穿透', rec: true },
  { id: 'self', label: '自建 frps（自备公网服务器）', short: '自建 frps', rec: false },
  { id: 'openfrp', label: 'OpenFrp（第三方公益节点）', short: 'OpenFrp', rec: false },
  { id: 'custom', label: '自定义 frpc 配置（高级）', short: '自定义', rec: false },
];
function provMeta(id) { return PROVIDERS.find(p => p.id === id) || PROVIDERS[0]; }

const T = {
  snap: null, busy: false, open: false,
  providerTab: '', drawerSig: '', poller: null, loaded: false,
  editingKey: false, keyVisible: false, keyDraft: '', sakuraTokenDraft: '',
  sakuraList: null, sakuraAccount: null, sakuraNodes: [], sakuraAccountText: '',
  sakuraListBusy: false, sakuraListTried: false, sakuraListErr: '',
  loginBusy: false, loginErr: '',
  createOpen: false, createBusy: false, createErr: '', createDraftName: 'PSL-MC', createDraftNode: '0',
  showAllTuns: false, switchTid: '', switchAction: '', lastStartError: '', lastMode: '',
  logsOpen: false, drawerDirty: false, dismissedErrSig: '',
  // 上次写入各区域的 HTML 字符串：未变化绝不写 innerHTML（防点击闪烁/失焦/重播入场）
  _html: { banner: '', panel: '', bar: '', list: '', foot: '', drawer: '' },
};

export function getTunnelSnap() { return T.snap; }

async function copySafe(text, okMsg) {
  if (!text) return;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(text);
    else {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    toast(okMsg, 'ok');
  } catch (_) {
    toast('自动复制失败，请手动选中复制：' + text, 'err');
  }
}

async function openExternal(url) {
  try {
    await apiPost('/api/mods/open-url', { url });
  } catch (e) {
    toast('无法自动打开浏览器：' + ((e && e.message) || e), 'err');
  }
}

function localPort() {
  const sec = (T.snap && T.snap.security) || {};
  return sec.local_port || 25565;
}
function currentProxyId() {
  const c = (T.snap && T.snap.config) || {};
  return String(c.proxy_id || '');
}
function isRunningLike(st) { return st === 'running' || st === 'starting'; }

function buildRemoteInviteMsg(addr) {
  return `来一起玩 MC！公网地址：${addr}\n直接打开多人游戏 → 添加服务器，把上面这串地址粘进去就能进服（不用装任何内网穿透软件）。`;
}

function secStripHtml(port) {
  return `<div class="vtn-sec-strip">
    <span class="vtn-sec-item">${SHIELD_SVG}<span>密钥本机加密存储</span></span>
    <span class="vtn-sec-item">${CHECK_SVG}<span>仅映射游戏 TCP ${escapeHtml(port)}（不碰远程管理端口）</span></span>
    <span class="vtn-sec-item">${CHECK_SVG}<span>出站连接 · 无需开放防火墙或路由器端口</span></span>
  </div>`;
}

export async function refreshTunnelStatus(forceRender = true) {
  try {
    const r = await apiGet('/api/tunnel/status');
    const prevHasTok = !!(T.snap && T.snap.config && T.snap.config.has_token);
    T.snap = r;
    T.loaded = true;
    const c = r.config || {};
    if (prevHasTok && !c.has_token) {
      // 密钥被清空时同步清掉旧账号缓存，回到未登录页
      T.sakuraList = null; T.sakuraAccount = null; T.sakuraNodes = [];
      T.sakuraListTried = false; T.sakuraListErr = ''; T.editingKey = false;
      T.createOpen = false; T.lastStartError = '';
    }
    renderAll(false);
    try { window.__v7TunnelAddrSig = `${r.state}|${r.public_address || ''}`; } catch (_) {}

    // 已保存密钥且默认樱花：像樱花启动器一样自动登录拉取隧道列表（静默，失败才在列表处提示）
    if ((c.provider || 'sakura') === 'sakura' && c.has_token && !T.editingKey
        && !T.sakuraList && !T.sakuraListBusy && !T.sakuraListTried) {
      T.sakuraListTried = true;
      fetchSakuraTunnels({ silent: true });
    }
  } catch (_) {
    if (!T.snap) {
      T.snap = { state: 'off', config: { provider: 'sakura', has_token: false }, provider_label: 'SakuraFrp 樱花穿透' };
      renderAll(true);
    }
  }
}

function renderAll(force = false) {
  renderHeader();
  renderBanner(force);
  renderPanel(force);
  renderTuns(force);
  if (T.open) syncDrawer(false, false);
}

function renderHeader() {
  const card = document.getElementById('v7-tunnel-card');
  if (!card || !T.snap) return;
  const s = T.snap;
  const st = s.state || 'off';
  const c = s.config || {};
  const prov = c.provider || 'sakura';
  const meta = provMeta(prov);

  const sub = card.querySelector('#v7-tun-subtitle');
  if (sub) {
    let txt = '默认樱花节点中转 · 内置穿透核心，你和朋友都不用下载樱花软件';
    if (prov !== 'sakura') txt = `当前线路：${meta.label} · 点右侧「其他线路」可切回默认樱花穿透`;
    else if (st === 'running') txt = '异地联机隧道运行中 · 把下方公网地址发给朋友即可进服';
    else if (st === 'starting') txt = '正在连接樱花节点，稍等片刻即可拿到公网地址';
    else if (c.has_token && !T.editingKey) txt = '已连接樱花账号 · 拨动隧道开关即可开启，朋友无需安装任何软件';
    sub.textContent = txt;
  }

  const cfgBtn = card.querySelector('#v7-tun-btn-cfg');
  if (cfgBtn) {
    cfgBtn.textContent = T.open ? '收起设置' : '其他线路';
    cfgBtn.setAttribute('aria-expanded', T.open ? 'true' : 'false');
    cfgBtn.classList.toggle('is-open', T.open);
  }
  card.dataset.state = st;
}

function tunnelNameById(id) {
  if (!id || !Array.isArray(T.sakuraList)) return '';
  const hit = T.sakuraList.find(t => String(t.id) === String(id));
  return hit ? String(hit.name || '') : '';
}

function renderBanner(force = false) {
  const card = document.getElementById('v7-tunnel-card');
  if (!card || !T.snap) return;
  const el = card.querySelector('#v7-tun-banner');
  if (!el) return;
  const s = T.snap || { state: 'off', config: {} };
  const c = s.config || {};
  const st = s.state || 'off';
  const pub = s.public_address || '';
  const sec = s.security || {};
  const curPid = currentProxyId();
  const curTunName = tunnelNameById(curPid);
  const busyOn = T.busy && T.switchAction !== 'off' && !T.loginBusy;
  const showConn = (st === 'starting' || busyOn) && !(T.busy && T.switchAction === 'off');

  let html = '';
  let mode = '';
  if (st === 'running' && !(T.busy && T.switchAction === 'off')) {
    mode = 'running';
    html = `
      <div class="vtn-live-wrap">
        <div class="vtn-status is-ok">
          <span class="vtn-dot"></span>
          <strong>异地联机已开启</strong>
          ${curTunName ? `<span class="vtn-live-tname">隧道：${escapeHtml(curTunName)}</span>` : ''}
          ${sec.white_list ? '<span class="vtn-live-safe">白名单已保护</span>' : ''}
        </div>
        <div class="vtn-addr-card">
          <div class="vtn-addr-left">
            <span class="vtn-addr-label">公网连接地址（复制这串发给朋友就行）</span>
            <code class="vtn-addr-code">${pub ? escapeHtml(pub) : '正在获取公网地址…'}</code>
          </div>
          <div class="vtn-addr-btns">
            <button type="button" class="vtn-btn-primary" data-tun-act="copy-remote" ${pub ? '' : 'disabled'}>复制公网地址</button>
            <button type="button" class="vtn-btn-sub" data-tun-act="copy-invite" ${pub ? '' : 'disabled'}>复制邀请口令</button>
            <button type="button" class="vtn-btn-quiet" data-tun-act="stop-tunnel" ${T.busy ? 'disabled' : ''}>关闭</button>
          </div>
        </div>
        <p class="vtn-live-tip">朋友在 MC「多人游戏 → 添加服务器（或直接连接）」粘贴这串地址即可进服，<b>朋友不用安装任何软件</b>。当前隧道开关保持开启状态，拨掉开关或点上方「关闭」即可停止。</p>
        ${!s.mc_running ? `<div class="vtn-mc-off-tip"><span>MC 服务端还没启动，朋友暂时进不来。</span><button type="button" class="vtn-link" data-tun-act="go-start-server">去总览启动服务器</button></div>` : ''}
      </div>`;
  } else if (showConn) {
    mode = 'starting';
    html = `
      <div class="vtn-connect-box">
        <div class="vtn-status is-busy">
          <span class="vtn-dot is-pulse"></span>
          <strong>正在连接隧道，准备公网地址…</strong>
          ${curTunName ? `<span class="vtn-live-tname">${escapeHtml(curTunName)}</span>` : ''}
        </div>
        <p class="vtn-muted-line">内置穿透核心正在登录樱花节点并映射本地 TCP ${escapeHtml(localPort())}，通常 5–20 秒完成。连上后地址会直接显示在这里，请稍等片刻、不要频繁开关。</p>
      </div>`;
  } else if ((st === 'error' || T.lastStartError) && T.dismissedErrSig !== (st + '|' + (s.error || '') + '|' + (T.lastStartError || ''))) {
    mode = 'error';
    const errText = s.error || T.lastStartError || s.message || '请检查隧道与网络后重试';
    const keyRelated = /密钥|token|令牌|鉴权|冻结/i.test(errText);
    html = `
      <div class="vtn-err-wrap">
        <div class="vtn-status is-err">
          <span class="vtn-dot"></span>
          <strong>${st === 'error' ? '隧道连接未成功' : '这次开启未完成'}</strong>
        </div>
        <div class="vtn-err-box">${escapeHtml(errText)}</div>
        <div class="vtn-err-acts">
          <button type="button" class="vtn-btn-sub vtn-btn-compact" data-tun-act="retry-tunnel" ${T.busy ? 'disabled' : ''}>重试开启</button>
          ${keyRelated ? '<button type="button" class="vtn-btn-sub vtn-btn-compact" data-tun-act="edit-key">重新填写密钥</button>' : ''}
          <button type="button" class="vtn-link" data-tun-act="toggle-logs">${T.logsOpen ? '收起日志' : '查看底层日志'}</button>
          <button type="button" class="vtn-link vtn-guide-link" data-v7-act="open-guide" data-topic="connect">看解决步骤</button>
          <button type="button" class="vtn-link is-muted" data-tun-act="clear-err">收起提示</button>
        </div>
        ${T.logsOpen ? `<pre class="vtn-log-box">${escapeHtml((s.recent_log || []).join('\n') || '暂无更多日志输出（隧道可能在准备阶段就返回了错误，请直接看上方原因）')}</pre>` : ''}
      </div>`;
  }

  if (!html) {
    if (T._html.banner !== '') { el.innerHTML = ''; T._html.banner = ''; }
    T.lastMode = mode || T.lastMode;
    return;
  }
  const fullKey = mode + '|' + html;
  if (!force && fullKey === T._html.banner) return;
  const changed = fullKey !== T._html.banner;
  T._html.banner = fullKey;
  el.innerHTML = html;
  if (changed && mode === 'running' && T.lastMode !== 'running') softEnter(el, { y: -4, duration: 180 });
  T.lastMode = mode;
}

function updateStepHighlight() {
  const wrap = document.getElementById('v7-sak-steps');
  if (!wrap) return;
  const hasText = !!String(T.keyDraft || '').trim();
  const st1 = wrap.querySelector('[data-step="1"]');
  const st2 = wrap.querySelector('[data-step="2"]');
  const st3 = wrap.querySelector('[data-step="3"]');
  if (!st1 || !st2 || !st3) return;
  st1.classList.toggle('is-now', !hasText && !T.loginBusy);
  st1.classList.toggle('is-done', hasText || T.loginBusy);
  st2.classList.toggle('is-now', hasText || T.loginBusy);
  st2.classList.toggle('is-done', false);
  st3.classList.toggle('is-now', false);
  st3.classList.toggle('is-done', false);
}

function renderPanel(force = false) {
  const card = document.getElementById('v7-tunnel-card');
  if (!card || !T.snap) return;
  const el = card.querySelector('#v7-tun-panel');
  if (!el) return;

  const s = T.snap;
  const c = s.config || {};
  const st = s.state || 'off';
  const prov = c.provider || 'sakura';
  const meta = provMeta(prov);

  // 其它线路模式：保留明确入口与切回樱花按钮
  if (prov !== 'sakura') {
    const html = `<div class="vtn-nondefault">
      <div class="vtn-ready-row">
        <div class="vtn-ready-left">
          <div>
            <div class="vtn-ready-title">当前使用：${escapeHtml(meta.label)}</div>
            <div class="vtn-ready-sub">日常异地联机推荐默认「樱花穿透」：登录一次密钥，直接在下面选隧道开关。</div>
          </div>
        </div>
        <div class="vtn-nondefault-acts">
          <button type="button" class="vtn-btn-sub vtn-btn-compact" data-tun-act="toggle-generic" ${T.busy ? 'disabled' : ''}>${st === 'running' || st === 'starting' ? '关闭隧道' : '开启隧道'}</button>
          <button type="button" class="vtn-btn-sub vtn-btn-compact" data-tun-act="open-cfg">修改配置</button>
          <button type="button" class="vtn-btn-ghost-sm" data-tun-act="use-sakura">切回默认樱花</button>
        </div>
      </div>
      ${secStripHtml(localPort())}
    </div>`;
    const key = 'other|' + html;
    if (force || key !== T._html.panel) { T._html.panel = key; el.innerHTML = html; }
    return;
  }

  const showLogin = !c.has_token || T.editingKey;
  if (!showLogin) {
    // 直接检查真实 DOM 是否清空，不能只信缓存变量（登录成功切换视图时必须彻底移除登录表单）
    if (el.firstChild) el.innerHTML = '';
    T._html.panel = '';
    return;
  }

  // 后台轮询绝不打断用户正在输入的密钥框；显式点击（登录中/报错/取消）才允许强制刷新
  const ae = document.activeElement;
  if (!force && ae && el.contains(ae) && ae.id === 'v7-sak-inline-token') {
    updateStepHighlight();
    return;
  }

  const eyeType = T.keyVisible ? 'text' : 'password';
  const eyeIcon = T.keyVisible ? EYE_OFF_SVG : EYE_SVG;
  const html = `
    <div class="vtn-login-wrap">
      <div class="vtn-steps" id="v7-sak-steps">
        <div class="vtn-step" data-step="1"><b>1</b><span>官网复制访问密钥</span></div>
        <i class="vtn-step-arrow">→</i>
        <div class="vtn-step" data-step="2"><b>2</b><span>粘贴并点「登录」</span></div>
        <i class="vtn-step-arrow">→</i>
        <div class="vtn-step" data-step="3"><b>3</b><span>开隧道开关，发地址给朋友</span></div>
      </div>

      <div class="vtn-login-label-row">
        <label class="vtn-login-label" for="v7-sak-inline-token">访问密钥</label>
        ${c.has_token && T.editingKey ? '<span class="vtn-login-keep">粘贴新密钥并登录成功才会替换已保存的密钥</span>' : ''}
      </div>
      <div class="vtn-login-row">
        <div class="vtn-pass-wrap">
          <input id="v7-sak-inline-token" class="gf-input vtn-key-input" type="${eyeType}" autocomplete="off" spellcheck="false" placeholder="粘贴樱花「访问密钥」（不是账号登录密码）" value="${escapeHtml(T.keyDraft || '')}">
          <button type="button" class="vtn-eye-btn" data-tun-act="sakura-eye" title="${T.keyVisible ? '隐藏密钥' : '显示密钥'}" aria-label="${T.keyVisible ? '隐藏密钥' : '显示密钥'}">${eyeIcon}</button>
        </div>
        <button type="button" class="vtn-btn-primary vtn-login-btn" data-tun-act="sakura-login" ${T.loginBusy ? 'disabled' : ''}>${T.loginBusy ? '登录中…' : '登录'}</button>
        <button type="button" class="vtn-btn-sub" data-tun-act="sakura-open-home">去官网复制密钥 ↗</button>
        ${c.has_token && T.editingKey ? '<button type="button" class="vtn-btn-sub" data-tun-act="cancel-edit-key">取消</button>' : ''}
      </div>
      ${T.loginErr ? `<div class="vtn-err-box vtn-login-err">${escapeHtml(T.loginErr)}</div>` : ''}

      <div class="vtn-guide-box">
        <div class="vtn-guide-head">
          <div class="vtn-guide-title">密钥去哪复制？就 3 步：</div>
          <button type="button" class="vtn-link vtn-guide-link" data-v7-act="open-guide" data-topic="connect">完整联机攻略与排错 →</button>
        </div>
        <div class="vtn-guide-grid">
          <div class="vtn-guide-item">
            <span class="vtn-guide-num">1</span>
            <div class="vtn-guide-txt"><b>打开樱花管理面板</b><p>点上方「去官网复制密钥」直达。没有账号就在官网免费注册；用国内节点前需要先在官网完成实名认证。</p></div>
          </div>
          <div class="vtn-guide-item">
            <span class="vtn-guide-num">2</span>
            <div class="vtn-guide-txt"><b>点「查看访问密钥」</b><p>登录后在首页「账号信息」旁边点「查看访问密钥」，复制出现的那串字符（不是登录密码）。</p></div>
          </div>
          <div class="vtn-guide-item">
            <span class="vtn-guide-num">3</span>
            <div class="vtn-guide-txt"><b>粘贴回来点「登录」</b><p>登录后下面会列出你的隧道：没有就点「新建隧道」，有就拨右侧开关，最后点「复制公网地址」发给朋友。</p></div>
          </div>
        </div>
      </div>

      <p class="vtn-fact-note">樱花规则说明：国内节点按官方规定需完成实名认证（官网按指引办理），免费账户有带宽与隧道数量限制。登录、建隧道、开关和拿地址都在本软件内完成，<b>不用下载樱花启动器</b>。</p>
      ${secStripHtml(localPort())}
    </div>`;
  // 缓存键只含结构性状态：打字草稿与眼睛显隐原地改 input，绝不触发 innerHTML 重建（彻底防失焦/闪框）
  const fullKey = 'login|' + (c.has_token ? 1 : 0) + '|' + (T.editingKey ? 1 : 0) + '|' + (T.loginBusy ? 1 : 0) + '|' + (T.loginErr || '');
  if (!force && fullKey === T._html.panel) {
    updateStepHighlight();
    return;
  }
  const wasLogin = T._html.panel.startsWith('login|');
  T._html.panel = fullKey;
  el.innerHTML = html;
  updateStepHighlight();
  if (!wasLogin) softEnter(el, { y: -3, duration: 160 });
}

function remotePortOf(t) {
  const r = String(t.remote || '').trim();
  if (r.includes(':')) {
    const tail = r.split(':').pop();
    if (/^\d+$/.test(tail)) return tail;
  }
  if (/^\d+$/.test(r)) return r;
  const m = String(t.public_address || '').match(/:(\d+)$/);
  return m ? m[1] : (r || '随机');
}

function skeletonListHtml() {
  const card = `
    <div class="vtn-tcard vtn-skel-card" aria-hidden="true">
      <span class="vtn-tc-main">
        <span class="vtn-tc-row1"><span class="vtn-skel-line is-title"></span></span>
        <span class="vtn-tc-row2"><span class="vtn-skel-line is-sub"></span></span>
      </span>
      <span class="vtn-skel-switch"></span>
    </div>`;
  return `<div class="vtn-tlist-grid">${card + card}</div>`;
}

function sortedTcpTunnels(list) {
  const curPid = currentProxyId();
  const st = (T.snap && T.snap.state) || 'off';
  const activeHere = isRunningLike(st) ? curPid : '';
  const score = (t) => {
    const id = String(t.id);
    if (id === activeHere && activeHere) return 0;
    if (id === curPid && curPid) return 1;
    if (t.matches_port && !t.online) return 2;
    if (t.matches_port) return 3;
    if (!t.online) return 4;
    return 5;
  };
  return list.filter(t => String(t.type).toLowerCase() === 'tcp').slice().sort((a, b) => {
    const d = score(a) - score(b);
    if (d !== 0) return d;
    return String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN');
  });
}

function renderTuns(force = false) {
  const card = document.getElementById('v7-tunnel-card');
  if (!card || !T.snap) return;
  const wrap = card.querySelector('#v7-tun-tuns');
  if (!wrap) return;

  const c = T.snap.config || {};
  const prov = c.provider || 'sakura';
  const show = prov === 'sakura' && c.has_token && !T.editingKey;
  wrap.hidden = !show;
  if (!show) return;

  renderBar(force);
  syncCreateFold(force, false);
  renderTunList(force);
  renderTunFoot(force);
}

function renderBar(force = false) {
  const bar = document.getElementById('v7-tun-bar');
  if (!bar || !T.snap) return;
  const acc = T.sakuraAccount || {};
  const metaParts = [];
  if (acc.group_name) metaParts.push(acc.group_name);
  if (acc.speed) metaParts.push(`限速 ${acc.speed}`);
  const infoLeft = acc.name
    ? `<span class="vtn-acct-dot"></span><span>已登录 <b>${escapeHtml(acc.name)}</b>${metaParts.length ? ` · ${escapeHtml(metaParts.join(' · '))}` : ''}</span>`
    : `<span class="vtn-acct-dot"></span><span>已保存樱花密钥${metaParts.length ? ` · ${escapeHtml(metaParts.join(' · '))}` : ''}</span>`;

  const countTxt = Array.isArray(T.sakuraList) ? `（${T.sakuraList.filter(t => String(t.type).toLowerCase() === 'tcp').length}）` : '';
  const html = `
    <div class="vtn-acct-line">
      <div class="vtn-acct-left">${infoLeft}</div>
      <button type="button" class="vtn-link" data-tun-act="edit-key">更换密钥</button>
    </div>
    <div class="vtn-tuns-head">
      <div class="vtn-tuns-title">隧道<span class="vtn-tuns-count">${escapeHtml(countTxt)}</span><span class="vtn-tuns-hint">点开右侧开关即可开启/停止</span></div>
      <div class="vtn-tuns-tools">
        <button type="button" class="vtn-tool-btn ${T.createOpen ? 'is-active' : ''}" data-tun-act="toggle-create" aria-expanded="${T.createOpen ? 'true' : 'false'}">${PLUS_SVG}<span>${T.createOpen ? '收起新建' : '新建隧道'}</span></button>
        <button type="button" class="vtn-tool-icon ${T.sakuraListBusy ? 'is-spin' : ''}" data-tun-act="sakura-tunnels" title="刷新隧道列表" aria-label="刷新隧道列表" ${T.sakuraListBusy ? 'disabled' : ''}>${REFRESH_SVG}</button>
      </div>
    </div>`;
  const key = [T.sakuraListBusy ? 1 : 0, T.createOpen ? 1 : 0, T.sakuraList ? T.sakuraList.length : -1, acc.name || '', acc.group_name || '', acc.speed || ''].join('|');
  if (!force && key === T._html.bar) return;
  T._html.bar = key;
  bar.innerHTML = html;
}

function syncCreateFold(force = false, userExplicit = false) {
  const fold = document.getElementById('v7-tun-create-fold');
  if (!fold || !T.snap) return;

  const nodes = Array.isArray(T.sakuraNodes) ? T.sakuraNodes : [];
  const curNode = String(T.createDraftNode || '0');
  const opts = [`<option value="0" ${curNode === '0' ? 'selected' : ''}>自动选择（推荐：内地低延迟可用节点）</option>`]
    .concat(nodes.map(n => `<option value="${escapeHtml(n.id)}" ${curNode === String(n.id) ? 'selected' : ''}>${escapeHtml(n.label || n.name)}${n.mainland ? ' · 内地' : ''}</option>`)).join('');

  const innerHtml = `
    <div class="vtn-create-box">
      <div class="vtn-create-head">
        <b>新建 MC 专用 TCP 隧道</b>
        <span>本地固定指向 <code>127.0.0.1:${escapeHtml(localPort())}</code>，公网端口自动分配，建好后拨它的开关就能用</span>
      </div>
      <div class="vtn-create-grid">
        <label class="vtn-cfield">
          <span>节点选择</span>
          <select id="v7-create-node" class="gf-input">${opts}</select>
        </label>
        <label class="vtn-cfield">
          <span>隧道名称</span>
          <input id="v7-create-name" class="gf-input" type="text" maxlength="40" spellcheck="false" value="${escapeHtml(T.createDraftName || 'PSL-MC')}" placeholder="例如 PSL-MC">
        </label>
      </div>
      ${T.createErr ? `<div class="vtn-err-box">${escapeHtml(T.createErr)}</div>` : ''}
      <div class="vtn-create-acts">
        <button type="button" class="vtn-btn-primary" data-tun-act="create-tunnel" ${T.createBusy ? 'disabled' : ''}>${T.createBusy ? '正在创建…' : '立即创建'}</button>
        <button type="button" class="vtn-btn-sub" data-tun-act="sakura-open-tunnels">去官网手动建 ↗</button>
        <span class="vtn-create-tip">若提示需要实名或数量达上限，按提示到樱花官网处理后重试</span>
      </div>
    </div>`;

  const sig = [nodes.length, T.createBusy ? 1 : 0, T.createErr || '', localPort(), curNode, T.createDraftName || ''].join('|');
  const ae = document.activeElement;
  const focusInFold = !!(ae && fold.contains(ae));
  if (fold.__createSig !== sig) {
    // 输入中且非显式动作：只记下目标签名不打断光标，等失焦/点击时再同步
    if (focusInFold && !userExplicit) {
      T.createPendingSig = sig;
    } else {
      const isOpen = fold.dataset.foldOpen === '1';
      updateFoldContent(fold, innerHtml, { animate: isOpen && fold.firstElementChild && fold.firstElementChild.innerHTML !== '' });
      fold.__createSig = sig;
      T.createPendingSig = null;
    }
  }
  if (userExplicit || fold.dataset.foldOpen !== (T.createOpen ? '1' : '0')) {
    animateFold(fold, T.createOpen);
  }
}

function renderTunList(force = false) {
  const el = document.getElementById('v7-tun-list');
  if (!el || !T.snap) return;

  const st = T.snap.state || 'off';
  const curPid = currentProxyId();
  let html = '';

  if (!T.sakuraList) {
    if (T.sakuraListBusy || !T.sakuraListTried) {
      html = skeletonListHtml() + (T.sakuraListErr ? '' : `<p class="vtn-list-loading-tip">正在从樱花读取你的账号隧道…</p>`);
      if (T.sakuraListBusy) {
        // 骨架屏轻微呼吸过渡，无白蒙版、不闪跳
      }
    }
    if (!html || (!T.sakuraListBusy && T.sakuraListErr)) {
      html = `
        <div class="vtn-empty-box">
          <div class="vtn-empty-title">暂时没读到隧道列表</div>
          <p class="vtn-empty-sub">${escapeHtml(T.sakuraListErr || '网络请求未完成，点下方按钮重试。')}</p>
          <div class="vtn-empty-acts">
            <button type="button" class="vtn-btn-sub vtn-btn-compact" data-tun-act="sakura-tunnels" ${T.sakuraListBusy ? 'disabled' : ''}>重新读取</button>
            <button type="button" class="vtn-link" data-tun-act="edit-key">更换访问密钥</button>
          </div>
        </div>`;
    }
  } else {
    const all = T.sakuraList;
    const tcpList = sortedTcpTunnels(all);
    const otherCount = all.length - tcpList.length;
    const showList = T.showAllTuns ? tcpList : tcpList.slice(0, 4);

    if (!tcpList.length) {
      html = `
        <div class="vtn-empty-box">
          <div class="vtn-empty-title">${all.length ? `账号下的 ${all.length} 条隧道都不是 TCP 类型` : '你的樱花账号下还没有隧道'}</div>
          <p class="vtn-empty-sub">MC Java 版联机需要 <b>TCP</b> 隧道（HTTP/UDP 隧道连不了游戏）。直接点下方按钮在这里建一条，不用去网页操作。</p>
          <div class="vtn-empty-acts">
            <button type="button" class="vtn-btn-primary vtn-btn-compact" data-tun-act="open-create">新建 MC 隧道</button>
            <button type="button" class="vtn-btn-sub vtn-btn-compact" data-tun-act="sakura-open-tunnels">去官网隧道列表 ↗</button>
          </div>
        </div>`;
    } else {
      const cardsHtml = showList.map(t => {
        const id = String(t.id);
        const isCur = id === curPid;
        const isLiveHere = isRunningLike(st) && isCur;
        const turningThis = String(T.switchTid || '') === id && T.switchTid !== '';
        const switchOn = turningThis ? (T.switchAction === 'on') : isLiveHere;

        let tagHtml = '';
        if (isLiveHere && st === 'running') tagHtml = '<span class="vtn-tc-tag is-live">● 运行中</span>';
        else if (isLiveHere && st === 'starting') tagHtml = '<span class="vtn-tc-tag is-busy">连接中…</span>';
        else if (turningThis && T.switchAction === 'on') tagHtml = '<span class="vtn-tc-tag is-busy">准备中…</span>';
        else if (t.online) tagHtml = '<span class="vtn-tc-tag is-online-else" title="这条隧道当前在其它客户端/设备上已在线，重复开启可能冲突">已在别处运行</span>';
        else if (t.matches_port) tagHtml = '<span class="vtn-tc-tag is-fit">适合本机端口</span>';

        const rport = remotePortOf(t);
        return `
          <button type="button" class="vtn-tcard${switchOn ? ' is-on' : ''}${isCur ? ' is-cur' : ''}" data-tun-act="toggle-tunnel" data-tid="${escapeHtml(id)}" aria-pressed="${switchOn ? 'true' : 'false'}" title="${switchOn ? '点击停止这条异地隧道' : '点击开启这条异地隧道（朋友用公网地址连接）'}">
            <span class="vtn-tc-main">
              <span class="vtn-tc-row1"><span class="vtn-tc-name">${escapeHtml(t.name || ('隧道 ' + id))}</span>${tagHtml}</span>
              <span class="vtn-tc-row2"><span class="vtn-tc-node-name">${escapeHtml(t.node_label || t.node_name || '')}</span><i class="vtn-tc-sep">·</i><span class="vtn-tc-map"><b>${escapeHtml(rport)}</b><i>→</i>${escapeHtml(t.local_ip || '127.0.0.1')}:${escapeHtml(t.local_port || '')}</span><span class="vtn-tc-type">TCP</span></span>
            </span>
            <span class="vtn-switch${switchOn ? ' is-on' : ''}" aria-hidden="true"><span class="vtn-switch-thumb"></span></span>
          </button>`;
      }).join('');

      html = `<div class="vtn-tlist-grid">${cardsHtml}</div>`;
      if (T.sakuraListErr) {
        html = `<div class="vtn-refresh-warn">刚才刷新列表未成功（${escapeHtml(T.sakuraListErr)}），下方显示的是上次读到的隧道。</div>` + html;
      }
    }
    T._otherCount = otherCount;
    T._tcpTotal = tcpList.length;
  }

  if (T.sakuraList) {
    T._otherCount = T.sakuraList.length - sortedTcpTunnels(T.sakuraList).length;
    T._tcpTotal = sortedTcpTunnels(T.sakuraList).length;
  } else {
    T._otherCount = 0;
    T._tcpTotal = 0;
  }

  const htmlKey = String(html);
  if (!force && htmlKey === T._html.list) return;
  const firstPaint = T._html.list === '';
  T._html.list = htmlKey;
  el.innerHTML = html;
  if (firstPaint && T.sakuraList) softEnter(el, { y: -3, duration: 150 });
}

function renderTunFoot(force = false) {
  const el = document.getElementById('v7-tun-list-foot');
  if (!el) return;
  let html = '';
  const total = T._tcpTotal || 0;
  const other = T._otherCount || 0;
  const leftParts = [];
  if (total > 4) {
    leftParts.push(`<button type="button" class="vtn-link" data-tun-act="show-all-tuns">${T.showAllTuns ? '收起多余隧道' : `显示其余 ${total - 4} 条 TCP 隧道`}</button>`);
  }
  if (other > 0) leftParts.push(`<span class="vtn-foot-note">另有 ${other} 条非 TCP 隧道未显示</span>`);
  if (leftParts.length) {
    html = `<div class="vtn-tlist-foot-in"><div class="vtn-tlist-foot-l">${leftParts.join('<span class="vtn-foot-sep">·</span>')}</div><span class="vtn-foot-note">内置穿透核心直连樱花节点 · 无需安装樱花启动器</span></div>`;
  }
  if (!force && html === T._html.foot) return;
  T._html.foot = html;
  el.innerHTML = html;
}

/* ---------------- 高级抽屉（默认收起，保留自建/OpenFrp/自定义/手动指定隧道 ID 全部能力） ---------------- */
function sakuraPanelHtml(c) {
  const selId = String(c.proxy_id || '');
  let listHtml = '';
  if (T.sakuraList) {
    const list = Array.isArray(T.sakuraList) ? T.sakuraList : [];
    if (list.length) {
      listHtml = `<div class="vtn-tun-list-wrap">
        <label class="v7-tf-label" for="v7-tf-sakura-id">手动指定隧道 ID（日常直接在上方卡片开关即可，无需指定）</label>
        <select id="v7-tf-sakura-id" class="gf-input">
          <option value="" ${!selId ? 'selected' : ''}>自动匹配本地 TCP ${escapeHtml(localPort())} 端口隧道</option>
          ${list.map(t => {
            const id = String(t.id || '');
            const label = `${t.name || ('隧道 ' + id)} · ${t.node_name || ''} · 本地 TCP ${t.local_port || '-'}${t.matches_port ? '（端口匹配）' : ''}`;
            return `<option value="${escapeHtml(id)}" ${selId === id ? 'selected' : ''}>${escapeHtml(label)}</option>`;
          }).join('')}
        </select>
      </div>`;
    }
  }
  return `
    <div class="vtn-panel-note">日常直接用主界面的「登录 → 隧道开关」即可。这里用于手动指定隧道 ID、彻底清空已保存密钥或排查。</div>
    <div class="v7-tf-field">
      <label class="v7-tf-label" for="v7-tf-token">樱花访问密钥</label>
      <input id="v7-tf-token" class="gf-input" type="password" autocomplete="off" spellcheck="false" placeholder="${c.has_token ? '已加密保存（留空保持原密钥不变）' : '粘贴樱花官网「访问密钥」'}" value="${escapeHtml(T.sakuraTokenDraft || '')}">
      <div class="v7-tf-tip">密钥仅发送给樱花官方接口（api.natfrp.com），在本机以 Windows DPAPI 加密保存。</div>
    </div>
    <div class="vtn-btn-line">
      <button type="button" class="vtn-btn-sub vtn-btn-compact" data-tun-act="sakura-tunnels" ${T.sakuraListBusy ? 'disabled' : ''}>${T.sakuraListBusy ? '正在读取…' : '测试并读取隧道'}</button>
      <button type="button" class="vtn-btn-sub vtn-btn-compact" data-tun-act="sakura-open-profile">去官网用户信息页 ↗</button>
      ${c.has_token ? '<button type="button" class="vtn-btn-ghost-sm" data-tun-act="clear-token">退出并清除已存密钥</button>' : ''}
    </div>
    ${listHtml}
    <input type="hidden" id="v7-tf-proxy-id" value="${escapeHtml(selId)}">
  `;
}

function otherPanelHtml(p, c) {
  const extraFrpc = `<div class="v7-tf-field">
      <label class="v7-tf-label" for="v7-tf-frpc-path">frpc 路径（留空用软件内置核心）</label>
      <input id="v7-tf-frpc-path" class="gf-input" type="text" spellcheck="false" value="${escapeHtml(c.frpc_path || '')}" placeholder="默认留空即可">
    </div>
    <div class="v7-tf-field">
      <label class="v7-tf-label" for="v7-tf-extra">额外 frpc 启动参数（一般留空）</label>
      <input id="v7-tf-extra" class="gf-input" type="text" spellcheck="false" value="${escapeHtml(c.extra_args || '')}" placeholder="例如 --log_level=info">
    </div>`;
  if (p === 'self') {
    return `
      <div class="vtn-panel-note">适合你自己（或朋友）有一台带公网 IP 的服务器、且已经在上面跑好 frps 的情况。普通玩家用默认「樱花穿透」更省事。</div>
      <div class="vtn-grid2">
        <div class="v7-tf-field"><label class="v7-tf-label" for="v7-tf-addr">frps 服务器地址</label><input id="v7-tf-addr" class="gf-input" type="text" spellcheck="false" placeholder="公网 IP 或域名" value="${escapeHtml(c.server_addr || '')}"></div>
        <div class="v7-tf-field"><label class="v7-tf-label" for="v7-tf-sport">frps 通信端口</label><input id="v7-tf-sport" class="gf-input" type="number" min="1" max="65535" value="${escapeHtml(c.server_port || 7000)}"></div>
      </div>
      <div class="vtn-grid2">
        <div class="v7-tf-field"><label class="v7-tf-label" for="v7-tf-rport">公网映射端口</label><input id="v7-tf-rport" class="gf-input" type="number" min="1" max="65535" value="${escapeHtml(c.remote_port || localPort())}"></div>
        <div class="v7-tf-field"><label class="v7-tf-label">本机游戏端口</label><div class="vtn-static-val">TCP ${escapeHtml(localPort())}（跟随服务端配置）</div></div>
      </div>
      <div class="v7-tf-field"><label class="v7-tf-label" for="v7-tf-token">frps 连接令牌（token）</label><input id="v7-tf-token" class="gf-input" type="password" autocomplete="off" spellcheck="false" placeholder="${c.has_token ? '已加密保存（留空不修改）' : '与服务器 frps 配置的 token 一致'}" value=""></div>
      ${extraFrpc}
      <div class="vtn-btn-line">
        <button type="button" class="vtn-btn-sub vtn-btn-compact" data-tun-act="firewall">放行局域网防火墙（仅限同网段直连）</button>
        <span class="vtn-foot-note">走 frp 隧道本身无需开入站防火墙，此项仅用于同 Wi-Fi 朋友直连</span>
      </div>`;
  }
  if (p === 'openfrp') {
    return `
      <div class="vtn-panel-note">第三方公益线路，有自己的账号体系与客户端规则，需在下方指定 OpenFrpc 程序路径；一般建议直接用默认樱花穿透。</div>
      <div class="vtn-grid2">
        <div class="v7-tf-field"><label class="v7-tf-label" for="v7-tf-utoken">OpenFrp 用户令牌</label><input id="v7-tf-utoken" class="gf-input" type="password" autocomplete="off" value="" placeholder="${c.has_user_token ? '已保存（留空不修改）' : 'OpenFrp 后台获取'}"></div>
        <div class="v7-tf-field"><label class="v7-tf-label" for="v7-tf-proxy-id">隧道 ID</label><input id="v7-tf-proxy-id" class="gf-input" type="text" inputmode="numeric" value="${escapeHtml(c.proxy_id || '')}" placeholder="纯数字 ID"></div>
      </div>
      ${extraFrpc}`;
  }
  return `
    <div class="vtn-panel-note">完全由你提供一份现成的 frpc 配置文件（.toml / .ini），软件只负责拉起与停止内置核心。请确认文件内只映射游戏端口。</div>
    <div class="v7-tf-field"><label class="v7-tf-label" for="v7-tf-cfgfile">frpc 配置文件完整路径</label><input id="v7-tf-cfgfile" class="gf-input" type="text" spellcheck="false" value="${escapeHtml(c.config_file || '')}" placeholder="例如 D:\\frp\\frpc.toml"></div>
    <input type="hidden" id="v7-tf-frpc-path" value="${escapeHtml(c.frpc_path || '')}">`;
}

function drawerContentHtml() {
  const c = (T.snap && T.snap.config) || {};
  const active = T.providerTab || c.provider || 'sakura';
  const curP = provMeta(active);
  return `
    <div class="vtn-seg" role="tablist" aria-label="穿透线路选择">
      ${PROVIDERS.map(p => `<button type="button" role="tab" aria-selected="${p.id === active}" class="vtn-seg-btn ${p.id === active ? 'is-active' : ''}" data-tun-act="prov-tab" data-prov="${p.id}">${escapeHtml(p.short)}${p.rec ? '<span class="vtn-seg-rec">默认</span>' : ''}</button>`).join('')}
    </div>
    <div class="vtn-fields" data-provider="${curP.id}">
      ${curP.id === 'sakura' ? sakuraPanelHtml(c) : otherPanelHtml(curP.id, c)}
    </div>
    <div class="vtn-drawer-foot">
      <span class="vtn-foot-note">${curP.id === 'sakura' ? '出站连接 · 无需放行防火墙，也不改路由器设置' : '配置加密保存在本机，保存后点开关生效'}</span>
      <button type="button" class="vtn-btn-primary vtn-btn-compact" data-tun-act="save">保存设置</button>
    </div>`;
}

function syncDrawer(force, smoothHeight, userExplicit = false) {
  const d = document.getElementById('v7-tun-drawer');
  if (!d || !T.snap) return;

  const ae = document.activeElement;
  const focusInField = !!(ae && d.contains(ae) && (ae.tagName === 'INPUT' || ae.tagName === 'SELECT' || ae.tagName === 'TEXTAREA'));
  if (!userExplicit && (focusInField || T.drawerDirty)) return;
  if (userExplicit && focusInField) { try { ae.blur(); } catch (_) {} }

  const c = T.snap.config || {};
  const active = T.providerTab || c.provider || 'sakura';
  const sig = [active, c.has_token, c.has_user_token, c.server_addr || '', c.server_port || '', c.remote_port || '',
    c.proxy_id || '', c.frpc_path || '', c.config_file || '', c.extra_args || '', T.sakuraListBusy ? 1 : 0,
    T.sakuraList ? JSON.stringify(T.sakuraList) : 'none', T.sakuraTokenDraft ? 'draft' : ''].join('|');
  if (!force && sig === T.drawerSig) return;
  T.drawerSig = sig;

  const html = drawerContentHtml();
  if (!d.firstElementChild) {
    d.innerHTML = `<div class="vtn-drawer-inner">${html}</div>`;
  } else {
    const isOpen = d.dataset.foldOpen === '1';
    updateFoldContent(d, html, { animate: !!(smoothHeight && isOpen) });
  }
}

async function openDrawer(toggle) {
  const next = typeof toggle === 'boolean' ? toggle : !T.open;
  if (next === T.open) return;
  T.open = next;
  renderHeader();
  const d = document.getElementById('v7-tun-drawer');
  if (!d) return;
  if (next) {
    T.providerTab = ((T.snap && T.snap.config) || {}).provider || 'sakura';
    T.drawerDirty = false;
    if (T.editingKey) {
      T.editingKey = false; T.keyDraft = ''; T.loginErr = '';
      renderPanel(true);
      renderTuns(true);
    }
    syncDrawer(true, false, true);
    animateFold(d, true);
  } else {
    animateFold(d, false);
  }
}

function collectForm(prov) {
  const payload = { provider: prov };
  const setStr = (id, key) => { const el = document.getElementById(id); if (el) payload[key] = el.value.trim(); };
  const setNum = (id, key) => { const el = document.getElementById(id); if (el && el.value !== '') payload[key] = parseInt(el.value, 10); };
  if (prov === 'sakura') {
    setStr('v7-tf-token', 'token');
    const sel = document.getElementById('v7-tf-sakura-id');
    if (sel) payload.proxy_id = sel.value.trim();
    else setStr('v7-tf-proxy-id', 'proxy_id');
  } else if (prov === 'self') {
    setStr('v7-tf-addr', 'server_addr');
    setNum('v7-tf-sport', 'server_port');
    setNum('v7-tf-rport', 'remote_port');
    setStr('v7-tf-token', 'token');
    setStr('v7-tf-frpc-path', 'frpc_path');
    setStr('v7-tf-extra', 'extra_args');
  } else if (prov === 'openfrp') {
    setStr('v7-tf-utoken', 'user_token');
    setStr('v7-tf-proxy-id', 'proxy_id');
    setStr('v7-tf-frpc-path', 'frpc_path');
  } else {
    setStr('v7-tf-cfgfile', 'config_file');
    setStr('v7-tf-frpc-path', 'frpc_path');
  }
  return payload;
}

async function saveFormOnly(overrides = {}, provOverride) {
  const prov = provOverride || T.providerTab || ((T.snap && T.snap.config) || {}).provider || 'sakura';
  const payload = { ...collectForm(prov), ...overrides };
  const r = await apiPost('/api/tunnel/save', payload);
  if (!r.ok) { toast(r.error || '保存线路设置失败', 'err'); return null; }
  T.drawerDirty = false;
  if (payload.token) { T.sakuraTokenDraft = ''; T.keyDraft = ''; }
  await refreshTunnelStatus(true);
  return r;
}

function applySakuraListResponse(r, updateSnapProxy = true) {
  T.sakuraList = Array.isArray(r.tunnels) ? r.tunnels : [];
  T.sakuraAccount = r.account || null;
  if (Array.isArray(r.creatable_nodes)) T.sakuraNodes = r.creatable_nodes;
  T.sakuraListErr = '';
  const acc = r.account || {};
  const parts = [];
  if (acc.name) parts.push(acc.name);
  if (acc.group_name) parts.push(acc.group_name);
  if (acc.speed) parts.push(acc.speed);
  T.sakuraAccountText = parts.join(' · ');
  if (updateSnapProxy && r.proxy_id !== undefined && T.snap && T.snap.config && !T.busy && !T.switchTid) {
    T.snap.config.proxy_id = String(r.proxy_id || '');
  }
}

async function fetchSakuraTunnels({ silent = false } = {}) {
  if (T.sakuraListBusy) return;
  T.sakuraListBusy = true;
  T.sakuraListTried = true;
  if (T.open) syncDrawer(true, false, !silent);
  renderBar(false);
  renderTunList(false);
  try {
    const drawerTokEl = document.getElementById('v7-tf-token');
    const draft = (drawerTokEl && drawerTokEl.value.trim()) || '';
    const r = await apiPost('/api/tunnel/sakura/tunnels', { token: draft });
    if (!r.ok) {
      T.sakuraListErr = r.error || '读取樱花隧道列表失败';
      if (!silent) toast(T.sakuraListErr, 'err');
    } else {
      applySakuraListResponse(r, true);
      if (!silent) toast(`隧道列表已刷新${T.sakuraAccountText ? '：' + T.sakuraAccountText : ''}`, 'ok');
    }
  } catch (e) {
    T.sakuraListErr = '读取隧道失败：' + ((e && e.message) || e);
    if (!silent) toast(T.sakuraListErr, 'err');
  } finally {
    T.sakuraListBusy = false;
    T.sakuraTokenDraft = '';
    renderBar(true);
    renderTunList(false);
    renderTunFoot(true);
    syncCreateFold(false, false);
    if (T.open) {
      const d = document.getElementById('v7-tun-drawer');
      const ae = document.activeElement;
      const editing = ae && d && d.contains(ae) && (ae.tagName === 'INPUT' || ae.tagName === 'SELECT' || ae.tagName === 'TEXTAREA');
      if (editing || T.drawerDirty) T.drawerPendingRefresh = true;
      else syncDrawer(true, true, true);
    }
  }
}

async function doSakuraLogin() {
  if (T.loginBusy || T.busy) return;
  const inp = document.getElementById('v7-sak-inline-token');
  const tok = ((inp && inp.value) || T.keyDraft || '').trim();
  const hasSaved = !!(T.snap && T.snap.config && T.snap.config.has_token);
  if (!tok && !hasSaved) {
    T.loginErr = '请先粘贴樱花「访问密钥」再点登录。点右边「去官网复制密钥」可直达复制页面。';
    T.keyDraft = '';
    renderPanel(true);
    const again = document.getElementById('v7-sak-inline-token');
    if (again) again.focus();
    return;
  }
  T.keyDraft = tok;
  T.loginBusy = true;
  T.loginErr = '';
  if (inp) { try { inp.blur(); } catch (_) {} }
  renderPanel(true);
  let okLogin = false;
  try {
    const r = await apiPost('/api/tunnel/sakura/login', { token: tok });
    if (!r.ok) {
      T.loginErr = r.error || '登录失败，请检查访问密钥是否正确';
    } else {
      okLogin = true;
      T.editingKey = false;
      T.loginErr = '';
      T.keyDraft = ''; T.sakuraTokenDraft = ''; T.keyVisible = false;
      T.sakuraListTried = true;
      applySakuraListResponse(r, true);
      T.lastStartError = '';
      T.dismissedErrSig = '';
    }
  } catch (e) {
    T.loginErr = '登录请求失败：' + ((e && e.message) || e);
  } finally {
    T.loginBusy = false;
  }

  if (okLogin) {
    await refreshTunnelStatus(true);
    toast(`登录成功${(T.sakuraAccount && T.sakuraAccount.name) ? '，欢迎 ' + T.sakuraAccount.name : ''}！拨动隧道右侧开关即可开启异地联机`, 'ok');
  } else {
    renderPanel(true);
    const backInp = document.getElementById('v7-sak-inline-token');
    if (backInp) { backInp.focus(); try { backInp.select(); } catch (_) {} }
  }
  renderHeader();
}

async function startTunnelFlow(preferredTid) {
  if (T.busy) return;
  const s = T.snap || { state: 'off', config: {} };
  T.busy = true;
  T.switchTid = preferredTid ? String(preferredTid) : currentProxyId();
  T.switchAction = 'on';
  T.lastStartError = '';
  T.dismissedErrSig = '';
  T.logsOpen = false;
  renderBanner(true);
  renderTunList(true);

  try {
    const st = s.state || 'off';
    // 若已有别的隧道在跑，先干净停掉再切到新选的隧道（避免两条隧道抢同一个本地端口）
    if (preferredTid && (st === 'running' || st === 'starting') && currentProxyId() !== String(preferredTid)) {
      await apiPost('/api/tunnel/stop', {});
    }

    // 开启始终以默认樱花线路为准；选中哪条隧道就指定哪条 proxy_id
    const saveBody = { provider: 'sakura' };
    if (preferredTid) saveBody.proxy_id = String(preferredTid);
    const sr = await apiPost('/api/tunnel/save', saveBody);
    if (!sr.ok) {
      T.lastStartError = sr.error || '保存线路选择失败';
      toast(T.lastStartError, 'err');
      return;
    }
    if (T.snap && T.snap.config) {
      T.snap.config.provider = 'sakura';
      if (preferredTid) T.snap.config.proxy_id = String(preferredTid);
    }

    let r = await apiPost('/api/tunnel/start', {});
    if (!r.ok && r.need_safety) {
      T.busy = false;
      renderBanner(true);
      renderTunList(true);
      const ok = await askConfirm({
        title: '公网穿透安全确认：建议开启白名单',
        message: '你当前服务器是「离线模式且未开白名单」。公网地址一旦发到群里或网上，任何人都能搜到并直接进服。\n\n开启白名单后：陌生人即使拿到地址也进不来，只有你批准过 ID 的朋友能进服；朋友改名或新人要来，在「玩家」页一键加白名单即可。\n\n（软件会先自动备份 server.properties，再改白名单并热重载，不影响当前存档；不会开放防火墙入站，也不会暴露远程管理端口。）',
        okText: '开启白名单并继续',
        cancelText: '暂不开启',
        tone: 'primary',
      });
      if (!ok) {
        toast('已取消开启公网穿透');
        return;
      }
      T.busy = true;
      renderBanner(true);
      r = await apiPost('/api/tunnel/start', { auto_whitelist: true });
    }
    if (!r.ok) {
      T.lastStartError = r.error || '隧道启动失败，请检查隧道与密钥后重试';
      toast(T.lastStartError, 'err');
    } else {
      if (r.safety_warning) toast(r.safety_warning, 'ok');
      const pub = (r.status && r.status.public_address) || r.public_address || '';
      if (pub) toast(`异地联机已开启：${pub}`, 'ok');
      else toast('隧道已启动，正在获取公网地址…', 'ok');
    }
  } catch (e) {
    T.lastStartError = '操作失败：' + ((e && e.message) || e);
    toast(T.lastStartError, 'err');
  } finally {
    T.busy = false;
    T.switchTid = '';
    T.switchAction = '';
    await refreshTunnelStatus(true);
    // 拉一次最新隧道列表刷新 online 状态（静默、不闪列表）
    const c = (T.snap && T.snap.config) || {};
    if (c.provider === 'sakura' && c.has_token) fetchSakuraTunnels({ silent: true });
  }
}

async function stopTunnelFlow() {
  if (T.busy) return;
  T.busy = true;
  T.switchTid = currentProxyId();
  T.switchAction = 'off';
  T.lastStartError = '';
  renderBanner(true);
  renderTunList(true);
  try {
    await apiPost('/api/tunnel/stop', {});
    toast('异地联机隧道已关闭');
  } catch (e) {
    toast('关闭失败：' + ((e && e.message) || e), 'err');
  } finally {
    T.busy = false;
    T.switchTid = '';
    T.switchAction = '';
    await refreshTunnelStatus(true);
  }
}

async function toggleTunnelSwitch(tid) {
  if (T.busy || T.loginBusy) return;
  const s = T.snap || { state: 'off', config: {} };
  const st = s.state || 'off';
  const curPid = currentProxyId();
  const onThis = isRunningLike(st) && String(tid) === curPid;
  if (onThis) await stopTunnelFlow();
  else await startTunnelFlow(String(tid || ''));
}

async function doCreateTunnel() {
  if (T.createBusy || T.busy) return;
  const nodeEl = document.getElementById('v7-create-node');
  const nameEl = document.getElementById('v7-create-name');
  const nodeId = nodeEl ? (parseInt(nodeEl.value, 10) || 0) : (parseInt(T.createDraftNode, 10) || 0);
  const name = ((nameEl && nameEl.value) || T.createDraftName || '').trim() || 'PSL-MC';
  T.createDraftNode = String(nodeId);
  T.createDraftName = name;

  if (nodeEl) { try { nodeEl.blur(); } catch (_) {} }
  if (nameEl) { try { nameEl.blur(); } catch (_) {} }
  T.createBusy = true;
  T.createErr = '';
  syncCreateFold(true, true);

  try {
    const r = await apiPost('/api/tunnel/sakura/create', {
      node_id: nodeId,
      name,
      local_port: localPort(),
    });
    if (!r.ok) {
      T.createErr = r.error || '创建隧道失败，请稍后重试';
      return;
    }
    T.createOpen = false;
    T.createErr = '';
    T.createDraftNode = '0';
    T.createDraftName = 'PSL-MC';
    applySakuraListResponse(r, false);
    if (T.snap && T.snap.config) {
      T.snap.config.provider = 'sakura';
      T.snap.config.proxy_id = String(r.proxy_id || r.tunnel_id || '');
    }
    T.showAllTuns = false;
    toast(`隧道「${(r && r.tunnel_name) || name}」已建好！点它右侧的开关即可开启异地联机`, 'ok');
  } catch (e) {
    T.createErr = '创建请求失败：' + ((e && e.message) || e);
  } finally {
    T.createBusy = false;
    const fold = document.getElementById('v7-tun-create-fold');
    syncCreateFold(true, true);
    if (fold) animateFold(fold, T.createOpen);
    renderBar(true);
    renderTunList(true);
    renderTunFoot(true);
    await refreshTunnelStatus(false);
  }
}

function onCardClick(e) {
  const btn = e.target.closest('[data-tun-act]');
  if (btn) {
    const act = btn.dataset.tunAct;
    if (act === 'copy-remote') {
      const pub = (T.snap && T.snap.public_address) || '';
      if (pub) copySafe(pub, '公网地址已复制，直接发给朋友即可');
    } else if (act === 'copy-invite') {
      const pub = (T.snap && T.snap.public_address) || '';
      if (pub) copySafe(buildRemoteInviteMsg(pub), '群邀请口令已复制，粘贴到群里朋友就能进');
    } else if (act === 'toggle-logs') {
      T.logsOpen = !T.logsOpen;
      renderBanner(true);
    } else if (act === 'clear-err') {
      const s0 = T.snap || {};
      T.dismissedErrSig = (s0.state || 'off') + '|' + (s0.error || '') + '|' + (T.lastStartError || '');
      T.logsOpen = false;
      renderBanner(true);
    } else if (act === 'go-start-server') {
      try { navTo('overview'); } catch (_) {}
    } else if (act === 'open-cfg') {
      openDrawer(true);
    } else if (act === 'edit-key') {
      const ae = document.activeElement;
      if (ae && ae.blur) { try { ae.blur(); } catch (_) {} }
      T.editingKey = true;
      T.keyDraft = '';
      T.loginErr = '';
      renderAll(true);
      const inp = document.getElementById('v7-sak-inline-token');
      if (inp) { try { inp.focus({ preventScroll: true }); } catch (_) { inp.focus(); } }
    } else if (act === 'cancel-edit-key') {
      const ae = document.activeElement;
      if (ae && ae.blur) { try { ae.blur(); } catch (_) {} }
      T.editingKey = false;
      T.keyDraft = ''; T.sakuraTokenDraft = ''; T.loginErr = ''; T.keyVisible = false;
      T._html.panel = '';
      renderAll(true);
    } else if (act === 'sakura-eye') {
      T.keyVisible = !T.keyVisible;
      const inp = document.getElementById('v7-sak-inline-token');
      if (inp) {
        inp.type = T.keyVisible ? 'text' : 'password';
        inp.focus();
        T.keyDraft = inp.value;
      }
      btn.innerHTML = T.keyVisible ? EYE_OFF_SVG : EYE_SVG;
      btn.title = T.keyVisible ? '隐藏密钥' : '显示密钥';
      btn.setAttribute('aria-label', btn.title);
      return;
    } else if (act === 'sakura-login') {
      doSakuraLogin();
    } else if (act === 'sakura-open-home') {
      openExternal(SAKURA_HOME_URL);
    } else if (act === 'sakura-open-profile') {
      openExternal(SAKURA_PROFILE_URL);
    } else if (act === 'sakura-open-tunnels') {
      openExternal(SAKURA_TUNNELS_URL);
    } else if (act === 'sakura-tunnels') {
      fetchSakuraTunnels({ silent: false });
    } else if (act === 'toggle-tunnel') {
      toggleTunnelSwitch(btn.dataset.tid || '');
    } else if (act === 'toggle-generic') {
      const st = (T.snap && T.snap.state) || 'off';
      if (st === 'running' || st === 'starting') stopTunnelFlow();
      else startTunnelFlow('');
    } else if (act === 'stop-tunnel') {
      stopTunnelFlow();
    } else if (act === 'retry-tunnel') {
      startTunnelFlow(currentProxyId());
    } else if (act === 'toggle-create' || act === 'open-create') {
      T.createOpen = act === 'open-create' ? true : !T.createOpen;
      T.createErr = '';
      if (T.createOpen && !T.sakuraNodes.length && !T.sakuraListBusy && (T.snap.config || {}).has_token) {
        fetchSakuraTunnels({ silent: true });
      }
      renderBar(true);
      syncCreateFold(true, true);
      if (T.createOpen) {
        setTimeout(() => {
          const nameInp = document.getElementById('v7-create-name');
          if (nameInp) { try { nameInp.focus({ preventScroll: true }); } catch (_) {} }
        }, 180);
      }
    } else if (act === 'create-tunnel') {
      doCreateTunnel();
    } else if (act === 'show-all-tuns') {
      T.showAllTuns = !T.showAllTuns;
      renderTunList(true);
      renderTunFoot(true);
    } else if (act === 'prov-tab') {
      T.providerTab = btn.dataset.prov || 'sakura';
      T.drawerDirty = false;
      T.sakuraTokenDraft = '';
      syncDrawer(true, false, true);
    } else if (act === 'use-sakura') {
      (async () => {
        const r = await apiPost('/api/tunnel/save', { provider: 'sakura' });
        if (r.ok) {
          T.editingKey = false;
          toast('已切回默认樱花穿透', 'ok');
          await refreshTunnelStatus(true);
        } else toast(r.error || '切换失败', 'err');
      })();
    } else if (act === 'clear-token') {
      (async () => {
        const r = await apiPost('/api/tunnel/save', { provider: 'sakura', clear_token: true, proxy_id: '' });
        if (r.ok) {
          T.open = false;
          openDrawer(false);
          T.sakuraList = null; T.sakuraAccount = null; T.sakuraListTried = false;
          T.editingKey = false; T.keyDraft = '';
          toast('已清除本机保存的樱花密钥', 'ok');
          await refreshTunnelStatus(true);
        } else toast(r.error || '清除失败', 'err');
      })();
    } else if (act === 'firewall') {
      (async () => {
        let r = await apiPost('/api/tunnel/firewall', {});
        if (!r.ok && r.need_admin) {
          const ok = await askConfirm({
            title: '局域网防火墙放行',
            message: '添加仅限同一局域网（LocalSubnet）入站规则需要管理员权限。是否弹出系统 UAC 管理员确认框？\n\n说明：此项只影响同 Wi-Fi 朋友直连；使用公网穿透时不需要放行防火墙。',
            okText: '弹出系统确认框',
            cancelText: '取消',
            tone: 'primary',
          });
          if (ok) r = await apiPost('/api/tunnel/firewall-elevate', {});
          else return;
        }
        toast(r.message || r.error || (r.ok ? '已放行' : '操作未完成'), r.ok ? 'ok' : 'err');
      })();
    } else if (act === 'save') {
      (async () => {
        if (T.busy) return;
        T.busy = true;
        try {
          const r = await saveFormOnly({}, T.providerTab || undefined);
          if (r) toast('设置已保存（密钥已加密存储）', 'ok');
        } finally {
          T.busy = false;
          if (T.open) syncDrawer(true, false);
          renderAll(true);
        }
      })();
    }
    return;
  }

  if (e.target.closest('#v7-tun-btn-cfg')) openDrawer();
}

function onCardInput(e) {
  if (!e.target) return;
  if (e.target.id === 'v7-sak-inline-token') {
    T.keyDraft = e.target.value;
    T.sakuraTokenDraft = e.target.value;
    updateStepHighlight();
    if (T.loginErr) {
      T.loginErr = '';
      const errEl = document.querySelector('#v7-tun-panel .vtn-login-err');
      if (errEl) errEl.remove();
    }
  } else if (e.target.id === 'v7-create-name') {
    T.createDraftName = e.target.value;
  } else if (e.target.id === 'v7-create-node') {
    T.createDraftNode = e.target.value;
  } else if (e.target.closest('#v7-tun-drawer')) {
    T.drawerDirty = true;
    if (e.target.id === 'v7-tf-token') T.sakuraTokenDraft = e.target.value;
  }
}

function onCardKeydown(e) {
  if (e.key !== 'Enter' || !e.target || e.target.tagName !== 'INPUT') return;
  if (e.target.id === 'v7-sak-inline-token') {
    e.preventDefault();
    doSakuraLogin();
  } else if (e.target.id === 'v7-create-name') {
    e.preventDefault();
    doCreateTunnel();
  } else if (e.target.closest('#v7-tun-drawer') && e.target.type !== 'number') {
    e.preventDefault();
    const saveBtn = document.querySelector('#v7-tun-drawer [data-tun-act="save"]');
    if (saveBtn) saveBtn.click();
  }
}

export function ensureTunnelCard() {
  const view = document.getElementById('view-invite');
  if (!view) return null;
  let mount = document.getElementById('v7-invite-tunnel-mount');
  if (!mount) {
    const stack = view.querySelector('.gf-stack') || view;
    mount = document.createElement('div');
    mount.id = 'v7-invite-tunnel-mount';
    stack.insertBefore(mount, stack.firstChild);
  }
  let card = document.getElementById('v7-tunnel-card');
  if (card) return card;
  card = document.createElement('section');
  card.className = 'gf-card v7-tunnel-card';
  card.id = 'v7-tunnel-card';
  card.innerHTML = `
    <div class="v7-tunnel-head">
      <div class="v7-tun-ico">${GLOBE_SVG}</div>
      <div class="v7-tunnel-titlebox">
        <h3 class="gf-card-title">异地朋友连接</h3>
        <span class="v7-tunnel-sub" id="v7-tun-subtitle">默认樱花节点中转 · 内置穿透核心，你和朋友都不用下载樱花软件</span>
      </div>
      <div class="v7-tunnel-head-acts">
        <button type="button" class="vtn-guide-jump" id="v7-tun-btn-guide" data-v7-act="open-guide" data-topic="connect" title="打开使用指南「朋友联机与樱花穿透」完整步骤与排错">使用攻略 →</button>
        <button type="button" class="v7-tun-cfg-btn" id="v7-tun-btn-cfg" aria-expanded="false">其他线路</button>
      </div>
    </div>
    <div id="v7-tun-body" class="v7-tun-body">
      <div id="v7-tun-banner"></div>
      <div id="v7-tun-panel"></div>
      <div id="v7-tun-tuns" class="vtn-tuns" hidden>
        <div class="vtn-tuns-bar" id="v7-tun-bar"></div>
        <div id="v7-tun-create-fold" class="vtn-create-fold" data-fold-open="0" style="height:0px;overflow:hidden"><div class="vtn-create-inner"></div></div>
        <div id="v7-tun-list" class="vtn-tlist"></div>
        <div id="v7-tun-list-foot" class="vtn-tlist-foot"></div>
      </div>
    </div>
    <div id="v7-tun-drawer" class="v7-tun-drawer" data-fold-open="0" style="height:0px;overflow:hidden"><div class="vtn-drawer-inner"></div></div>`;
  mount.appendChild(card);
  const d = card.querySelector('#v7-tun-drawer');
  if (d) { d.inert = true; d.__foldWant = false; }
  const cf = card.querySelector('#v7-tun-create-fold');
  if (cf) { cf.inert = true; cf.__foldWant = false; }
  card.addEventListener('click', onCardClick);
  card.addEventListener('input', onCardInput);
  card.addEventListener('change', onCardInput);
  card.addEventListener('keydown', onCardKeydown);
  card.addEventListener('focusout', () => {
    setTimeout(() => {
      const createFold = document.getElementById('v7-tun-create-fold');
      if (createFold && T.createPendingSig) {
        const ae = document.activeElement;
        if (!(ae && createFold.contains(ae))) syncCreateFold(true, true);
      }
      if (!T.drawerPendingRefresh) return;
      const dEl = document.getElementById('v7-tun-drawer');
      if (!dEl || !T.open) return;
      const ae = document.activeElement;
      const stillInField = ae && dEl.contains(ae) && (ae.tagName === 'INPUT' || ae.tagName === 'SELECT' || ae.tagName === 'TEXTAREA');
      if (!stillInField) {
        T.drawerPendingRefresh = false;
        T.drawerDirty = false;
        syncDrawer(true, true, true);
      }
    }, 60);
  });

  if (!T.poller) {
    T.poller = setInterval(() => {
      if (!document.body.isConnected) return;
      if (document.body.dataset.v7View === 'invite') refreshTunnelStatus(false);
    }, 3000);
  }
  refreshTunnelStatus(true);
  return card;
}

export function syncTunnelCard(force = false) {
  const card = ensureTunnelCard();
  if (!card) return;
  if (force || !T.loaded) refreshTunnelStatus(true);
  else renderAll(false);
}

try { window.__v7TunnelGet = getTunnelSnap; } catch (_) {}
