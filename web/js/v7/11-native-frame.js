import { WIN_MIN_SVG, WIN_MAX_SVG, WIN_CLOSE_SVG } from '../icons/icons.js';
// Native desktop shell integration (WebView2). Only active when hosted by desktop/MC开服台.exe.
export function initNativeFrame() {
  const wv = window.chrome && window.chrome.webview;
  if (!wv) return;
  document.documentElement.classList.add('native-shell');
  const send = (m) => { try { wv.postMessage(String(m)); } catch (e) {} };

  const actions = document.querySelector('.gf-topbar-actions');
  if (actions && !document.getElementById('v7-win-controls')) {
    const box = document.createElement('div');
    box.id = 'v7-win-controls';
    box.className = 'v7-win-controls';
    box.innerHTML = `
      <button type="button" class="v7-win-btn" data-win="min" aria-label="最小化" title="最小化">${WIN_MIN_SVG}</button>
      <button type="button" class="v7-win-btn" data-win="max" aria-label="最大化或还原" title="最大化 / 还原">${WIN_MAX_SVG}</button>
      <button type="button" class="v7-win-btn is-close" data-win="close" aria-label="关闭窗口" title="关闭">${WIN_CLOSE_SVG}</button>`;
    actions.appendChild(box);
    box.addEventListener('click', (e) => {
      const b = e.target.closest('[data-win]');
      if (b) send(b.getAttribute('data-win'));
    });
  }

  const isInteractive = (t) => !!(t && t.closest && t.closest('button, a, input, select, textarea, .v7-win-controls, [data-no-drag]'));
  const bindDrag = (el) => {
    if (!el) return;
    el.addEventListener('mousedown', (e) => {
      if (e.button !== 0 || isInteractive(e.target)) return;
      send('drag');
    });
    el.addEventListener('dblclick', (e) => {
      if (isInteractive(e.target)) return;
      send('max');
    });
  };
  bindDrag(document.querySelector('.gf-topbar'));
  bindDrag(document.querySelector('.gf-brand'));

  const syncTheme = () => send('theme:' + (document.documentElement.getAttribute('data-theme') || 'light'));
  syncTheme();
  if ('MutationObserver' in window) {
    new MutationObserver(syncTheme).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }
}
