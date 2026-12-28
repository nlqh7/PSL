// PSL 账号登录前端模块：侧栏底部当前账号卡 + PCL 原版风登录窗口
// 界面结构参考 PCL 原版源码（Pages/PageLaunch/PageLaunchLeft.xaml、PageLoginMs.xaml、
// PageLoginAuth.xaml、PageLoginNide.xaml、MyMsgLogin.xaml），PSL 以原生 HTML/CSS/JS 独立实现。
// 约束：
// - 事件只在侧栏账号按钮与 #psl-login-dialog 内部绑定，绝不往 document 挂全局点击委托（避免误导航/闪烁）。
// - 表单与主面板常驻 DOM：切 Tab、展开高级/自定义服务器、设备码等待/取消往返均只切 hidden/textContent/class，
//   输入框节点与用户草稿完全保留；只有不含输入框的小容器（下拉菜单项、datalist、已保存账号行）做局部 innerHTML 更新。
// - 密码仅在提交当次读取并立即清空输入框，绝不写入 JS 状态、绝不写入 localStorage、绝不回填 DOM。
import { $, apiGet, apiPost, esc, icon, toast } from './01-core-state.js';
import { animateFold, animateFoldResize, softEnter, prefersReducedMotion } from './22-smooth-folds.js';

const LITTLESKIN_URL = 'https://littleskin.cn/api/yggdrasil';
const LITTLESKIN_REG = 'https://littleskin.cn/auth/register';
const LITTLESKIN_FORGOT = 'https://littleskin.cn/auth/forgot';
const MC_BUY_URL = 'https://www.xbox.com/zh-cn/games/store/minecraft-java-bedrock-edition-for-pc/9nxp44l49shj';
const MC_SITE_URL = 'https://www.minecraft.net/zh-hans';
const LS_REMEMBER_KEY = 'psl-ygg-remember';
const LS_LAST_USER_KEY = 'psl-ygg-last-user';

// PCL 原版矢量 Path（viewBox 0 0 1024 1024，取自 ModBase.vb Logo 常量）：
// 盾牌勾 = IconButtonShield（正版胶囊，同 PageLaunchLeft RadioLoginType5）；
// 用户轮廓 = IconButtonUser（第三方胶囊，小尺寸下比 IconButtonCard 证件卡更清晰，同为 PCL 官方用户图标）；
// 40px 用户轮廓 = IconButtonUser（PageLoginMs.xaml PanEmpty 顶部图标）
const SVG_SHIELD = 'M511.488256 95.184408c35.310345 22.516742 95.184408 55.78011 167.34033 84.437781 75.738131 29.681159 148.405797 40.93953 191.392304 45.033483v353.615193c0 73.691154-50.662669 164.781609-136.123938 244.101949C649.65917 901.181409 558.568716 942.12094 512 942.12094c-46.568716 0-137.65917-40.93953-222.096952-119.748126C204.441779 742.54073 153.77911 651.450275 153.77911 577.247376v-353.103448c42.474763-4.093953 116.165917-15.352324 191.904048-45.545227 75.226387-30.192904 133.565217-63.456272 165.805098-83.414293M512 0c-4.093953 0-8.187906 1.535232-11.258371 3.582209l-14.84058 10.234882c-1.023488 0.511744-67.550225 47.592204-170.410794 88.531735-100.813593 39.916042-198.556722 41.963018-199.58021 41.963018l-25.075462 0.511744c-10.746627 0.511744-18.934533 8.187906-18.934533 18.422789v414.000999c0 216.97951 286.064968 446.24088 440.09995 446.24088s440.09995-229.261369 440.09995-445.729136V163.758121c0-10.234883-8.69965-18.422789-18.934533-18.422789l-24.563718-0.511744c-1.023488 0-98.766617-2.046977-199.58021-41.963018-103.372314-40.93953-170.410795-88.01999-170.922538-88.531734L523.258371 3.582209c-3.070465-2.558721-7.164418-3.582209-11.258371-3.582209z M743.308346 410.930535l-260.477761 260.477761c-15.864068 15.864068-41.963018 15.864068-57.827087 0l-144.823588-144.823588c-15.864068-15.864068-15.864068-41.963018 0-57.827087 8.187906-8.187906 18.422789-11.770115 29.169415-11.770115 10.234883 0 20.981509 4.093953 29.169416 11.770115l115.654173 115.654173L685.993003 352.591704c15.864068-15.864068 41.963018-15.864068 57.827087 0 15.352324 16.375812 15.352324 42.474763-0.511744 58.338831z';
const SVG_USER_PCL = 'M660.338 528.065c63.61-46.825 105.131-121.964 105.131-206.83 0-141.7-115.29-256.987-256.997-256.987-141.706 0-256.998 115.288-256.998 256.987 0 85.901 42.52 161.887 107.456 208.562-152.1 59.92-260.185 207.961-260.185 381.077 0 21.276 17.253 38.53 38.53 38.53 21.278 0 38.53-17.254 38.53-38.53 0-183.426 149.232-332.671 332.667-332.671 1.589 0 3.113-0.207 4.694-0.244 0.8 0.056 1.553 0.244 2.362 0.244 183.434 0 332.664 149.245 332.664 332.671 0 21.276 17.255 38.53 38.533 38.53 21.277 0 38.53-17.254 38.53-38.53 0-174.885-110.354-324.13-264.917-382.809z m-331.803-206.83c0-99.22 80.72-179.927 179.935-179.927s179.937 80.708 179.937 179.927c0 99.203-80.721 179.91-179.937 179.91s-179.935-80.708-179.935-179.91z';
const CHEV_SVG = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true"><path d="M4 6l4 4 4-4" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>';

const P = {
  built: false,
  accounts: [],
  activeId: '',
  tab: 'ms',
  msChoice: '__new__', // '__new__' = 添加新账号，或某个微软账号 id
  msOpen: false,
  srvOpen: false,
  preset: 'littleskin',
  customUrl: '',
  yggUserDraft: '',
  rememberUser: false,
  yggMsg: '',
  yggMsgErr: false,
  msBusy: false,
  msUseBusy: false,
  msError: '',
  flow: null, // { flowId, userCode, uri, expiresIn, status: 'pending'|'error', error }
  clientIdDraft: '',
  showAdv: false,
  yggBusy: false,
  confirmDelId: '',
  confirmTimer: null,
  pollTimer: null,
};

function lsGet(k) {
  try { return window.localStorage.getItem(k) || ''; } catch (_) { return ''; }
}
function lsSet(k, v) {
  try { window.localStorage.setItem(k, v); } catch (_) {}
}
function lsDel(k) {
  try { window.localStorage.removeItem(k); } catch (_) {}
}

function activeAccount() {
  return P.accounts.find((a) => a.id === P.activeId) || P.accounts[0] || null;
}
function msAccounts() {
  return P.accounts.filter((a) => a.type === 'microsoft');
}
function yggAccounts() {
  return P.accounts.filter((a) => a.type === 'yggdrasil');
}
function currentServerUrl() {
  if (P.preset === 'littleskin') return LITTLESKIN_URL;
  const urlEl = document.getElementById('psl-ygg-url');
  return (urlEl ? urlEl.value : P.customUrl).trim() || LITTLESKIN_URL;
}

async function copyText(text) {
  const s = String(text || '');
  if (!s) return false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(s);
      return true;
    }
  } catch (_) {}
  try {
    const ta = document.createElement('textarea');
    ta.value = s;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch (_) {
    return false;
  }
}

function avatarHtml(a, isPlaceholder) {
  if (!isPlaceholder && a && a.avatar) {
    return `<div class="psl-acc-avatar"><img src="${esc(a.avatar)}" alt=""></div>`;
  }
  const ch = a && a.name ? a.name.trim().slice(0, 1).toUpperCase() : icon('user', 'gf-icon gf-icon--sm');
  return `<div class="psl-acc-avatar">${ch}</div>`;
}

/* ---------------- 侧栏底部当前账号卡 ---------------- */
function renderSideCard() {
  const btn = document.getElementById('psl-side-acc');
  if (!btn) return;
  const a = activeAccount();
  if (a) {
    const sub = a.type === 'microsoft' ? '微软正版账号' : `${a.server_name || '外置'} · 外置`;
    btn.innerHTML = `${avatarHtml(a)}
      <span class="psl-acc-text">
        <span class="psl-acc-name">${esc(a.name)}</span>
        <span class="psl-acc-sub">${esc(sub)}</span>
      </span><span class="psl-acc-caret" aria-hidden="true">›</span>`;
  } else {
    btn.innerHTML = `<div class="psl-acc-avatar">${icon('user', 'gf-icon gf-icon--sm')}</div>
      <span class="psl-acc-text">
        <span class="psl-acc-name">登录游戏账号</span>
        <span class="psl-acc-sub">正版 / 第三方皮肤站</span>
      </span><span class="psl-acc-caret" aria-hidden="true">›</span>`;
  }
}

async function loadAccounts() {
  try {
    const r = await apiGet('/api/accounts');
    if (r && r.ok && Array.isArray(r.accounts)) {
      P.accounts = r.accounts;
      P.activeId = r.active_id || '';
    }
  } catch (_) {}
  renderSideCard();
  const dlg = document.getElementById('psl-login-dialog');
  if (dlg && dlg.open) {
    renderMsChoice();
    renderMsCombo();
    renderYggSaved();
    renderYggDatalist();
  }
}

/* ---------------- 弹窗常驻 DOM 一次性构建 ---------------- */
function ensureDialog() {
  let dlg = document.getElementById('psl-login-dialog');
  if (dlg) return dlg;
  dlg = document.createElement('dialog');
  dlg.id = 'psl-login-dialog';
  dlg.className = 'v7-dialog psl-login-dialog';
  dlg.setAttribute('aria-label', '登录游戏账号');
  dlg.innerHTML = `<div class="v7-dialog-inner psl-pcl-shell">
    <button type="button" class="psl-pcl-x" data-psl-act="close" aria-label="关闭">
      <svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3.5 3.5l9 9m0-9l-9 9" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>
    </button>
    <div id="psl-typebar-fold" class="psl-pcl-fold" data-fold-open="1">
      <div class="psl-pcl-tf-inner">
        <div class="psl-pcl-typebar" role="radiogroup" aria-label="登录方式">
          <button type="button" class="psl-pcl-radio is-on" data-psl-act="tab" data-tab="ms" role="radio" aria-checked="true">
            <svg class="psl-pcl-ric" viewBox="0 0 1024 1024" aria-hidden="true"><path d="${SVG_SHIELD}"/></svg><span>正版</span>
          </button>
          <button type="button" class="psl-pcl-radio" data-psl-act="tab" data-tab="ygg" role="radio" aria-checked="false">
            <svg class="psl-pcl-ric" viewBox="0 0 1024 1024" aria-hidden="true"><path d="${SVG_USER_PCL}"/></svg><span>第三方</span>
          </button>
        </div>
      </div>
    </div>
    <div id="psl-pcl-stage" class="psl-pcl-stage" data-fold-open="1">
      <div id="psl-ms-root" class="psl-pcl-view" data-view="ms">
        <div id="psl-ms-normal" class="psl-pcl-ms-pad">
          <div class="psl-pcl-ms-hero"><svg viewBox="0 0 1024 1024" aria-hidden="true"><path d="${SVG_USER_PCL}"/></svg></div>
          <div class="psl-pcl-ms-row">
            <div class="psl-pcl-select" id="psl-ms-select">
              <button type="button" class="psl-pcl-combo-btn" id="psl-ms-combo-btn" data-psl-act="ms-combo-toggle" aria-haspopup="listbox" aria-expanded="false" aria-controls="psl-ms-combo-menu">
                <span class="psl-pcl-combo-label" id="psl-ms-combo-label">添加新账号</span>
                <span class="psl-pcl-combo-chev">${CHEV_SVG}</span>
              </button>
              <div class="psl-pcl-combo-menu" id="psl-ms-combo-menu" role="listbox" hidden></div>
            </div>
            <button type="button" class="psl-pcl-btn psl-pcl-btn--hl psl-pcl-btn--mslogin" id="psl-ms-login-btn" data-psl-act="ms-login">登录</button>
          </div>
          <div class="psl-pcl-links-row">
            <button type="button" class="psl-pcl-link" data-psl-act="open-buy">»  购买正版</button>
            <button type="button" class="psl-pcl-link" data-psl-act="open-mc">»  前往官网</button>
          </div>
          <div id="psl-ms-err" class="psl-pcl-msg psl-pcl-msg--err" role="alert" hidden></div>
          <div class="psl-pcl-adv-row">
            <button type="button" class="psl-pcl-link psl-pcl-link--muted" id="psl-ms-adv-btn" data-psl-act="ms-adv" aria-expanded="false" aria-controls="psl-ms-adv-fold">
              <span>自定义 Client ID</span><span class="psl-pcl-adv-chev">${CHEV_SVG}</span>
            </button>
          </div>
          <div id="psl-ms-adv-fold" class="psl-pcl-fold" data-fold-open="0">
            <div class="psl-pcl-adv-inner">
              <input id="psl-ms-cid" class="psl-pcl-input" type="text" spellcheck="false" autocomplete="off" aria-label="微软应用 Client ID" placeholder="微软应用 Client ID（留空使用默认）">
            </div>
          </div>
        </div>
        <div id="psl-ms-pending" hidden>
          <div class="psl-pcl-msg-head"><div class="psl-pcl-msg-title">登录 Minecraft</div></div>
          <div class="psl-pcl-msg-line"></div>
          <div class="psl-pcl-msg-body">
            <p class="psl-pcl-msg-p">登录网页将自动开启，请在网页中输入设备代码（已自动复制）：</p>
            <button type="button" class="psl-pcl-code-chip" data-psl-act="ms-copy-code" title="点击复制设备代码">
              <code id="psl-ms-code"></code>
            </button>
            <p class="psl-pcl-msg-sub">如果网络环境不佳，网页可能一直加载不出来，届时请使用加速器或 VPN 改善网络环境。<br>你也可以用其他设备打开 <button type="button" id="psl-ms-site" class="psl-pcl-msg-sub-url" data-psl-act="ms-open-page">microsoft.com/link</button> 并输入上述代码。</p>
            <div class="psl-pcl-pending-status"><i class="psl-pcl-dot"></i><span>正在等待浏览器授权，完成后会自动登录…</span></div>
            <div class="psl-pcl-msg-btns">
              <button type="button" class="psl-pcl-btn" data-psl-act="ms-open-page">重新打开网页</button>
              <button type="button" class="psl-pcl-btn" data-psl-act="ms-copy-code">复制代码</button>
              <button type="button" class="psl-pcl-btn" data-psl-act="ms-cancel">取消</button>
            </div>
          </div>
        </div>
      </div>
      <div id="psl-ygg-root" class="psl-pcl-view psl-pcl-ygg-pad" data-view="ygg" hidden>
        <form class="psl-ygg-form" id="psl-ygg-form" novalidate autocomplete="off">
          <div id="psl-ygg-url-fold" class="psl-pcl-fold" data-fold-open="0">
            <div class="psl-pcl-url-fold-inner">
              <div class="psl-pcl-form-grid">
                <label class="psl-pcl-lab" for="psl-ygg-url">地址</label>
                <div class="psl-pcl-srv-cell">
                  <input id="psl-ygg-url" class="psl-pcl-input" type="text" spellcheck="false" autocomplete="off" placeholder="https://皮肤站/api/yggdrasil">
                </div>
              </div>
              <div class="psl-pcl-gap10"></div>
            </div>
          </div>
          <div class="psl-pcl-form-grid">
            <label class="psl-pcl-lab" for="psl-ygg-user">邮箱</label>
            <div class="psl-pcl-srv-cell">
              <input id="psl-ygg-user" class="psl-pcl-input" type="text" list="psl-ygg-user-list" autocomplete="off" spellcheck="false">
              <datalist id="psl-ygg-user-list"></datalist>
            </div>
          </div>
          <div class="psl-pcl-gap10"></div>
          <div class="psl-pcl-form-grid">
            <label class="psl-pcl-lab" for="psl-ygg-pass">密码</label>
            <div class="psl-pcl-srv-cell">
              <input id="psl-ygg-pass" class="psl-pcl-input" type="password" autocomplete="current-password">
            </div>
          </div>
          <div class="psl-pcl-gap12"></div>
          <div class="psl-pcl-form-grid">
            <div></div>
            <div class="psl-pcl-srv-cell psl-pcl-sub-line">
              <label class="psl-pcl-check">
                <input type="checkbox" id="psl-ygg-remember">
                <span class="psl-pcl-check-box"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.3l3.2 3.2L13 4.9"/></svg></span>
                <span>记住账号</span>
              </label>
              <button type="button" class="psl-pcl-link psl-pcl-link--reg" id="psl-ygg-link-btn" data-psl-act="ygg-link">注册账号</button>
            </div>
          </div>
          <div class="psl-pcl-gap12"></div>
          <div class="psl-pcl-form-grid">
            <div></div>
            <div class="psl-pcl-srv-cell">
              <button type="submit" class="psl-pcl-btn psl-pcl-btn--hl psl-pcl-btn--block" id="psl-ygg-submit">登录</button>
            </div>
          </div>
          <div id="psl-ygg-msg" class="psl-pcl-msg psl-pcl-msg--err" role="alert" hidden></div>
          <div class="psl-pcl-srv-bar">
            <span class="psl-pcl-srv-prefix">认证服务器：</span>
            <div class="psl-pcl-select--srvbar" id="psl-ygg-srv-select">
              <button type="button" class="psl-pcl-srv-trigger" id="psl-ygg-srv-btn" data-psl-act="ygg-srv-toggle" aria-haspopup="listbox" aria-expanded="false" aria-controls="psl-ygg-srv-menu">
                <span class="psl-pcl-combo-label" id="psl-ygg-srv-label">LittleSkin</span>
                <span class="psl-pcl-combo-chev">${CHEV_SVG}</span>
              </button>
              <div class="psl-pcl-combo-menu psl-pcl-combo-menu--up" id="psl-ygg-srv-menu" role="listbox" hidden></div>
            </div>
          </div>
          <div id="psl-ygg-saved" class="psl-pcl-ygg-saved" hidden></div>
        </form>
      </div>
    </div>
  </div>`;
  document.body.appendChild(dlg);

  P.rememberUser = lsGet(LS_REMEMBER_KEY) === '1';
  P.yggUserDraft = P.rememberUser ? lsGet(LS_LAST_USER_KEY) : '';
  const remEl = document.getElementById('psl-ygg-remember');
  const userEl = document.getElementById('psl-ygg-user');
  const urlEl = document.getElementById('psl-ygg-url');
  const cidEl = document.getElementById('psl-ms-cid');
  if (remEl) remEl.checked = P.rememberUser;
  if (userEl) userEl.value = P.yggUserDraft;
  if (urlEl) urlEl.value = LITTLESKIN_URL;
  if (cidEl) cidEl.value = P.clientIdDraft || '';

  animateFold(document.getElementById('psl-typebar-fold'), true, { immediate: true });
  animateFold(document.getElementById('psl-ms-adv-fold'), false, { immediate: true });
  animateFold(document.getElementById('psl-ygg-url-fold'), false, { immediate: true });

  dlg.addEventListener('click', onDialogClick);
  dlg.addEventListener('input', onDialogInput);
  dlg.addEventListener('change', onDialogChange);
  dlg.addEventListener('submit', (e) => {
    e.preventDefault();
    if (e.target && e.target.id === 'psl-ygg-form') submitYggdrasil();
  });
  dlg.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && (P.msOpen || P.srvOpen)) {
      e.preventDefault();
      e.stopPropagation();
      closeMenus();
      return;
    }
    // 弹窗内 Tab 键切换胶囊支持方向键左右切换（桌面端手感）
    if ((e.key === 'ArrowLeft' || e.key === 'ArrowRight') && e.target && e.target.classList && e.target.classList.contains('psl-pcl-radio')) {
      e.preventDefault();
      switchTab(P.tab === 'ms' ? 'ygg' : 'ms');
    }
  }, true);
  dlg.addEventListener('close', () => {
    closeMenus();
    P.confirmDelId = '';
    if (P.confirmTimer) { clearTimeout(P.confirmTimer); P.confirmTimer = null; }
  });
  return dlg;
}

/* ---------------- 下拉菜单与小区域局部渲染 ---------------- */
function closeMenus() {
  P.msOpen = false;
  P.srvOpen = false;
  const msMenu = document.getElementById('psl-ms-combo-menu');
  const srvMenu = document.getElementById('psl-ygg-srv-menu');
  const msBtn = document.getElementById('psl-ms-combo-btn');
  const srvBtn = document.getElementById('psl-ygg-srv-btn');
  if (msMenu) msMenu.hidden = true;
  if (srvMenu) srvMenu.hidden = true;
  if (msBtn) msBtn.setAttribute('aria-expanded', 'false');
  if (srvBtn) srvBtn.setAttribute('aria-expanded', 'false');
}

function toggleMsMenu() {
  const next = !P.msOpen;
  closeMenus();
  if (!next) return;
  P.msOpen = true;
  renderMsCombo();
  const menu = document.getElementById('psl-ms-combo-menu');
  const btn = document.getElementById('psl-ms-combo-btn');
  if (menu) menu.hidden = false;
  if (btn) btn.setAttribute('aria-expanded', 'true');
  if (menu) softEnter(menu, { y: -4, duration: 140 });
}

function toggleSrvMenu() {
  const next = !P.srvOpen;
  closeMenus();
  if (!next) return;
  P.srvOpen = true;
  renderSrvMenu();
  const menu = document.getElementById('psl-ygg-srv-menu');
  const btn = document.getElementById('psl-ygg-srv-btn');
  if (menu) menu.hidden = false;
  if (btn) btn.setAttribute('aria-expanded', 'true');
  if (menu) softEnter(menu, { y: -4, duration: 140 });
}

function renderMsChoice() {
  const list = msAccounts();
  if (P.msChoice !== '__new__' && !list.some((a) => a.id === P.msChoice)) {
    const cur = list.find((a) => a.id === P.activeId) || list[0];
    P.msChoice = cur ? cur.id : '__new__';
  }
}

function renderMsCombo() {
  renderMsChoice();
  const labelEl = document.getElementById('psl-ms-combo-label');
  const menu = document.getElementById('psl-ms-combo-menu');
  const list = msAccounts();
  const chosen = list.find((a) => a.id === P.msChoice);
  if (labelEl) labelEl.textContent = chosen ? chosen.name : '添加新账号';
  if (!menu) return;

  const sig = JSON.stringify([P.msChoice, P.activeId, P.confirmDelId, list.map((a) => [a.id, a.name])]);
  if (menu.dataset.sig === sig) return;
  menu.dataset.sig = sig;
  let html = `<button type="button" class="psl-pcl-opt-add ${P.msChoice === '__new__' ? 'is-sel' : ''}" data-psl-act="ms-pick" data-id="__new__" role="option" aria-selected="${P.msChoice === '__new__'}">添加新账号</button>`;
  html += list.map((a) => {
    const sel = a.id === P.msChoice;
    const cur = a.id === P.activeId;
    const confirming = P.confirmDelId === a.id;
    return `<div class="psl-pcl-opt ${sel ? 'is-sel' : ''}">
      <button type="button" class="psl-pcl-opt-main" data-psl-act="ms-pick" data-id="${esc(a.id)}" role="option" aria-selected="${sel}" title="${esc(a.name)}">
        <span class="psl-pcl-opt-name">${esc(a.name)}</span>${cur ? '<span class="psl-pcl-opt-tag">当前</span>' : ''}
      </button>
      <button type="button" class="psl-pcl-opt-del ${confirming ? 'is-confirm' : ''}" data-psl-act="ms-del" data-id="${esc(a.id)}" aria-label="删除账号 ${esc(a.name)}" title="删除此账号">${confirming ? '确认' : '×'}</button>
    </div>`;
  }).join('');
  menu.innerHTML = html;
}

function renderSrvMenu() {
  const menu = document.getElementById('psl-ygg-srv-menu');
  const label = document.getElementById('psl-ygg-srv-label');
  if (label) label.textContent = P.preset === 'littleskin' ? 'LittleSkin' : '自定义认证服务器';
  if (!menu || menu.dataset.sig === P.preset) return;
  menu.dataset.sig = P.preset;
  menu.innerHTML = `
    <button type="button" class="psl-pcl-opt-add ${P.preset === 'littleskin' ? 'is-sel' : ''}" data-psl-act="ygg-preset" data-preset="littleskin" role="option" aria-selected="${P.preset === 'littleskin'}">LittleSkin</button>
    <button type="button" class="psl-pcl-opt-add ${P.preset === 'custom' ? 'is-sel' : ''}" data-psl-act="ygg-preset" data-preset="custom" role="option" aria-selected="${P.preset === 'custom'}">自定义认证服务器</button>`;
}

function renderYggDatalist() {
  const dl = document.getElementById('psl-ygg-user-list');
  if (!dl) return;
  const names = [];
  yggAccounts().forEach((a) => { if (a.name && !names.includes(a.name)) names.push(a.name); });
  const last = lsGet(LS_LAST_USER_KEY);
  if (last && !names.includes(last)) names.push(last);
  const sig = JSON.stringify(names);
  if (dl.dataset.sig === sig) return;
  dl.dataset.sig = sig;
  dl.innerHTML = names.map((n) => `<option value="${esc(n)}"></option>`).join('');
}

function renderYggSaved() {
  const box = document.getElementById('psl-ygg-saved');
  if (!box) return;
  const list = yggAccounts();
  if (!list.length) {
    box.hidden = true;
    if (box.dataset.sig !== 'empty') { box.dataset.sig = 'empty'; box.innerHTML = ''; }
    return;
  }
  box.hidden = false;
  const sig = JSON.stringify([P.activeId, P.confirmDelId, list.map((a) => [a.id, a.name])]);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.innerHTML = `<span class="psl-pcl-saved-label">已登录</span>` + list.map((a) => {
    const cur = a.id === P.activeId;
    const confirming = P.confirmDelId === a.id;
    return `<span class="psl-pcl-saved-item ${cur ? 'is-cur' : ''}">
      <button type="button" class="psl-pcl-saved-name" data-psl-act="${cur ? 'noop' : 'ygg-use'}" data-id="${esc(a.id)}" title="${cur ? '当前使用的账号' : '点击切换为该账号'}">${esc(a.name)}</button><button type="button" class="psl-pcl-saved-del ${confirming ? 'is-confirm' : ''}" data-psl-act="ygg-del" data-id="${esc(a.id)}" title="移除此账号" aria-label="移除账号 ${esc(a.name)}">${confirming ? '确认' : '×'}</button>
    </span>`;
  }).join('');
}

/* ---------------- 面板状态渲染（只切 hidden/textContent/class + 纯高度曲线） ---------------- */
function switchTab(tab) {
  const next = tab === 'ygg' ? 'ygg' : 'ms';
  if (P.tab === next) return;
  P.tab = next;
  renderPanel();
}

function renderPanel() {
  const dlg = document.getElementById('psl-login-dialog');
  if (!dlg) return;

  const isYgg = P.tab === 'ygg';
  const pending = !!(P.flow && P.flow.status === 'pending');
  const msErrText = P.msError || (P.flow && P.flow.status === 'error' ? (P.flow.error || '本次微软登录未完成，请重新发起') : '') || '';
  const yMsgText = P.yggMsg || '';

  const visSig = `${P.tab}|${pending ? 'pend' : 'norm'}|${msErrText ? 1 : 0}|${yMsgText ? 1 : 0}`;
  const prevSig = dlg.dataset.visSig || '';
  const structChanged = prevSig.split('|')[0] !== visSig.split('|')[0] || prevSig.split('|')[1] !== visSig.split('|')[1];
  const doAnim = !!(dlg.open && !prefersReducedMotion() && prevSig && prevSig !== visSig);
  const preH = doAnim ? document.getElementById('psl-pcl-stage').getBoundingClientRect().height : 0;
  if (structChanged) closeMenus();

  const typebarFold = document.getElementById('psl-typebar-fold');
  if (typebarFold) {
    // 初始渲染（弹窗未开或 prevSig 为空）立即落位；打开后的 pending 切换走平滑高度
    if (!prevSig || !dlg.open) animateFold(typebarFold, !pending, { immediate: true });
    else animateFold(typebarFold, !pending);
  }

  dlg.querySelectorAll('.psl-pcl-radio').forEach((b) => {
    const on = b.getAttribute('data-tab') === P.tab;
    b.classList.toggle('is-on', on);
    b.setAttribute('aria-checked', on ? 'true' : 'false');
  });

  const msRoot = document.getElementById('psl-ms-root');
  const yggRoot = document.getElementById('psl-ygg-root');
  const normalView = document.getElementById('psl-ms-normal');
  const pendingView = document.getElementById('psl-ms-pending');
  const stage = document.getElementById('psl-pcl-stage');

  if (msRoot) msRoot.hidden = isYgg;
  if (yggRoot) yggRoot.hidden = !isYgg;

  if (!isYgg) {
    if (normalView) normalView.hidden = pending;
    if (pendingView) pendingView.hidden = !pending;
    if (pending) {
      const codeEl = document.getElementById('psl-ms-code');
      if (codeEl && codeEl.textContent !== (P.flow.userCode || '')) codeEl.textContent = P.flow.userCode || '';
      const siteEl = document.getElementById('psl-ms-site');
      if (siteEl) {
        let label = 'microsoft.com/link';
        try { const u = new URL(P.flow.uri); label = u.host + u.pathname; } catch (_) {}
        if (siteEl.textContent !== label) siteEl.textContent = label;
      }
    } else {
      const errEl = document.getElementById('psl-ms-err');
      if (errEl) {
        errEl.hidden = !msErrText;
        if (msErrText && errEl.textContent !== msErrText) errEl.textContent = msErrText;
      }
      renderMsCombo();
      const comboBtn = document.getElementById('psl-ms-combo-btn');
      if (comboBtn) comboBtn.disabled = !!(P.msBusy || P.msUseBusy);
      const loginBtn = document.getElementById('psl-ms-login-btn');
      if (loginBtn) {
        loginBtn.disabled = !!(P.msBusy || P.msUseBusy);
        const t = (P.msBusy || P.msUseBusy) ? '…' : '登录';
        if (loginBtn.textContent !== t) loginBtn.textContent = t;
      }
      const advBtn = document.getElementById('psl-ms-adv-btn');
      if (advBtn) {
        advBtn.classList.toggle('is-open', !!P.showAdv);
        advBtn.setAttribute('aria-expanded', P.showAdv ? 'true' : 'false');
      }
      const advFold = document.getElementById('psl-ms-adv-fold');
      if (advFold) {
        const wantFocus = !!P.__advFocus && !!P.showAdv;
        P.__advFocus = false;
        animateFold(advFold, !!P.showAdv, (!dlg.open || !prevSig) ? { immediate: true } : (wantFocus ? {
          onDone: () => {
            const c = document.getElementById('psl-ms-cid');
            if (c && P.showAdv) c.focus({ preventScroll: true });
          },
        } : {}));
      }
    }
  } else {
    const wantUrlOpen = P.preset === 'custom';
    const urlFold = document.getElementById('psl-ygg-url-fold');
    if (urlFold) {
      const wantFocus = !!P.__urlFocus && wantUrlOpen;
      P.__urlFocus = false;
      // 单层折叠动画：urlFold 自身逐帧插值高度，外层 stage 保持 height:auto 每帧自然跟随，绝不双层同时锁高互测。
      // 10px 行间距放在折叠内部，收起至 0 高时不留空隙；展开落定（清 inert）后再聚焦输入框。
      const focusCb = () => {
        const u = document.getElementById('psl-ygg-url');
        if (u && P.preset === 'custom' && dlg.open) u.focus({ preventScroll: true });
      };
      if (!dlg.open || !prevSig) {
        animateFold(urlFold, wantUrlOpen, { immediate: true });
        if (wantFocus && wantUrlOpen) setTimeout(focusCb, 30);
      } else {
        animateFold(urlFold, wantUrlOpen, { onDone: wantFocus && wantUrlOpen ? focusCb : undefined });
      }
    }
    renderSrvMenu();
    renderYggDatalist();
    renderYggSaved();

    const linkBtn = document.getElementById('psl-ygg-link-btn');
    if (linkBtn) {
      const t = P.yggUserDraft.trim() ? '找回密码' : '注册账号';
      if (linkBtn.textContent !== t) linkBtn.textContent = t;
    }
    const submitBtn = document.getElementById('psl-ygg-submit');
    if (submitBtn) {
      submitBtn.disabled = !!P.yggBusy;
      const t = P.yggBusy ? '正在登录…' : '登录';
      if (submitBtn.textContent !== t) submitBtn.textContent = t;
    }
    const msgEl = document.getElementById('psl-ygg-msg');
    if (msgEl) {
      msgEl.hidden = !yMsgText;
      msgEl.className = yMsgText && !P.yggMsgErr ? 'psl-pcl-msg psl-pcl-msg--ok' : 'psl-pcl-msg psl-pcl-msg--err';
      if (msgEl.textContent !== yMsgText) msgEl.textContent = yMsgText;
    }
  }

  dlg.dataset.visSig = visSig;
  if (doAnim && stage) {
    animateFoldResize(stage, preH);
    const shown = isYgg ? yggRoot : (pending ? pendingView : normalView);
    if (shown) softEnter(shown, { y: 8, duration: 190 });
  } else if (stage) {
    stage.style.height = 'auto';
  }
}

/* ---------------- 微软正版流程 ---------------- */
function startMsPolling() {
  if (P.pollTimer) { clearTimeout(P.pollTimer); P.pollTimer = null; }
  const tick = async () => {
    if (!P.flow || P.flow.status !== 'pending') return;
    const fid = P.flow.flowId;
    try {
      const r = await apiGet('/api/accounts/microsoft/status?flow_id=' + encodeURIComponent(fid));
      if (!P.flow || P.flow.flowId !== fid) return;
      if (r.status === 'success') {
        P.flow = null;
        P.msError = '';
        if (P.pollTimer) { clearTimeout(P.pollTimer); P.pollTimer = null; }
        const name = (r.account && r.account.name) || '';
        if (r.account) {
          P.msChoice = r.account.id;
          P.activeId = r.account.id;
        }
        await loadAccounts();
        const dlg = document.getElementById('psl-login-dialog');
        if (dlg && dlg.open) dlg.close();
        toast(`正版账号 ${name} 登录成功`, 'ok');
        return;
      }
      if (r.status === 'error' || r.status === 'cancelled' || r.status === 'not_found') {
        P.flow = { ...P.flow, status: 'error', error: r.error || '本次微软登录未完成，请重新发起' };
        const dlg = document.getElementById('psl-login-dialog');
        if (dlg && dlg.open && P.tab === 'ms') renderPanel();
        if (r.status === 'error') toast('正版登录未完成：' + P.flow.error, 'error', 4500);
        return;
      }
    } catch (_) {
      // 单次状态查询失败不中断轮询，下一轮继续
    }
    P.pollTimer = setTimeout(tick, 2000);
  };
  P.pollTimer = setTimeout(tick, 2000);
}

async function startMicrosoftLogin() {
  if (P.msBusy) return;
  P.msBusy = true;
  P.msError = '';
  renderPanel();
  try {
    const r = await apiPost('/api/accounts/microsoft/start', { client_id: P.clientIdDraft.trim() });
    P.msBusy = false;
    if (!r || !r.ok) {
      P.msError = (r && r.error) || '无法发起微软登录';
      renderPanel();
      return;
    }
    P.flow = { flowId: r.flow_id, userCode: r.user_code, uri: r.verification_uri, expiresIn: r.expires_in, status: 'pending', error: '' };
    renderPanel();
    await copyText(r.user_code);
    try {
      const openR = await apiPost('/api/accounts/open-url', { url: r.verification_uri });
      if (openR && openR.ok) toast('验证码已复制，浏览器已打开微软登录页，粘贴验证码即可', 'ok', 5200);
      else toast('请在浏览器打开 microsoft.com/link 并输入验证码', 'info', 5000);
    } catch (_) {
      toast('请手动打开 https://www.microsoft.com/link 并输入验证码', 'info', 5000);
    }
    startMsPolling();
  } catch (e) {
    P.msBusy = false;
    P.msError = '网络请求失败：' + (e.message || e);
    renderPanel();
  }
}

async function useExistingMicrosoft(id) {
  if (P.msUseBusy || !id || id === '__new__') return;
  const acc = P.accounts.find((a) => a.id === id);
  if (!acc) return;
  P.msUseBusy = true;
  P.msError = '';
  renderPanel();
  try {
    const r = await apiPost('/api/accounts/select', { id });
    P.msUseBusy = false;
    if (r && r.ok !== false) {
      if (Array.isArray(r.accounts)) P.accounts = r.accounts;
      P.activeId = r.active_id || id;
      P.msChoice = id;
      renderSideCard();
      const dlg = document.getElementById('psl-login-dialog');
      if (dlg && dlg.open) dlg.close();
      toast(`已使用正版账号 ${acc.name}`, 'ok');
      // 后台静默续期令牌与头像（不阻塞切换手感；若令牌已失效给出明确提醒）
      apiPost('/api/accounts/refresh', { id }).then((rr) => {
        if (rr && rr.ok) {
          if (Array.isArray(rr.accounts)) P.accounts = rr.accounts;
          renderSideCard();
        } else if (rr && rr.error) {
          toast('正版会话续期未完成：' + rr.error, 'warn', 4500);
        }
      }).catch(() => {});
      return;
    }
    P.msError = (r && r.error) || '切换账号失败';
    renderPanel();
  } catch (e) {
    P.msUseBusy = false;
    P.msError = '切换账号失败：' + (e.message || e);
    renderPanel();
  }
}

/* ---------------- 第三方 Yggdrasil 登录 ---------------- */
async function submitYggdrasil() {
  if (P.yggBusy) return;
  const userEl = document.getElementById('psl-ygg-user');
  const passEl = document.getElementById('psl-ygg-pass');
  if (!userEl || !passEl) return;

  const serverUrl = currentServerUrl();
  const username = userEl.value.trim();
  const password = passEl.value;
  const setMsg = (text, isErr) => {
    P.yggMsg = text || '';
    P.yggMsgErr = !!isErr;
    renderPanel();
  };
  if (!username || !password) { setMsg('请填写邮箱/账号与密码', true); return; }

  P.yggBusy = true;
  setMsg('', false);
  try {
    const r = await apiPost('/api/accounts/yggdrasil/login', { server_url: serverUrl, username, password });
    P.yggBusy = false;
    passEl.value = '';
    if (!r || !r.ok) {
      renderPanel();
      setMsg((r && r.error) || '登录失败', true);
      return;
    }
    if (P.rememberUser) {
      lsSet(LS_REMEMBER_KEY, '1');
      lsSet(LS_LAST_USER_KEY, username);
    }
    setMsg('', false);
    if (r.account) { P.activeId = r.account.id; }
    await loadAccounts();
    const dlg = document.getElementById('psl-login-dialog');
    if (dlg && dlg.open) dlg.close();
    toast(`皮肤站账号 ${r.account ? r.account.name : ''} 登录成功`, 'ok');
  } catch (e) {
    P.yggBusy = false;
    passEl.value = '';
    setMsg('网络请求失败：' + (e.message || e), true);
  }
}

/* ---------------- 账号切换、删除与辅助动作 ---------------- */
async function selectAccountById(id) {
  if (!id || id === P.activeId) return;
  const acc = P.accounts.find((a) => a.id === id);
  if (!acc) return;
  const prev = P.activeId;
  P.activeId = id;
  renderSideCard();
  renderYggSaved();
  try {
    const r = await apiPost('/api/accounts/select', { id });
    if (r && r.ok === false) { P.activeId = prev; renderSideCard(); renderYggSaved(); return; }
    if (r && r.active_id) P.activeId = r.active_id;
    if (Array.isArray(r && r.accounts)) P.accounts = r.accounts;
    renderSideCard();
    renderYggSaved();
    const dlg = document.getElementById('psl-login-dialog');
    if (dlg && dlg.open) dlg.close();
    toast(`已切换当前账号：${acc.name}`, 'ok');
    apiPost('/api/accounts/refresh', { id }).then((rr) => {
      if (rr && rr.ok && Array.isArray(rr.accounts)) {
        P.accounts = rr.accounts;
        renderSideCard();
      }
    }).catch(() => {});
  } catch (_) {
    P.activeId = prev;
    renderSideCard();
    renderYggSaved();
  }
}

async function deleteAccountById(id) {
  if (!id) return;
  if (P.confirmDelId !== id) {
    P.confirmDelId = id;
    renderMsCombo();
    renderYggSaved();
    if (P.confirmTimer) clearTimeout(P.confirmTimer);
    P.confirmTimer = setTimeout(() => {
      P.confirmDelId = '';
      renderMsCombo();
      renderYggSaved();
    }, 3500);
    return;
  }
  P.confirmDelId = '';
  if (P.confirmTimer) { clearTimeout(P.confirmTimer); P.confirmTimer = null; }
  try {
    const r = await apiPost('/api/accounts/delete', { id });
    if (r && r.ok) {
      P.accounts = r.accounts || [];
      P.activeId = r.active_id || '';
      renderSideCard();
      renderMsChoice();
      renderMsCombo();
      renderYggDatalist();
      renderYggSaved();
      toast('已移除该账号', 'ok');
    } else {
      toast((r && r.error) || '删除失败', 'error');
    }
  } catch (e) {
    toast('删除失败：' + (e.message || e), 'error');
  }
}

async function openUrlSafe(url) {
  try {
    const r = await apiPost('/api/accounts/open-url', { url });
    if (!r || !r.ok) toast((r && r.error) || '无法打开网页', 'error');
  } catch (e) {
    toast('打开网页失败：' + (e.message || e), 'error');
  }
}

/* ---------------- 事件处理（全部绑定在弹窗内部） ---------------- */
function onDialogInput(e) {
  const t = e.target;
  if (!t) return;
  if (t.id === 'psl-ms-cid') P.clientIdDraft = t.value;
  if (t.id === 'psl-ygg-url') P.customUrl = t.value;
  if (t.id === 'psl-ygg-user') {
    P.yggUserDraft = t.value;
    const linkBtn = document.getElementById('psl-ygg-link-btn');
    if (linkBtn) {
      const want = t.value.trim() ? '找回密码' : '注册账号';
      if (linkBtn.textContent !== want) linkBtn.textContent = want;
    }
  }
}

function onDialogChange(e) {
  const t = e.target;
  if (!t || t.id !== 'psl-ygg-remember') return;
  P.rememberUser = !!t.checked;
  if (P.rememberUser) {
    lsSet(LS_REMEMBER_KEY, '1');
    lsSet(LS_LAST_USER_KEY, P.yggUserDraft.trim());
  } else {
    lsSet(LS_REMEMBER_KEY, '0');
    lsDel(LS_LAST_USER_KEY);
  }
}

async function onDialogClick(e) {
  const inSelect = e.target && e.target.closest && e.target.closest('.psl-pcl-select, .psl-pcl-select--srvbar');
  const comboAct = e.target && e.target.closest && e.target.closest('[data-psl-act]');
  const actName = comboAct ? comboAct.getAttribute('data-psl-act') : '';
  if (!inSelect && actName !== 'ms-combo-toggle' && actName !== 'ygg-srv-toggle') {
    if (P.msOpen || P.srvOpen) closeMenus();
  }

  const btn = e.target.closest('[data-psl-act]');
  if (!btn || btn.disabled) return;
  const act = btn.getAttribute('data-psl-act');
  if (act === 'noop') return;
  if (act === 'close') {
    const dlg = document.getElementById('psl-login-dialog');
    if (dlg) dlg.close();
    return;
  }
  if (act === 'tab') { switchTab(btn.getAttribute('data-tab')); return; }
  if (act === 'ms-combo-toggle') { toggleMsMenu(); return; }
  if (act === 'ygg-srv-toggle') { toggleSrvMenu(); return; }
  if (act === 'ms-pick') {
    P.msChoice = btn.getAttribute('data-id') || '__new__';
    closeMenus();
    renderMsCombo();
    return;
  }
  if (act === 'ms-del' || act === 'ygg-del') {
    e.stopPropagation();
    deleteAccountById(btn.getAttribute('data-id'));
    return;
  }
  if (act === 'ygg-use') { selectAccountById(btn.getAttribute('data-id')); return; }
  if (act === 'ms-login') {
    if (P.msChoice && P.msChoice !== '__new__') useExistingMicrosoft(P.msChoice);
    else startMicrosoftLogin();
    return;
  }
  if (act === 'open-buy') { openUrlSafe(MC_BUY_URL); return; }
  if (act === 'open-mc') { openUrlSafe(MC_SITE_URL); return; }
  if (act === 'ms-adv') {
    const cidEl = document.getElementById('psl-ms-cid');
    if (cidEl) P.clientIdDraft = cidEl.value;
    P.showAdv = !P.showAdv;
    if (P.showAdv) P.__advFocus = true;
    renderPanel();
    return;
  }
  if (act === 'ms-copy-code') {
    if (P.flow && await copyText(P.flow.userCode)) toast('验证码已复制', 'ok');
    return;
  }
  if (act === 'ms-open-page') {
    if (P.flow) openUrlSafe(P.flow.uri);
    return;
  }
  if (act === 'ms-cancel') {
    const fid = P.flow ? P.flow.flowId : '';
    if (fid) { try { await apiPost('/api/accounts/microsoft/cancel', { flow_id: fid }); } catch (_) {} }
    if (P.pollTimer) { clearTimeout(P.pollTimer); P.pollTimer = null; }
    P.flow = null;
    P.msError = '';
    renderPanel();
    return;
  }
  if (act === 'ygg-preset') {
    const pre = btn.getAttribute('data-preset') === 'littleskin' ? 'littleskin' : 'custom';
    closeMenus();
    const urlEl = document.getElementById('psl-ygg-url');
    P.preset = pre;
    if (pre === 'littleskin') {
      if (urlEl) { P.customUrl = urlEl.value.trim() !== LITTLESKIN_URL ? urlEl.value : P.customUrl; urlEl.value = LITTLESKIN_URL; }
    } else {
      if (urlEl) urlEl.value = (P.customUrl && P.customUrl !== LITTLESKIN_URL) ? P.customUrl : '';
      P.__urlFocus = true;
    }
    renderPanel();
    return;
  }
  if (act === 'ygg-link') {
    const isReg = !P.yggUserDraft.trim();
    let target = isReg ? LITTLESKIN_REG : LITTLESKIN_FORGOT;
    if (P.preset === 'custom') {
      try {
        const u = new URL(currentServerUrl());
        target = u.origin + (isReg ? '/auth/register' : '/auth/forgot');
      } catch (_) {}
    }
    openUrlSafe(target);
  }
}

export function initAccountLogin() {
  if (P.built) return;
  P.built = true;
  const side = document.getElementById('v7-side');
  if (side && !document.getElementById('psl-side-acc')) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'psl-side-acc';
    btn.className = 'psl-side-acc';
    btn.setAttribute('aria-haspopup', 'dialog');
    btn.setAttribute('aria-controls', 'psl-login-dialog');
    btn.addEventListener('click', openAccountDialog);
    side.appendChild(btn);
  }
  renderSideCard();
  loadAccounts();
}

export function openAccountDialog(tab) {
  const dlg = ensureDialog();
  if (tab === 'ms' || tab === 'ygg') P.tab = tab;
  const list = msAccounts();
  if (!P.msChoice || (P.msChoice !== '__new__' && !list.some((a) => a.id === P.msChoice))) {
    const cur = list.find((a) => a.id === P.activeId) || list[0];
    P.msChoice = cur ? cur.id : '__new__';
  } else if (P.msChoice === '__new__' && list.length) {
    const cur = list.find((a) => a.id === P.activeId);
    if (cur) P.msChoice = cur.id;
  }
  renderSideCard();
  renderPanel();
  if (!dlg.open) dlg.showModal();
  // 重新落位初始折叠状态，保证打开即完整展开、无锁高残留
  renderPanel();
  // 打开时后台同步一次最新账号与头像（只刷列表/下拉项，不碰输入草稿）
  apiGet('/api/accounts').then((r) => {
    if (r && r.ok && Array.isArray(r.accounts)) {
      P.accounts = r.accounts;
      P.activeId = r.active_id || '';
      renderSideCard();
      if (dlg.open) {
        renderMsCombo();
        renderYggSaved();
        renderYggDatalist();
      }
    }
  }).catch(() => {});
}
