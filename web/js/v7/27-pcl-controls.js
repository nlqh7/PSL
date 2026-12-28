// 27-pcl-controls.js — PCL 基础控件标记与桌面壳 PCL 风弹窗消息桥（独立模块，无业务依赖）
// 职责：
//   1) 给非 .gf-switch、非登录弹窗内的原生裸 checkbox 加 .pcl-chk（纯加类，不改 checked/事件/id）
//   2) 暴露 window.__pslNativeCloseConfirm() 给 WinForms 壳调用：在网页内弹 PCL 三按钮确认框，
//      用户选择后通过 chrome.webview.postMessage('close-choice:stop|tray|cancel') 回传壳层。

function shouldSkipCheckbox(el) {
  if (!el || el.type !== 'checkbox') return true;
  if (el.classList.contains('pcl-chk')) return true;
  if (el.closest('.gf-switch')) return true;
  if (el.closest('.psl-login-dialog')) return true;
  return false;
}

export function syncPclWidgets(root = document) {
  if (!root) return 0;
  let added = 0;
  const consider = (node) => {
    if (!node || node.nodeType !== 1) return;
    if (node.tagName === 'INPUT' && node.type === 'checkbox') {
      if (!shouldSkipCheckbox(node)) { node.classList.add('pcl-chk'); added += 1; }
    }
    if (node.querySelectorAll) {
      node.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
        if (!shouldSkipCheckbox(cb)) { cb.classList.add('pcl-chk'); added += 1; }
      });
    }
  };
  if (root === document) {
    document.querySelectorAll('input[type="checkbox"]:not(.pcl-chk)').forEach((cb) => {
      if (!shouldSkipCheckbox(cb)) { cb.classList.add('pcl-chk'); added += 1; }
    });
  } else {
    consider(root);
  }
  return added;
}

function postToShell(text) {
  window.__lastPslNativeCloseChoice = text;
  try {
    if (window.chrome && window.chrome.webview && typeof window.chrome.webview.postMessage === 'function') {
      window.chrome.webview.postMessage(text);
    }
  } catch (_) { /* 非 WebView2 环境（隔离浏览器测试）安全忽略 */ }
}

let nativeCloseHooked = false;

function ensureNativeCloseButtonWiring(dlg) {
  if (nativeCloseHooked) return;
  nativeCloseHooked = true;
  const third = dlg.querySelector('#v7-confirm-third');
  if (third) {
    third.addEventListener('click', (e) => {
      e.preventDefault();
      if (dlg.open) dlg.close('third');
    });
  }
}

export function installPclControls() {
  syncPclWidgets(document);
  if (window.__pslPclWidgetsObserver || typeof MutationObserver !== 'function') return;
  const mo = new MutationObserver((mutations) => {
    // 只监听子节点插入（childList），绝不监听 attributes，避免自己加 class 触发死循环
    for (const m of mutations) {
      if (!m.addedNodes || !m.addedNodes.length) continue;
      for (const n of m.addedNodes) {
        if (n && n.nodeType === 1) syncPclWidgets(n);
      }
    }
  });
  mo.observe(document.body || document.documentElement, { childList: true, subtree: true });
  window.__pslPclWidgetsObserver = mo;

  window.__pslNativeCloseConfirm = function () {
    const dlg = document.getElementById('v7-confirm-dialog');
    if (!dlg) return false;
    ensureNativeCloseButtonWiring(dlg);
    if (dlg.open) return true;

    const title = document.getElementById('v7-confirm-title');
    const msg = document.getElementById('v7-confirm-msg');
    const ok = document.getElementById('v7-confirm-ok');
    const third = document.getElementById('v7-confirm-third');
    const cancel = document.getElementById('v7-confirm-cancel');
    if (!title || !msg || !ok || !third || !cancel) return false;

    dlg.classList.remove('is-warn');
    title.textContent = '服务器正在运行';
    msg.textContent = '可以直接停止服务器并退出，或最小化到托盘让服务器继续在后台运行。';
    dlg.returnValue = '';

    ok.textContent = '停止并退出';
    ok.className = 'gf-btn psl-btn--hl';
    ok.disabled = false;

    third.hidden = false;
    third.textContent = '最小化到托盘';
    third.className = 'gf-btn';
    third.disabled = false;

    cancel.textContent = '取消';
    cancel.className = 'gf-btn';

    const onClose = () => {
      const rv = dlg.returnValue;
      const choice = rv === 'ok' ? 'stop' : (rv === 'third' ? 'tray' : 'cancel');
      third.hidden = true;
      postToShell('close-choice:' + choice);
    };
    dlg.addEventListener('close', onClose, { once: true });

    dlg.showModal();
    setTimeout(() => { if (dlg.open) cancel.focus(); }, 20);
    return true;
  };
}
