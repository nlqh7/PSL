import { $, $$, NAV_ITEMS, S, STATUS_LABEL, VIEW_TITLES, curInst, esc, instList, isFailed, memStatus, statusOf, toast, topPillMeta, usableInfo } from './01-core-state.js';
import { renderInstances } from './04-instances.js';
import { renderTools } from './14-tools.js';
import { loadLogsTail, loadSecondary } from './12-boot.js';

  /* ---------------- 侧栏 / 顶栏 / 切换器 ---------------- */
  export function renderChrome(force = false) {
    const list = instList();
    const inst = curInst();
    const ui = usableInfo();
    const status = statusOf();
    const failed = isFailed();
    const meta = (S.st && S.st.instances || []).find((m) => m && inst && m.id === inst.id);
    const missing = !!(inst && meta && meta.exists === false);
    const ms = memStatus();
    const backupCount = S.backups.length || (S.st && S.st.backup_count) || 0;
    const onlineCount = S.players ? S.players.filter((p) => p && p.online).length : null;

    const sideSig = JSON.stringify([
      list.length, inst && inst.id, inst && inst.name, inst && inst.pack, inst && inst.mc, inst && inst.loader,
      status, failed, missing, backupCount, S.mods ? (S.mods.only_client || []).length + (S.mods.only_server || []).length + (S.mods.size_diff || []).length : null,
      S.mods && S.mods.server_count, S.players ? [onlineCount, S.players.length] : null,
      ms && [ms.avail_gb, ms.total_gb, ms.load_pct], S.busy.clean, S.view, S.apiError,
    ]);
    if (force || sideSig !== S.sideSig) {
      S.sideSig = sideSig;
      // 切换器按钮
      const sw = $('#v7-inst-switch');
      if (sw) {
        // 不设置原生 title，避免鼠标停留在实例切换按钮上或启动揭开主窗时弹出黑框 tooltip
        if (sw.hasAttribute('title')) sw.removeAttribute('title');
        const dot = sw.querySelector('.v7-dot');
        const nameEl = sw.querySelector('.v7-inst-switch-name');
        const metaEl = sw.querySelector('.v7-inst-switch-meta');
        if (S.apiError) {
          if (dot) dot.setAttribute('data-st', 'unknown');
          if (nameEl) nameEl.textContent = (inst && inst.name) || '后端失联';
          if (metaEl) metaEl.textContent = '无法连接本地后端 · 状态未知';
          sw.setAttribute('aria-label', '无法连接本地后端，状态未知；点击查看实例菜单');
        } else if (!inst || !list.length) {
          if (dot) dot.setAttribute('data-st', 'unknown');
          if (nameEl) nameEl.textContent = '未选择实例';
          if (metaEl) metaEl.textContent = '点击新建或导入';
          sw.setAttribute('aria-label', '未选择实例，点击打开实例菜单');
        } else {
          const ds = missing ? 'failed' : failed ? 'failed' : status === 'unknown' ? 'unknown' : status;
          if (dot) dot.setAttribute('data-st', ds);
          if (nameEl) nameEl.textContent = inst.name || '未命名实例';
          if (metaEl) metaEl.textContent = `${inst.pack || '整合包未填写'}${inst.mc ? ' · MC ' + inst.mc : ''}${missing ? ' · 目录缺失' : ''}`;
          const stateLbl = missing ? '目录缺失' : failed ? '启动失败' : STATUS_LABEL[status] || '状态未知';
          sw.setAttribute('aria-label', `当前实例：${inst.name || '未命名实例'}，状态：${stateLbl}，点击切换或管理实例`);
        }
      }
      // 导航禁用与徽章
      const usable = ui.ok;
      NAV_ITEMS.forEach((it) => {
        const btn = $(`#v7-nav-inst [data-v7-view="${it.view}"]`);
        if (!btn) return;
        const needDisable = it.view !== 'overview' && !usable;
        btn.disabled = needDisable;
        if (needDisable) btn.title = '请先选择或创建有效的服务器实例';
        else btn.removeAttribute('title');
        if (it.badge === 'backups') {
          const b = btn.querySelector('.gf-nav-badge');
          if (b) {
            b.textContent = usable ? String(backupCount) : '0';
            b.style.visibility = usable ? '' : 'hidden';
          }
        } else if (it.badge === 'mods') {
          const b = btn.querySelector('.gf-nav-badge');
          if (b) b.style.visibility = usable ? '' : 'hidden';
          if (b) {
            if (S.mods) {
              const diff = (S.mods.only_client || []).length + (S.mods.only_server || []).length + (S.mods.size_diff || []).length;
              b.textContent = diff > 0 ? `${diff} 差异` : String(S.mods.server_count ?? 0);
              b.classList.toggle('gf-nav-badge--warn', diff > 0);
            } else {
              b.textContent = '—';
              b.classList.remove('gf-nav-badge--warn');
            }
          }
        } else if (it.badge === 'players') {
          const b = btn.querySelector('.gf-nav-badge');
          if (b) b.style.visibility = usable ? '' : 'hidden';
          if (b) {
            if (!S.players) b.textContent = '—';
            else if (status === 'running') b.textContent = `${onlineCount}/${S.players.length}`;
            else b.textContent = String(S.players.length);
          }
        }
      });
      // 全局资源
      const resVal = $('#v7-res-val');
      if (resVal) {
        resVal.innerHTML = ms
          ? `可用 <b>${esc(ms.avail_gb)}</b> / ${esc(ms.total_gb)} GB · 负载 ${esc(ms.load_pct)}%`
          : (S.apiError ? '无法读取' : '未知');
      }
      const bar = $('#v7-res-bar-fill');
      if (bar) bar.style.width = ms && Number.isFinite(Number(ms.load_pct)) ? `${Math.max(0, Math.min(100, Number(ms.load_pct)))}%` : '0%';
      const cleanBtn = $('#v7-clean-btn');
      if (cleanBtn) {
        cleanBtn.disabled = !!S.busy.clean || !!S.apiError;
        const lbl = cleanBtn.querySelector('span');
        if (lbl) lbl.textContent = S.busy.clean ? '清理中…' : '清理内存';
        cleanBtn.title = S.apiError ? '后端失联，暂时无法清理内存' : '全局操作：收紧本机其它进程工作集以释放可用内存';
      }
      const allBtn = $('#v7-nav-allinst');
      if (allBtn) {
        allBtn.classList.toggle('is-active', S.view === 'instances');
        if (S.view === 'instances') allBtn.setAttribute('aria-current', 'page');
        else allBtn.removeAttribute('aria-current');
      }
      const toolsBtn = $('#v7-nav-tools');
      if (toolsBtn) {
        toolsBtn.classList.toggle('is-active', S.view === 'tools');
        if (S.view === 'tools') toolsBtn.setAttribute('aria-current', 'page');
        else toolsBtn.removeAttribute('aria-current');
      }
      const guideBtn = $('#v7-nav-guide');
      if (guideBtn) {
        guideBtn.classList.toggle('is-active', S.view === 'guide');
        if (S.view === 'guide') guideBtn.setAttribute('aria-current', 'page');
        else guideBtn.removeAttribute('aria-current');
      }
      document.body.dataset.v7View = S.view;
      // 当前视图导航高亮
      $$('#v7-nav-inst [data-v7-view]').forEach((b) => {
        const on = S.view !== 'instances' && S.view !== 'tools' && S.view !== 'guide' && b.getAttribute('data-v7-view') === S.view;
        b.classList.toggle('is-active', on);
        if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
      });
    }

    // 顶栏状态徽标（与概览状态同源）+ 返回按钮
    const topPill = $('#v7-top-status');
    if (topPill) {
      const m = topPillMeta();
      if (topPill.getAttribute('data-st') !== m.st) topPill.setAttribute('data-st', m.st);
      const tx = $('#v7-top-status-text');
      if (tx && tx.textContent !== m.label) tx.textContent = m.label;
      topPill.setAttribute('aria-label', '当前状态：' + m.label);
    }
    const backBtn = $('#v7-back');
    if (backBtn) {
      const showBack = S.view !== 'overview';
      backBtn.hidden = !showBack;
      const bt = S.view === 'instances' ? '← 返回启动' : '← 返回启动';
      if (backBtn.textContent !== bt) backBtn.textContent = bt;
    }
    // 顶栏标题
    const crumb = $('#v7-crumb');
    const title = $('#v7-top-title');
    if (title) {
      const t = VIEW_TITLES[S.view] || '启动';
      if (title.textContent !== t) title.textContent = t;
    }
    if (crumb) {
      let html = '';
      if (S.view === 'instances' || S.view === 'tools') {
        html = `<span>${S.view === 'tools' ? '工具' : '全局'}</span><span class="v7-crumb-sep">/</span><b>${S.view === 'tools' ? '本机实用工具箱' : '本机资源与全部实例'}</b>`;
      } else if (inst) {
        html = `<span>当前实例</span><span class="v7-crumb-sep">/</span><b>${esc(inst.name || '未命名实例')}</b>${missing ? '<span class="v7-tag is-danger">目录缺失</span>' : ''}`;
      } else {
        html = `<span>当前实例</span><span class="v7-crumb-sep">/</span><b>未选择实例</b>`;
      }
      if (crumb.dataset.sig !== html) {
        crumb.dataset.sig = html;
        crumb.innerHTML = html;
      }
    }
    if (S.menuOpen) {
      const menu = $('#v7-inst-menu');
      if (menu) buildMenu();
    }
  }

  export function buildMenu() {
    const menu = $('#v7-inst-menu');
    const btn = (S.menuAnchor && S.menuAnchor.isConnected) ? S.menuAnchor : $('#v7-inst-switch');
    if (!menu || !btn) return;
    const list = instList();
    const cur = curInst();
    const stStatus = statusOf();
    const failed = isFailed();
    const busyNow = ['starting', 'running', 'stopping'].includes(stStatus);
    const html = `
      <div class="v7-menu-head">切换当前实例（${list.length}）</div>
      ${list.length ? list.map((x) => {
        const isCur = !!(cur && x.id === cur.id);
        const meta = (S.st && S.st.instances || []).find((m) => m.id === x.id);
        const missing = meta && meta.exists === false;
        const dot = isCur ? (missing || failed ? 'failed' : stStatus) : 'unknown';
        const sub = [x.loader, x.pack, x.mc ? 'MC ' + x.mc : '', `端口 ${x.port || '未知'}`].filter(Boolean).join(' · ');
        const dis = !isCur && (busyNow || !!S.apiError || missing);
        const disTitle = S.apiError ? '后端失联，状态未知，暂不能切换' : busyNow ? '当前实例正在运行/启动/停止中，切换查看需先停止当前服务器' : missing ? '该实例目录缺失，请先编辑目录' : '';
        return `<button type="button" class="v7-menu-item ${isCur ? 'is-cur' : ''}" role="menuitemradio" aria-checked="${isCur}" data-v7-act="${isCur ? 'noop' : 'select-instance'}" data-inst="${esc(x.id)}" ${dis ? `disabled title="${esc(disTitle)}"` : ''}>
          <span class="v7-dot" data-st="${esc(dot)}" aria-hidden="true"></span>
          <span class="v7-menu-item-main"><b>${esc(x.name || x.id)}</b><small>${esc(dis ? sub + ' · ' + disTitle : sub)}</small></span>
          ${isCur ? `<span class="v7-menu-item-tag">当前${missing ? ' · 目录缺失' : ''}</span>` : ''}
        </button>`;
      }).join('') : '<div class="v7-menu-item"><span class="v7-menu-item-main"><b>还没有实例</b><small>先新建或导入一个已有服务端目录</small></span></div>'}
      <div class="v7-menu-foot">
        ${cur ? `<button type="button" role="menuitem" data-v7-act="edit-instance" data-inst="${esc(cur.id)}">当前实例设置</button>` : ''}
        <button type="button" role="menuitem" data-v7-act="open-wizard">导入服务器包</button>
        <button type="button" role="menuitem" data-v7-act="open-add">手动添加目录</button>
        <button type="button" role="menuitem" data-v7-act="nav" data-view="instances">全部实例</button>
      </div>`;
    if (menu.innerHTML !== html) menu.innerHTML = html;
    // 菜单可见后再读取高度定位，避免隐藏态 scrollHeight 不准导致位置跳动
    if (getComputedStyle(menu).display === 'none' || menu.offsetHeight === 0) {
      if (!menu.classList.contains('open')) return;
    }
    const r = btn.getBoundingClientRect();
    const mw = 316;
    let left = Math.round(r.left);
    if (left + mw > window.innerWidth - 8) left = Math.max(8, window.innerWidth - mw - 8);
    const mh = menu.offsetHeight || 260;
    let top = Math.round(r.bottom + 6);
    if (top + mh > window.innerHeight - 10) {
      // 优先向上弹出（侧栏顶部实例卡向下空间大则仍向下）
      const upTop = Math.round(r.top - mh - 6);
      top = upTop >= 8 ? upTop : Math.max(8, Math.round(window.innerHeight - mh - 12));
    }
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
    menu.style.width = `${Math.min(mw, window.innerWidth - 16)}px`;
  }
  function menuMotionReduced() {
    return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  }
  export function openMenu(anchor) {
    const menu = $('#v7-inst-menu');
    const swBtn = $('#v7-inst-switch');
    if (!menu || !swBtn) return;
    S.menuOpen = true;
    S.menuIndex = -1;
    S.menuAnchor = (anchor && anchor.isConnected && anchor !== swBtn) ? anchor : swBtn;
    if (S.menuAnchor === swBtn) swBtn.setAttribute('aria-expanded', 'true');
    menu.style.pointerEvents = '';
    if (menu.getAnimations) menu.getAnimations().forEach((a) => { try { a.cancel(); } catch (_) {} });
    menu.classList.add('open');
    buildMenu();
    if (menu.animate && !menuMotionReduced()) {
      try {
        menu.animate(
          [{ opacity: 0, transform: 'translateY(-6px) scale(0.985)' }, { opacity: 1, transform: 'translateY(0) scale(1)' }],
          { duration: 155, easing: 'cubic-bezier(0.2, 0.85, 0.3, 1)' }
        );
      } catch (_) {}
    }
  }
  export function closeMenu(returnFocus = false) {
    const menu = $('#v7-inst-menu');
    if (!menu || !S.menuOpen) return;
    S.menuOpen = false;
    const swBtn = $('#v7-inst-switch');
    if (swBtn) swBtn.setAttribute('aria-expanded', 'false');
    const target = (S.menuAnchor && S.menuAnchor.isConnected) ? S.menuAnchor : swBtn;
    if (returnFocus && target) target.focus({ preventScroll: true });

    // 轻收束退场后再去掉 .open（隐藏 display:none）；期间重开会取消本动画并保留 .open
    let hiddenDone = false;
    const doHide = () => {
      if (hiddenDone) return;
      hiddenDone = true;
      if (!S.menuOpen) { menu.classList.remove('open'); menu.style.pointerEvents = ''; }
    };
    if (menu.getAnimations) menu.getAnimations().forEach((a) => { try { a.cancel(); } catch (_) {} });
    if (menu.animate && !menuMotionReduced()) {
      menu.style.pointerEvents = 'none';
      try {
        const anim = menu.animate(
          [{ opacity: 1, transform: 'translateY(0)' }, { opacity: 0, transform: 'translateY(-4px)' }],
          { duration: 105, easing: 'cubic-bezier(0.4, 0, 1, 1)' }
        );
        anim.onfinish = doHide;
      } catch (_) {}
    }
    setTimeout(doHide, 130);
  }

  /* ---------------- 导航 ---------------- */
  export const LEGACY_VIEWS = ['overview', 'invite', 'backups', 'config', 'players', 'mods', 'logs'];
  export function installGearForgeBridge() {
    if (!window.GearForge) return;
    window.GearForge.__v7ActiveNav = navTo;
    if (window.GearForge.__v7NavBridge) return;
    const legacy = window.GearForge.switchView.bind(window.GearForge);
    window.GearForge.__v7RawSwitch = legacy;
    window.GearForge.switchView = function (view, ...rest) {
      return navTo(view);
    };
    window.GearForge.__v7NavBridge = true;
  }
  export function navTo(view) {
    // 已在当前页且对应视图已激活时，重复点当前页签直接忽略（PCL 习惯），不触发整页强制重绘
    if (view && view === S.view) {
      const curSec = view === 'instances' ? $('#view-instances')
        : view === 'tools' ? $('#view-tools')
        : view === 'guide' ? $('#view-guide')
        : $(`#view-${view}`);
      if (curSec && curSec.classList.contains('is-active')) return;
    }
    if (view === 'instances' || view === 'tools' || view === 'guide') {
      S.view = view;
      $$('.gf-view, #view-instances, #view-tools').forEach((sec) => sec.classList.remove('is-active'));
      const id = view === 'instances' ? '#view-instances' : view === 'tools' ? '#view-tools' : '#view-guide';
      const vi = $(id);
      if (vi) vi.classList.add('is-active');
      document.body.dataset.v7View = view;
      renderChrome(true);
      if (view === 'instances') renderInstances(true);
      else if (view === 'tools') renderTools(true);
      else import('./18-guide.js').then((m) => m.renderGuidePage());
      return;
    }
    if (!LEGACY_VIEWS.includes(view)) return;
    if (view !== 'overview' && !usableInfo().ok) {
      toast('请先选择或创建有效的服务器实例', 'warn');
      return;
    }
    const vi = $('#view-instances');
    if (vi) vi.classList.remove('is-active');
    const vt = $('#view-tools');
    if (vt) vt.classList.remove('is-active');
    const vg = $('#view-guide');
    if (vg) vg.classList.remove('is-active');
    S.view = view;
    document.body.dataset.v7View = view;
    const rawSwitch = window.GearForge && (window.GearForge.__v7RawSwitch || window.GearForge.switchView);
    if (typeof rawSwitch === 'function') {
      if (window.GearForge) window.GearForge.__v7InRawSwitch = true;
      try { rawSwitch(view); } finally {
        if (window.GearForge) window.GearForge.__v7InRawSwitch = false;
      }
    } else {
      $$('.gf-view').forEach((sec) => sec.classList.toggle('is-active', sec.id === `view-${view}`));
    }
    // 双保险：确保 v7 三个原生页绝不残留显示
    $$('#view-instances, #view-tools, #view-guide').forEach((sec) => sec.classList.remove('is-active'));
    renderChrome(true);
    if (view === 'backups') { loadSecondary(); import('./18-guide.js').then((m) => m.syncBackupsStorageCard()); }
    if (view === 'players') loadSecondary();
    if (view === 'invite') {
      import('./20-tunnel.js').then((m) => m.syncTunnelCard(true));
      import('./25-friends.js').then((m) => m.syncFriendsCard(true));
    }
    if (view === 'mods') { loadSecondary(); import('./16-mod-manager.js').then((m) => m.syncModManagerView()); }
    if (view === 'logs') { loadLogsTail(); import('./15-logs-plain.js').then((m) => m.syncLogDigestView(false)); }
  }

  export function syncViewFromDom() {
    // 注意：本函数由 10-events.js 的 MutationObserver 直接调用，严禁修改任何被观察元素的 class，
    // 否则会自激 MutationObserver 形成布局死循环。原生页的互斥显隐只在 navTo / openTools / switchView 入口维护。
    if (S.view === 'instances' || S.view === 'tools' || S.view === 'guide') return;
    const active = $('.gf-view.is-active');
    if (!active) return;
    const key = active.id.replace(/^view-/, '');
    if (LEGACY_VIEWS.includes(key) && key !== S.view) {
      // 只同步 S.view 与侧栏，不在这里直接改 class（navTo 留给外部调用方）
      S.view = key;
      renderChrome();
    }
  }
