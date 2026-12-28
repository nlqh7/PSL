/* 23-motion-kit.js — 独立 UI 动效控制器
 * 只负责「视觉过渡」，不修改业务状态 S、不重排业务列表、不往业务模块塞逻辑。
 * 通过 class 变化观察（只读 .is-active 变化）与原生 dialog 方法包装接管：
 *  1. 全页面（含 #view-instances）PCL 风「平移直上 + 柔和曲线」入场（WAAPI 可打断）；
 *  2. 侧栏当前选中胶囊 GPU 平滑滑动（跟随 renderChrome 的 is-active 变化）；
 *  3. 所有 .v7-dialog 弹窗关闭（含 Esc / 遮罩点击）平滑退场后再关闭原生 open 状态。
 */

function reducedMotion() {
  return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}

/* ---------------- 1. 切页平移直上 + 曲线 ---------------- */

export function animateViewEnter(el) {
  if (!el) return;
  // 快速连点切页：取消该元素上一次未播完的动画，直接以当前自然态重播，绝不叠加/回跳
  if (el.__mcscViewAnim) {
    try { el.__mcscViewAnim.cancel(); } catch (_) {}
    el.__mcscViewAnim = null;
  }
  if (reducedMotion() || !el.animate) return;
  try {
    const anim = el.animate(
      [
        { opacity: 0, transform: 'translateY(8px)' },
        { opacity: 1, transform: 'translateY(0)' },
      ],
      { duration: 180, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' }
    );
    el.__mcscViewAnim = anim;
    const clear = () => { if (el.__mcscViewAnim === anim) el.__mcscViewAnim = null; };
    anim.onfinish = clear;
    anim.oncancel = clear;
  } catch (_) {}
}

function installViewTransitions() {
  if (window.__mcscViewTransitionObs) return;
  const sel = '.gf-view, #view-instances, #view-tools, #view-guide';
  const mo = new MutationObserver((muts) => {
    for (const m of muts) {
      const sec = m.target;
      if (!sec || !sec.classList || !sec.classList.contains('is-active')) continue;
      const prev = (m.oldValue || '').split(/\s+/);
      if (!prev.includes('is-active')) animateViewEnter(sec);
    }
  });
  document.querySelectorAll(sel).forEach((sec) => mo.observe(sec, { attributes: true, attributeFilter: ['class'], attributeOldValue: true }));
  window.__mcscViewTransitionObs = mo;
}

/* ---------------- 2. 侧栏选中胶囊滑动 ---------------- */

function installNavPill() {
  const scrollBox = document.querySelector('#v7-side .v7-side-scroll');
  if (!scrollBox || window.__mcscNavPillInstalled) return;
  window.__mcscNavPillInstalled = true;

  const pill = document.createElement('div');
  pill.className = 'v7-nav-active-pill no-anim is-hidden';
  pill.setAttribute('aria-hidden', 'true');
  scrollBox.appendChild(pill);

  let firstPlaced = false;

  function syncPill() {
    const active = Array.from(scrollBox.querySelectorAll('.gf-nav-item.is-active')).find((b) => b.offsetParent !== null);
    if (!active) {
      pill.classList.add('is-hidden');
      document.body.classList.remove('v7-nav-pill-on');
      return;
    }
    const sr = scrollBox.getBoundingClientRect();
    const br = active.getBoundingClientRect();
    const x = br.left - sr.left;
    const y = br.top - sr.top + scrollBox.scrollTop;
    pill.classList.remove('is-hidden');
    pill.style.width = Math.round(br.width) + 'px';
    pill.style.height = Math.round(br.height) + 'px';
    const radius = getComputedStyle(active).borderRadius;
    if (radius && pill.style.borderRadius !== radius) pill.style.borderRadius = radius;
    pill.style.transform = `translate3d(${Math.round(x)}px, ${Math.round(y)}px, 0)`;
    document.body.classList.add('v7-nav-pill-on');

    if (!firstPlaced) {
      // 首次落位不播动画（避免启动时从侧栏顶部滑下来）
      void pill.offsetHeight;
      pill.classList.remove('no-anim');
      firstPlaced = true;
    }
  }

  const mo = new MutationObserver((muts) => {
    // 忽略 pill 自身的 class 变动，防自激循环
    if (muts.every((m) => m.target === pill)) return;
    syncPill();
  });
  mo.observe(scrollBox, { attributes: true, attributeFilter: ['class'], childList: true, subtree: true });

  window.addEventListener('resize', syncPill);
  scrollBox.addEventListener('scroll', syncPill, { passive: true });
  // 字体/图标首次渲染完成后对齐一次位置（宽度不变，仅兜底）
  setTimeout(syncPill, 120);
  syncPill();
  window.__mcscSyncNavPill = syncPill;
}

/* ---------------- 3. 原生弹窗统一平滑退场 ---------------- */

function installDialogMotion() {
  if (window.__mcscDialogMotionInstalled) return;
  window.__mcscDialogMotionInstalled = true;

  const nativeClose = HTMLDialogElement.prototype.close;
  const EXIT_MS = 140;

  HTMLDialogElement.prototype.close = function (returnValue) {
    const dlg = this;
    // 只接管 .v7-dialog；#dlg-confirm 自带 125ms is-closing 流程不重复处理
    if (!dlg.open || !dlg.classList.contains('v7-dialog')) {
      return returnValue === undefined ? nativeClose.call(dlg) : nativeClose.call(dlg, returnValue);
    }
    if (dlg.__mcscClosing) return;
    if (reducedMotion()) {
      return returnValue === undefined ? nativeClose.call(dlg) : nativeClose.call(dlg, returnValue);
    }

    dlg.__mcscClosing = true;
    dlg.classList.add('is-closing');
    setTimeout(() => {
      dlg.__mcscClosing = false;
      dlg.classList.remove('is-closing');
      if (!dlg.open) return;
      if (returnValue === undefined) nativeClose.call(dlg);
      else nativeClose.call(dlg, returnValue);
    }, EXIT_MS);
  };

  // Esc 键原生触发 cancel 事件：先 preventDefault 阻止瞬关，等目标监听器（如设置 returnValue='cancel'）跑完后再平滑 close
  document.addEventListener('cancel', (e) => {
    const dlg = e.target;
    if (!dlg || !dlg.classList || !dlg.classList.contains('v7-dialog')) return;
    e.preventDefault();
    if (dlg.__mcscClosing) return;
    setTimeout(() => { if (dlg.open) dlg.close(); }, 0);
  }, true);

  // 统一所有 v7 弹窗点击遮罩空白处平滑关闭（已有点击关闭的弹窗因有 __mcscClosing 守卫不会重复触发）
  document.addEventListener('click', (e) => {
    const dlg = e.target;
    if (!dlg || !dlg.tagName || dlg.tagName !== 'DIALOG') return;
    if (!dlg.classList.contains('v7-dialog') || !dlg.open || dlg.__mcscClosing) return;
    if (e.target === dlg) dlg.close();
  }, true);
}

/* ---------------- 入口 ---------------- */

export function initMotionKit() {
  if (window.__mcscMotionKitStarted) return;
  window.__mcscMotionKitStarted = true;
  installViewTransitions();
  installNavPill();
  installDialogMotion();
}
