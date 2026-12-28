import '../icons/icons.js';
import { GLOBAL_INSTANCES_SVG, GLOBAL_TOOLS_SVG } from '../icons/icons.js';
import { $, NAV_ITEMS, S, apiGet, esc, icon } from './01-core-state.js';
import { renderHome } from './03-overview.js';
import { renderInstances } from './04-instances.js';
import { navTo, renderChrome, installGearForgeBridge } from './05-chrome-nav.js';
import { ensureToolsSection, renderTools } from './14-tools.js';
import { ensureLogPlainUI, maybeAutoRefreshLogDigest, syncLogDigestView } from './15-logs-plain.js';
import { ensureModManagerUI, maybeRefreshModManager, syncModManagerView } from './16-mod-manager.js';
import { ensureSkinSetupCard, syncSkinSetupCard } from './17-skin-setup.js';
import { ensureGuideUI, syncBackupsStorageCard } from './18-guide.js';
import { initLiveBg } from './19-bg-live.js';
import { syncTunnelCard } from './20-tunnel.js';
import { initCustomSelects } from './21-select-box.js';
import { installSmoothDetails } from './22-smooth-folds.js';
import { initMotionKit } from './23-motion-kit.js';
import { initAccountLogin } from './24-account-login.js';
import { initFriendsCard } from './25-friends.js';
import { initPackJoin } from './26-pack-join.js';
import { bindEvents } from './10-events.js';
import { initNativeFrame } from './11-native-frame.js';

try { installGearForgeBridge(); } catch (e) {}
setTimeout(() => { try { installGearForgeBridge(); } catch (e) {} }, 0);

  /* ---------------- 数据加载 ---------------- */
  export async function refreshCore() {
    try {
      const [st, ip, mm, cfg, caps] = await Promise.all([
        apiGet('/api/state'),
        apiGet('/api/instances'),
        apiGet('/api/memory'),
        apiGet('/api/settings').catch(() => null),
        apiGet('/api/capabilities').catch(() => null),
      ]);
      S.st = st; S.instances = ip; S.memory = mm; S.settings = cfg;
      S.caps = (caps && caps.ok) ? caps : null;
      S.apiError = '';
    } catch (e) {
      S.apiError = e.message || '请求失败';
    }
  }
  export async function loadSecondary(force = false) {
    const [m, b, p] = await Promise.allSettled([apiGet('/api/mods'), apiGet('/api/backups'), apiGet('/api/players')]);
    S.mods = m.status === 'fulfilled' ? m.value : null;
    if (b.status === 'fulfilled' && Array.isArray(b.value)) S.backups = b.value;
    else if (b.status !== 'fulfilled') S.backups = [];
    S.players = p.status === 'fulfilled' && Array.isArray(p.value) ? p.value : null;
  }
  export async function loadLogsTail(force = false) {
    try {
      const d = await apiGet('/api/logs?lines=80');
      const lines = Array.isArray(d && d.lines) ? d.lines : [];
      S.logs = lines;
      S.logsErr = '';
    } catch (e) {
      S.logsErr = e.message || '请求失败';
      S.logs = null;
    }
  }

  export async function pollOnce(doSecondary = false) {
    if (S.polling) return;
    S.polling = true;
    try {
      await refreshCore();
      S.pollCount += 1;
      if (doSecondary || S.pollCount === 1 || S.pollCount % 3 === 0) await loadSecondary();
      const status = S.st && S.st.status;
      if (status === 'starting' || status === 'stopping' || (status === 'stopped' && S.st && S.st.error) || (status === 'running' && S.view === 'overview')) {
        await loadLogsTail();
      }
      renderAll();
    if (S.view === 'config') syncSkinSetupCard();
    if (S.view === 'invite') syncTunnelCard(false);
    maybeAutoRefreshLogDigest();
    maybeRefreshModManager();
    } finally {
      S.polling = false;
    }
  }

  export function renderAll(force = false) {
    renderChrome(force);
    renderHome(force);
    if (S.view === 'instances') renderInstances(force);
    if (S.view === 'tools') renderTools(force);
    syncBackupsStorageCard();
    if (S.view === 'invite') syncTunnelCard(false);
  }

  /* ---------------- 构建静态外壳 ---------------- */
  export function buildShell() {
    const sidebar = $('.gf-sidebar');
    const brandVer = $('.gf-brand-ver');
    if (brandVer) brandVer.textContent = '多实例开服工作台';

    // 顶栏标题区
    const heading = $('.gf-topbar-heading');
    if (heading && !$('#v7-heading')) {
      const h = document.createElement('div');
      h.id = 'v7-heading';
      h.innerHTML = `<div class="v7-crumb-row"><button type="button" id="v7-back" class="v7-back-btn" data-v7-act="back-overview" hidden>← 启动</button><div id="v7-crumb" class="v7-crumb"></div></div><div id="v7-top-title" class="v7-top-title">启动</div>`;
      heading.insertBefore(h, heading.firstChild);
    }
    const actions = $('.gf-topbar-actions');
    if (actions && !$('#v7-top-status')) {
      const pill = document.createElement('span');
      pill.id = 'v7-top-status';
      pill.className = 'v7-badge v7-top-badge';
      pill.setAttribute('role', 'status');
      pill.setAttribute('aria-live', 'polite');
      pill.setAttribute('data-st', 'unknown');
      pill.innerHTML = '<span class="v7-dot" aria-hidden="true"></span><span id="v7-top-status-text">读取中</span>';
      actions.insertBefore(pill, actions.firstChild);
    }

    // 侧栏
    if (sidebar && !$('#v7-side')) {
      const side = document.createElement('div');
      side.id = 'v7-side';
      side.className = 'v7-side';
      side.innerHTML = `
        <div class="v7-side-scroll">
          <button type="button" id="v7-inst-switch" class="v7-inst-switch" aria-haspopup="menu" aria-expanded="false" aria-controls="v7-inst-menu" data-v7-act="toggle-menu" aria-label="切换或导入实例">
            <span class="v7-dot" data-st="unknown" aria-hidden="true"></span>
            <span class="v7-inst-switch-main">
              <span class="v7-inst-switch-name">加载中…</span>
              <span class="v7-inst-switch-meta">等待后端状态</span>
            </span>
            <span class="v7-inst-switch-caret" aria-hidden="true">▾</span>
          </button>
          <button type="button" id="v7-open-wizard" data-v7-act="open-wizard" style="display:none" aria-hidden="true" tabindex="-1"></button>
          <div id="v7-nav-inst" class="v7-nav" role="navigation" aria-label="当前实例导航">
            ${NAV_ITEMS.map((it) => `<button type="button" class="gf-nav-item" data-v7-view="${it.view}" ${it.title ? `title="${esc(it.title)}"` : ''}>
              ${icon(it.view === 'overview' ? 'play' : it.icon)}
              <span class="gf-nav-text">${esc(it.label)}</span>
              ${it.badge ? '<span class="gf-nav-badge"></span>' : ''}
            </button>`).join('')}
          </div>
          <div id="v7-nav-global-wrap" class="v7-nav" role="navigation" aria-label="全局导航">
            <div class="v7-nav-sep" aria-hidden="true"></div>
            <button type="button" class="gf-nav-item" id="v7-nav-allinst" data-v7-act="nav" data-view="instances">
              ${GLOBAL_INSTANCES_SVG}
              <span class="gf-nav-text">全部实例</span>
            </button>
            <button type="button" class="gf-nav-item" id="v7-nav-tools" data-v7-act="open-tools" title="内存清理、模组搜索与下载、端口与 Java 检测">
              ${GLOBAL_TOOLS_SVG}
              <span class="gf-nav-text">工具箱</span>
            </button>
            <div class="v7-res" aria-label="本机资源">
              <div class="v7-res-head"><span>本机内存（全局）</span></div>
              <div id="v7-res-val" class="v7-res-val">读取中…</div>
              <div class="v7-res-bar" aria-hidden="true"><i id="v7-res-bar-fill" style="width:0%"></i></div>
              <div class="v7-res-actions">
                <button type="button" id="v7-clean-btn" class="gf-btn gf-btn--secondary gf-btn--sm" data-v7-act="clean-memory" title="全局操作：收紧本机其它进程工作集以释放可用内存">
                  ${icon('refresh', 'gf-icon gf-icon--sm')}<span>清理内存</span>
                </button>
              </div>
            </div>
          </div>
        </div>`;
      // 插到品牌与旧 nav 之间；旧 nav/footer 由 CSS 隐藏
      const oldNav = $('.gf-nav', sidebar);
      if (oldNav) sidebar.insertBefore(side, oldNav); else sidebar.appendChild(side);
    }

    // 切换菜单（挂 body，避免 overflow 裁剪）
    if (!document.getElementById('v7-inst-menu')) {
      const menu = document.createElement('div');
      menu.id = 'v7-inst-menu';
      menu.className = 'v7-menu';
      menu.setAttribute('role', 'menu');
      menu.setAttribute('aria-label', '切换当前实例');
      document.body.appendChild(menu);
    }

    // 概览容器
    const overview = document.getElementById('view-overview');
    if (overview && !document.getElementById('v7-home')) {
      const home = document.createElement('div');
      home.id = 'v7-home';
      overview.appendChild(home);
    }

    // 全部实例视图
    if (!document.getElementById('view-instances')) {
      const sec = document.createElement('section');
      sec.id = 'view-instances';
      sec.setAttribute('aria-label', '全部实例');
      const vp = $('.gf-viewport') || $('main');
      if (vp) vp.appendChild(sec); else document.body.appendChild(sec);
    }
    ensureToolsSection();
    ensureLogPlainUI();
    ensureModManagerUI();
    ensureSkinSetupCard();

    // 弹窗：实例新建/编辑
    if (!document.getElementById('v7-inst-dialog')) {
      const dlg = document.createElement('dialog');
      dlg.id = 'v7-inst-dialog';
      dlg.className = 'v7-dialog';
      dlg.setAttribute('aria-labelledby', 'v7-dlg-title');
      dlg.innerHTML = `<form id="v7-inst-form" class="v7-dialog-inner" novalidate>
        <div class="v7-dialog-head">
          <h3 id="v7-dlg-title" class="v7-dialog-title">实例设置</h3>
          <p id="v7-dlg-sub" class="v7-dialog-sub" hidden></p>
          <button type="button" class="v7-dialog-x" data-v7-act="close-inst-dialog" aria-label="关闭对话框">×</button>
        </div>
        <div class="v7-dialog-body">
        <p id="v7-form-error" class="v7-warn-strip" role="alert" hidden style="margin:0"></p>
        <div class="v7-form-sec">基本信息</div>
        <div class="v7-form-grid">
          <div class="v7-field"><label for="v7-f-name">实例名称</label><input id="v7-f-name" type="text" maxlength="80" placeholder="例如：周末联机服" autofocus></div>
          <div class="v7-field"><label for="v7-f-pack">整合包 / 版本描述</label><input id="v7-f-pack" type="text" maxlength="80" placeholder="例如 Create 6.0（可留空）"></div>
          <div class="v7-field is-full"><label for="v7-f-dir">服务端目录</label><input id="v7-f-dir" type="text" placeholder="例如 D:/Servers/MyServer" spellcheck="false"></div>
          <div class="v7-field is-full"><label for="v7-f-cmods">客户端 mods 目录</label><input id="v7-f-cmods" type="text" placeholder="可留空" spellcheck="false"></div>
          <div class="v7-field"><label for="v7-f-mc">Minecraft 版本</label><input id="v7-f-mc" type="text" maxlength="40" placeholder="例如 1.21.1"></div>
          <div class="v7-field"><label for="v7-f-loader">加载器</label><input id="v7-f-loader" type="text" maxlength="80" placeholder="例如 NeoForge 21.1.192"></div>
        </div>
        <div class="v7-form-sec">内存与备份</div>
        <div class="v7-form-grid">
          <div class="v7-field"><label for="v7-f-memmode">内存模式</label><select id="v7-f-memmode" class="gf-select"><option value="manual">手动指定</option><option value="auto">自动分配</option></select></div>
          <div class="v7-field"><label for="v7-f-memgb">内存（GB）</label><input id="v7-f-memgb" type="number" min="1" max="64" step="1" value="8"></div>
          <div class="v7-field"><label for="v7-f-biv">定时备份间隔（分钟，0 关闭）</label><input id="v7-f-biv" type="number" min="0" max="1440" step="1" value="0"></div>
          <div class="v7-field"><label for="v7-f-bkeep">保留备份份数</label><input id="v7-f-bkeep" type="number" min="1" max="100" step="1" value="10"></div>
        </div>
        <div class="v7-form-sec">脚本</div>
        <div class="v7-form-grid">
          <div class="v7-field"><label for="v7-f-pre">启动前脚本（.bat）</label><input id="v7-f-pre" type="text" placeholder="可留空" spellcheck="false"></div>
          <div class="v7-field"><label for="v7-f-post">停止后脚本（.bat）</label><input id="v7-f-post" type="text" placeholder="可留空" spellcheck="false"></div>
        </div>
        </div>
        <div class="v7-dialog-actions">
          <button type="button" class="gf-btn gf-btn--ghost" data-v7-act="close-inst-dialog">取消</button>
          <button type="submit" id="v7-form-save" class="gf-btn gf-btn--primary"><span>保存</span></button>
        </div>
      </form>`;
      document.body.appendChild(dlg);
    }

    // 确认弹窗（全站唯一确认框，openConfirmDialog / askConfirm 均收编至此）
    if (!document.getElementById('v7-confirm-dialog')) {
      const dlg = document.createElement('dialog');
      dlg.id = 'v7-confirm-dialog';
      dlg.className = 'v7-dialog v7-dialog--sm psl-cmsg-dialog';
      dlg.setAttribute('aria-labelledby', 'v7-confirm-title');
      dlg.innerHTML = `<form id="v7-confirm-form" class="v7-dialog-inner">
        <div class="v7-dialog-head"><h3 id="v7-confirm-title" class="v7-dialog-title">确认操作</h3></div>
        <div class="v7-dialog-body"><p id="v7-confirm-msg" class="v7-dialog-msg"></p></div>
        <div class="v7-dialog-actions psl-cmsg-actions">
          <button type="submit" id="v7-confirm-ok" class="gf-btn psl-btn--hl">确认</button>
          <button type="button" id="v7-confirm-third" class="gf-btn" hidden></button>
          <button type="button" id="v7-confirm-cancel" class="gf-btn">取消</button>
        </div>
      </form>`;
      document.body.appendChild(dlg);
    }

    // 环境设置弹窗（全局 Java 路径）
    if (!document.getElementById('v7-env-dialog')) {
      const dlg = document.createElement('dialog');
      dlg.id = 'v7-env-dialog';
      dlg.className = 'v7-dialog v7-dialog--sm';
      dlg.setAttribute('aria-labelledby', 'v7-env-title');
      dlg.innerHTML = `<form id="v7-env-form" class="v7-dialog-inner" novalidate>
        <div class="v7-dialog-head">
          <h3 id="v7-env-title" class="v7-dialog-title">环境设置</h3>
          <button type="button" class="v7-dialog-x" data-v7-act="close-env-dialog" aria-label="关闭环境设置">×</button>
        </div>
        <div class="v7-dialog-body">
          <p id="v7-env-error" class="v7-warn-strip" role="alert" hidden style="margin:0"></p>
          <div class="v7-field">
            <label for="v7-env-java">Java 运行时路径</label>
            <input id="v7-env-java" type="text" spellcheck="false" placeholder="例如 D:/Java21/jdk-21.x/bin/java.exe">
          </div>
        </div>
        <div class="v7-dialog-actions">
          <button type="button" class="gf-btn gf-btn--ghost" data-v7-act="close-env-dialog">取消</button>
          <button type="submit" id="v7-env-save" class="gf-btn gf-btn--primary"><span>保存</span></button>
        </div>
      </form>`;
      document.body.appendChild(dlg);
    }

    // 拖入 / 导入向导弹窗
    if (!document.getElementById('v7-wiz-dialog')) {
      const dlg = document.createElement('dialog');
      dlg.id = 'v7-wiz-dialog';
      dlg.className = 'v7-dialog v7-wiz-dialog';
      dlg.setAttribute('aria-labelledby', 'v7-wiz-title');
      dlg.innerHTML = `<div class="v7-dialog-inner">
        <div class="v7-dialog-head">
          <h3 id="v7-wiz-title" class="v7-dialog-title">导入服务器包</h3>
          <button type="button" class="v7-dialog-x" data-v7-act="close-wizard" aria-label="关闭导入向导">×</button>
        </div>
        <div class="v7-dialog-body" id="v7-wiz-body">
          <div id="v7-wiz-caps" class="v7-note" style="display:none"></div>
          <div id="v7-wiz-drop" class="v7-dropzone" tabindex="0" role="button" aria-label="拖入 ZIP 或 mrpack 包，或点击选择文件">
            ${icon('plus', 'gf-icon')}
            <div><b>拖入 ZIP / .mrpack 包，或点击选择文件</b>
            <span id="v7-wiz-drop-sub">也可以登记本机已有的服务端文件夹</span></div>
            <input type="file" id="v7-wiz-file" accept=".zip,.mrpack,application/zip" hidden>
          </div>
          <div class="v7-wiz-pathrow">
            <label for="v7-wiz-path">本机目录 / ZIP 路径</label>
            <div class="v7-wiz-pathbar">
              <input id="v7-wiz-path" type="text" spellcheck="false" placeholder="例如 D:/Servers/MyServer 或 整合包.zip">
              <button type="button" class="gf-btn gf-btn--secondary" id="v7-wiz-identify-btn" data-v7-act="wiz-identify-path">识别</button>
            </div>
          </div>
          <div id="v7-wiz-result" aria-live="polite"></div>
        </div>
        <div class="v7-dialog-actions v7-wiz-foot-clean">
          <button type="button" class="gf-btn gf-btn--ghost" data-v7-act="open-guide" data-topic="packs">导入说明 →</button>
          <button type="button" class="gf-btn gf-btn--secondary" data-v7-act="wiz-to-manual">手动填写已有目录</button>
        </div>
      </div>`;
      document.body.appendChild(dlg);
    }

    // Toast 栈
    if (!document.getElementById('v7-toasts')) {
      const ts = document.createElement('div');
      ts.id = 'v7-toasts';
      ts.setAttribute('aria-live', 'polite');
      ts.setAttribute('aria-atomic', 'false');
      document.body.appendChild(ts);
    }

    // 侧栏/顶栏里的导航点击（v7 自有按钮）
    if (!window.__v7NavBound) {
      window.__v7NavBound = true;
      document.addEventListener('click', (e) => {
        // 只匹配真正的侧栏导航按钮，严禁用裸 [data-v7-view]（body 上也有 data-v7-view，会把页面内任意点击误判成重复切页导航导致闪烁）
        const b = e.target.closest('button[data-v7-view], .gf-nav-item[data-v7-view]');
        if (b && b !== document.body && !b.disabled) { navTo(b.getAttribute('data-v7-view')); if (b.getAttribute('data-v7-view') === 'logs') syncLogDigestView(false); if (b.getAttribute('data-v7-view') === 'mods') syncModManagerView(); }
      });
    }
  }

  /* ---------------- 启动 ---------------- */
  export async function boot() {
    if (window.__v7BootStarted) return;
    window.__v7BootStarted = true;
    const sp = (p, t) => { try { if (window.__mcscSplash) window.__mcscSplash.set(p, t); } catch (_) {} };
    sp(30, '正在搭建工作台…');
    buildShell();
    initAccountLogin();
    initFriendsCard();
    initPackJoin();
    ensureGuideUI();
    initLiveBg();
    initCustomSelects();
    import('./27-pcl-controls.js').then((m) => m.installPclControls()).catch(() => {});
    installSmoothDetails();
    bindEvents();
    initNativeFrame();
    renderChrome(true);
    initMotionKit();
    sp(52, '正在连接本地服务…');
    // 核心状态与次级数据互不依赖，并行拉取缩短开屏等待
    const coreP = refreshCore().then((v) => { sp(76, '正在读取实例与服务器状态…'); return v; });
    const secP = loadSecondary(true).then((v) => { sp(90, '正在整理模组与备份…'); return v; });
    await Promise.all([coreP, secP]);
    if (S.st && S.st.status === 'stopped' && S.st.error) await loadLogsTail();
    renderAll(true);
    sp(97, '即将进入…');
    setInterval(() => { pollOnce(false); }, 2000);
    if (window.__mcscSplash) window.__mcscSplash.done();
  }

  const bootStart = () => { boot().catch((err) => { console.error('[v7 boot]', err); try { window.__mcscSplash && window.__mcscSplash.done({ force: true }); } catch (_) {} }); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bootStart, { once: true });
  else bootStart();
