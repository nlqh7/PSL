import { SELECT_ARROW_SVG as ARROW_SVG, SELECT_CHECK_SVG as CHECK_SVG } from '../icons/icons.js';
/* PCL 风自定义下拉框：替代在 WebView2 中退化成“按住才展开”的原生 <select> 弹层。
 * 底层保留原 <select> 元素作为值存储并派发标准 input/change 事件，所有原有读写与保存逻辑零改动。 */

const SELECTOR = 'select.gf-select, select.v7-dl-srcsel';
const protoValDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
const protoIdxDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'selectedIndex');

let floatEl = null;
let openState = null; // { sel, btn, label }
let started = false;
let scanQueued = false;
let menuToken = 0;
let menuAnim = null;

function motionReduced() {
  return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}

function ensureFloatMenu() {
  if (floatEl && floatEl.isConnected) return floatEl;
  floatEl = document.createElement('div');
  floatEl.id = 'gf-cselect-float';
  floatEl.className = 'gf-cselect-menu';
  floatEl.setAttribute('role', 'listbox');
  floatEl.hidden = true;
  document.body.appendChild(floatEl);
  return floatEl;
}

function closeMenu() {
  // 关闭做 100ms 轻收束退场（快速重开时通过 menuToken 守卫取消关闭，绝不会误隐藏已重开的菜单）
  if (floatEl && !floatEl.hidden) {
    const myToken = ++menuToken;
    if (menuAnim) { try { menuAnim.cancel(); } catch (_) {} menuAnim = null; }
    floatEl.style.pointerEvents = 'none';
    let done = false;
    const finishHide = () => {
      if (done) return;
      if (menuToken !== myToken) { done = true; return; } // 期间已重开：只标记完成，绝不隐藏当前菜单
      done = true;
      floatEl.hidden = true;
      floatEl.style.pointerEvents = '';
      if (menuAnim === animRef.a) menuAnim = null;
    };
    const animRef = { a: null };
    if (floatEl.animate && !motionReduced()) {
      try {
        const anim = floatEl.animate(
          [{ opacity: 1, transform: 'translateY(0)' }, { opacity: 0, transform: 'translateY(-3px)' }],
          { duration: 100, easing: 'cubic-bezier(0.4, 0, 1, 1)' }
        );
        animRef.a = anim;
        menuAnim = anim;
        anim.onfinish = finishHide;
        anim.oncancel = () => { if (menuAnim === anim) menuAnim = null; };
      } catch (_) {}
    }
    // 定时器兜底必达（防后台/合成帧节流时 onfinish 不回调而残留透明浮层）
    setTimeout(finishHide, 125);
  } else if (floatEl) {
    menuToken++;
    if (menuAnim) { try { menuAnim.cancel(); } catch (_) {} menuAnim = null; }
    floatEl.hidden = true;
    floatEl.style.pointerEvents = '';
  }
  if (openState && openState.btn && openState.btn.isConnected) {
    openState.btn.classList.remove('is-open');
    openState.btn.setAttribute('aria-expanded', 'false');
  }
  document.querySelectorAll('.gf-cselect-btn.is-open').forEach((b) => {
    b.classList.remove('is-open');
    b.setAttribute('aria-expanded', 'false');
  });
  openState = null;
}

function syncButton(sel) {
  const label = sel.__cselLabel;
  if (!label) return;
  const opt = sel.options[sel.selectedIndex];
  label.textContent = (opt && opt.textContent.trim()) || sel.value || '请选择';
  const btn = sel.__cselBtn;
  if (btn) {
    btn.disabled = !!sel.disabled;
    btn.title = label.textContent;
  }
}

function buildItems(sel) {
  const menu = ensureFloatMenu();
  menu.innerHTML = '';
  Array.from(sel.options).forEach((opt, idx) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'gf-cselect-item' + (idx === sel.selectedIndex ? ' is-selected' : '');
    item.setAttribute('role', 'option');
    item.setAttribute('aria-selected', idx === sel.selectedIndex ? 'true' : 'false');
    item.setAttribute('data-idx', String(idx));
    item.disabled = opt.disabled || sel.disabled;

    const span = document.createElement('span');
    span.textContent = opt.textContent || opt.value;
    item.appendChild(span);
    if (idx === sel.selectedIndex) {
      const check = document.createElement('span');
      check.className = 'gf-cselect-check';
      check.innerHTML = CHECK_SVG;
      item.appendChild(check);
    }
    menu.appendChild(item);
  });
}

function positionMenu(btn) {
  const menu = ensureFloatMenu();
  const r = btn.getBoundingClientRect();
  menu.style.minWidth = Math.max(r.width, 180) + 'px';
  menu.style.maxWidth = Math.min(420, window.innerWidth - 24) + 'px';
  menu.hidden = false;
  const mw = menu.offsetWidth || r.width;
  const mh = menu.offsetHeight || 200;
  let left = r.left;
  if (left + mw > window.innerWidth - 10) left = Math.max(10, r.right - mw);
  left = Math.max(10, left);
  let top = r.bottom + 6;
  if (top + mh > window.innerHeight - 10 && r.top - mh - 6 >= 10) {
    top = r.top - mh - 6; // 下方空间不足时向上展开
  }
  menu.style.left = Math.round(left) + 'px';
  menu.style.top = Math.round(top) + 'px';
  // 让选中项默认滚入可视区域
  const selected = menu.querySelector('.gf-cselect-item.is-selected');
  if (selected && selected.scrollIntoView) selected.scrollIntoView({ block: 'nearest' });
}

function openMenu(sel, btn, label) {
  if (sel.disabled || !btn.isConnected) return;
  closeMenu();
  ensureFloatMenu();
  // 取消刚启动的关闭退场动画，重开不闪不跳
  menuToken++;
  if (menuAnim) { try { menuAnim.cancel(); } catch (_) {} menuAnim = null; }
  floatEl.style.pointerEvents = '';
  openState = { sel, btn, label };
  btn.classList.add('is-open');
  btn.setAttribute('aria-expanded', 'true');
  buildItems(sel);
  positionMenu(btn);
  if (floatEl.animate && !motionReduced()) {
    try {
      floatEl.animate(
        [{ opacity: 0, transform: 'translateY(-5px)' }, { opacity: 1, transform: 'translateY(0)' }],
        { duration: 155, easing: 'cubic-bezier(0.2, 0.85, 0.3, 1)' }
      );
    } catch (_) {}
  }
}

function chooseIndex(idx) {
  if (!openState) return;
  const { sel, btn } = openState;
  const opt = sel.options[idx];
  if (!opt || opt.disabled) return;
  if (btn && btn.isConnected) btn.focus({ preventScroll: true });
  closeMenu();
  if (sel.isConnected) {
    // 走原生 setter，再通过派发标准事件驱动原有表单/搜索逻辑
    protoValDesc.set.call(sel, opt.value);
    syncButton(sel);
    try { sel.dispatchEvent(new Event('input', { bubbles: true })); } catch (_) {}
    try { sel.dispatchEvent(new Event('change', { bubbles: true })); } catch (_) {}
  }
}

function enhanceSelect(sel) {
  if (!sel || sel.dataset.csel === '1') return;
  if (!sel.parentNode) return;
  sel.dataset.csel = '1';

  const isBlock = sel.classList.contains('gf-select');
  const wrap = document.createElement('div');
  wrap.className = 'gf-cselect ' + (isBlock ? 'gf-cselect--block' : 'gf-cselect--dl');

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'gf-cselect-btn';
  btn.setAttribute('aria-haspopup', 'listbox');
  btn.setAttribute('aria-expanded', 'false');
  if (sel.getAttribute('aria-label')) btn.setAttribute('aria-label', sel.getAttribute('aria-label'));
  const label = document.createElement('span');
  label.className = 'gf-cselect-label';
  btn.innerHTML = '';
  btn.appendChild(label);
  btn.insertAdjacentHTML('beforeend', ARROW_SVG);

  sel.parentNode.insertBefore(wrap, sel);
  sel.classList.add('gf-cselect-native');
  sel.tabIndex = -1;
  sel.setAttribute('aria-hidden', 'true');
  wrap.appendChild(sel);
  wrap.appendChild(btn);

  sel.__cselBtn = btn;
  sel.__cselLabel = label;

  // 让外部直接给 .value / .selectedIndex 赋值时（如 applyPropsToForm）同步更新按钮文字
  try {
    Object.defineProperty(sel, 'value', {
      configurable: true,
      get() { return protoValDesc.get.call(this); },
      set(v) { protoValDesc.set.call(this, v); syncButton(sel); },
    });
    Object.defineProperty(sel, 'selectedIndex', {
      configurable: true,
      get() { return protoIdxDesc.get.call(this); },
      set(v) { protoIdxDesc.set.call(this, v); syncButton(sel); },
    });
  } catch (_) {}

  syncButton(sel);

  btn.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (openState && openState.btn === btn) closeMenu();
    else openMenu(sel, btn, label);
  });

  btn.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      e.stopPropagation();
      if (!openState || openState.btn !== btn) {
        openMenu(sel, btn, label);
        const first = ensureFloatMenu().querySelector(sel.selectedIndex >= 0 ? `.gf-cselect-item[data-idx="${sel.selectedIndex}"]` : '.gf-cselect-item');
        const target = first || ensureFloatMenu().querySelector('.gf-cselect-item:not(:disabled)');
        if (target) target.focus({ preventScroll: true });
      }
    }
  });

  const mo = new MutationObserver(() => {
    syncButton(sel);
    if (openState && openState.sel === sel) buildItems(sel);
  });
  mo.observe(sel, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled', 'selected', 'label'] });
}

function scanAll() {
  document.querySelectorAll(SELECTOR).forEach(enhanceSelect);
  if (openState && (!openState.sel.isConnected || !openState.btn.isConnected)) closeMenu();
}

export function initCustomSelects() {
  if (started) { scanAll(); return; }
  started = true;
  scanAll();

  const mo = new MutationObserver(() => {
    if (scanQueued) return;
    scanQueued = true;
    queueMicrotask(() => { scanQueued = false; scanAll(); });
  });
  mo.observe(document.body, { childList: true, subtree: true });

  // 浮层菜单点击选择（点击即可选中，绝不依赖长按）
  ensureFloatMenu().addEventListener('click', (e) => {
    const item = e.target.closest('.gf-cselect-item');
    if (!item || item.disabled) return;
    e.preventDefault();
    e.stopPropagation();
    chooseIndex(Number(item.getAttribute('data-idx')));
  });

  ensureFloatMenu().addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const items = Array.from(floatEl.querySelectorAll('.gf-cselect-item:not(:disabled)'));
      if (!items.length) return;
      const i = items.indexOf(document.activeElement);
      const next = e.key === 'ArrowDown' ? items[(i + 1) % items.length] : items[(i - 1 + items.length) % items.length];
      next.focus({ preventScroll: true });
    } else if (e.key === 'Tab') {
      closeMenu();
    }
  });

  document.addEventListener('click', (e) => {
    if (!openState) return;
    if (floatEl && floatEl.contains(e.target)) return;
    if (openState.btn && openState.btn.contains(e.target)) return;
    closeMenu();
  }, true);

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && openState) {
      const b = openState.btn;
      closeMenu();
      if (b && b.isConnected) b.focus({ preventScroll: true });
    }
  });

  window.addEventListener('scroll', (e) => {
    if (openState && floatEl && e.target && floatEl.contains(e.target)) return;
    if (openState) closeMenu();
  }, true);
  window.addEventListener('resize', closeMenu);
}
