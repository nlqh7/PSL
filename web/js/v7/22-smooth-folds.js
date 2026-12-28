/* 全局丝滑折叠/展开工具（WAAPI 高度插值，不销毁重建 DOM，快速连点可打断且不往回跳） */

export function prefersReducedMotion() {
  return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}

function stopAnim(el, key) {
  const a = el[key];
  if (!a) return;
  const curH = el.getBoundingClientRect().height;
  a.onfinish = null;
  a.oncancel = null;
  a.cancel();
  el[key] = null;
  // 把内联高度锁在当前视觉高度，避免 cancel 后回弹到旧 inline 高度再跳
  el.style.height = Math.max(0, curH) + 'px';
  return curH;
}

function naturalHeight(el) {
  const prevH = el.style.height;
  el.style.height = 'auto';
  const h = el.getBoundingClientRect().height;
  el.style.height = prevH;
  return h;
}

function startHeightAnim(el, fromH, toH, finalCssHeight, done) {
  stopAnim(el, '__foldAnim');
  el.style.overflow = 'hidden';
  el.style.height = fromH + 'px';
  if (prefersReducedMotion() || Math.abs(toH - fromH) < 0.6) {
    el.style.height = finalCssHeight;
    if (done) done();
    return null;
  }
  const dist = Math.abs(toH - fromH);
  const dur = Math.round(Math.min(260, Math.max(150, dist * 0.62)));
  el.style.willChange = 'height';
  const anim = el.animate(
    [{ height: fromH + 'px' }, { height: toH + 'px' }],
    { duration: dur, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' }
  );
  el.__foldAnim = anim;
  anim.onfinish = () => {
    if (el.__foldAnim !== anim) return;
    el.__foldAnim = null;
    el.style.willChange = '';
    el.style.height = finalCssHeight;
    if (done) done();
  };
  anim.oncancel = () => {
    el.style.willChange = '';
  };
  return anim;
}

/**
 * 展开/收起折叠容器。折叠器内部应有唯一内容子节点，且容器本身 overflow:hidden。
 * 不操作 display:none，避免布局硬切；关闭态用 height:0 + inert 保证不可点不可聚焦。
 */
/**
 * 同步写入 inert 并强制刷新 Blink 内部 inert 子树标记。
 * 背景：Chromium 在快速「收起(inert=true) → 展开(inert=false)」或 height:0 状态下切换 inert 时，
 * 样式重算合并会导致子元素 LayoutObject 残留旧的 inert 命中屏蔽标记——面板视觉已展开，
 * 但 elementFromPoint 只命中外层容器，子 input 既点不中也无法 focus。
 * 通过 inert=true + 强制重排 + inert=目标态 + 强制重排，确定性地重建全部后代的 inert 标记。
 */
function applyInertSync(el, inertVal) {
  const target = !!inertVal;
  if (target) {
    el.inert = true;
    return;
  }
  // 仅在当前处于 inert 状态（或属性仍在）时做两次同步布局刷新；普通未 inert 元素零额外开销
  if (el.inert || el.hasAttribute('inert')) {
    el.inert = true;
    void el.offsetHeight;
    el.inert = false;
    void el.offsetHeight;
  } else {
    el.inert = false;
  }
}

/** 已展开的折叠面板内部内容原地变化（如诊断卡出现/日志展开）时，纯高度平滑过渡（FLIP） */
export function animateFoldResize(el, fromH) {
  if (!el || el.dataset.foldOpen !== '1') return;
  if (prefersReducedMotion()) {
    stopAnim(el, '__foldAnim');
    el.style.height = 'auto';
    return;
  }
  // 在同一个同步 JS 任务内先测目标自然高度再锁回旧高度，浏览器绘制帧永远看不到未插值的跳变
  const toH = naturalHeight(el);
  const startH = Math.max(0, Number(fromH) || 0);
  if (Math.abs(toH - startH) < 0.6) {
    stopAnim(el, '__foldAnim');
    el.style.height = 'auto';
    return;
  }
  // 复用统一的 WAAPI 高度插值器：只动 height，不播 inner 透明度/位移（避免已展开内容闪一下），不动 inert
  startHeightAnim(el, startH, toH, 'auto', null);
}

export function animateFold(el, open, opts = {}) {
  if (!el) return;
  const openState = el.dataset.foldOpen === '1';
  if (el.__foldWant === undefined) el.__foldWant = openState;
  if (opts.immediate || prefersReducedMotion()) {
    stopAnim(el, '__foldAnim');
    el.__foldWant = !!open;
    el.style.height = open ? 'auto' : '0px';
    el.style.overflow = 'hidden';
    applyInertSync(el, !open);
    el.dataset.foldOpen = open ? '1' : '0';
    return;
  }
  // 若目标状态未变（含正在朝目标播放的动画）直接跳过，防止轮询/重复渲染打断动画
  if (el.__foldWant === !!open && !opts.force) {
    if (opts.onDone && el.__foldWant === !!open) {
      // 目标态本就已稳定且无动画时，调用方需要的回调直接执行
      if (!el.__foldAnim) opts.onDone();
    }
    return;
  }
  el.__foldWant = !!open;

  const wasInert = !!el.inert;
  const curH = el.getBoundingClientRect().height;
  stopAnim(el, '__foldAnim');
  el.style.height = Math.max(0, curH) + 'px';
  if (open) {
    // 展开期间保持原 inert（原本关闭的折叠在半开高度下解除 inert 会触发 Blink 残留命中屏蔽），
    // 等动画落到 height:auto 后再统一恢复可点击并强制重排，聚焦交给 opts.onDone 精确执行。
    if (wasInert) el.inert = true;
  } else {
    el.inert = true; // 关闭动画一开始即禁止内部按钮点击，避免点到半关状态
  }

  el.dataset.foldOpen = open ? '1' : '0';
  const targetH = open ? naturalHeight(el) : 0;
  const startH = Math.max(0, curH);
  const inner = el.firstElementChild;
  const dist = Math.abs(targetH - startH);
  const dur = Math.round(Math.min(260, Math.max(150, dist * 0.62)));
  // 展开时内容轻微向上跟入；收起时保持内容原色干净裁切，不再提前淡出导致「幽灵空盒」
  if (open && inner && inner.animate) {
    try {
      inner.animate(
        [{ opacity: 0.35, transform: 'translateY(-4px)' }, { opacity: 1, transform: 'translateY(0)' }],
        { duration: Math.max(130, dur - 15), easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' }
      );
    } catch (_) {}
  }
  const done = open
    ? () => {
        // 落到 height:auto 后再清 inert 并强制同步布局，确保子 input 命中测试完全恢复
        applyInertSync(el, false);
        if (typeof opts.onDone === 'function' && el.__foldWant) opts.onDone();
      }
    : (typeof opts.onDone === 'function' ? () => { if (!el.__foldWant) opts.onDone(); } : null);
  startHeightAnim(el, startH, targetH, open ? 'auto' : '0px', done);
}

/** 已展开的折叠面板内部内容变化（如「正在查询版本…」→ 版本列表）时平滑过渡高度 */
export function updateFoldContent(fold, html, opts = {}) {
  if (!fold) return;
  const inner = fold.firstElementChild || fold;
  const isOpen = fold.dataset.foldOpen !== '0';
  if (opts.animate === false || prefersReducedMotion()) {
    inner.innerHTML = html;
    if (isOpen && !fold.__foldAnim) fold.style.height = 'auto';
    return;
  }
  const curH = fold.getBoundingClientRect().height;
  stopAnim(fold, '__foldAnim');
  fold.style.height = curH + 'px';
  inner.innerHTML = html;
  if (!isOpen) {
    fold.style.height = '0px';
    return;
  }
  const targetH = naturalHeight(fold);
  startHeightAnim(fold, curH, targetH, 'auto');
}

/** 面板/标签轻量入场：纯 opacity + 极短位移，不重排周边、不闪白 */
export function softEnter(el, opts = {}) {
  if (!el || !el.animate || prefersReducedMotion()) return;
  try {
    el.animate(
      [{ opacity: 0, transform: `translateY(${opts.y || -4}px)` }, { opacity: 1, transform: 'translateY(0)' }],
      { duration: opts.duration || 170, easing: 'cubic-bezier(0.2, 0.85, 0.3, 1)' }
    );
  } catch (_) {}
}

/** 全局接管原生 <details>，点击 summary 时做平滑高度展开/收起（快速连点可反向打断） */
export function installSmoothDetails() {
  if (window.__mcscSmoothDetailsInstalled) return;
  window.__mcscSmoothDetailsInstalled = true;

  document.addEventListener('click', (e) => {
    const summary = e.target && e.target.closest ? e.target.closest('summary') : null;
    if (!summary) return;
    const det = summary.parentElement;
    if (!det || det.tagName !== 'DETAILS') return;
    e.preventDefault(); // 阻止原生瞬切，改由动画完成后切换 det.open

    const reduced = prefersReducedMotion();
    const curOpen = det.dataset.detWant === '1';
    const nextOpen = !curOpen;
    det.dataset.detWant = nextOpen ? '1' : '0';

    if (reduced) {
      det.open = nextOpen;
      det.style.height = '';
      det.style.overflow = '';
      return;
    }

    // 当前视觉高度（优先取正在跑的动画高度）
    let startH = det.getBoundingClientRect().height;
    stopAnim(det, '__foldAnim');
    startH = det.getBoundingClientRect().height;

    const sibContent = Array.from(det.children).filter((c) => c !== summary);
    det.style.overflow = 'hidden';

    if (nextOpen) {
      if (!det.open) det.open = true;
      det.style.height = startH + 'px';
      const fullH = naturalHeight(det);
      det.style.height = startH + 'px';
      sibContent.forEach((c) => { try { c.animate([{ opacity: 0.35, transform: 'translateY(-3px)' }, { opacity: 1, transform: 'translateY(0)' }], { duration: 170, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' }); } catch (_) {} });
      startHeightAnim(det, startH, fullH, 'auto', () => { det.style.overflow = ''; });
    } else {
      // 收起保持 det.open=true 直到动画完成；closedH 直接用 summary 高度 + 内边距/边框算出，避免来回切 det.open 造成多次强制重排
      if (!det.open) det.open = true;
      const cs = getComputedStyle(det);
      const sumRect = summary.getBoundingClientRect();
      const closedH = sumRect.height
        + (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0)
        + (parseFloat(cs.borderTopWidth) || 0) + (parseFloat(cs.borderBottomWidth) || 0);
      det.style.height = startH + 'px';
      startHeightAnim(det, startH, closedH, 'auto', () => {
        if (det.dataset.detWant === '0') det.open = false;
        det.style.height = '';
        det.style.overflow = '';
      });
    }
  }, true);
}
