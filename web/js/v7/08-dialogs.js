import { $, S, apiGet, apiPost, esc, toast } from './01-core-state.js';
import { refreshCore, renderAll } from './12-boot.js';

  /* ---------------- 环境设置（全局 Java 路径） ---------------- */
  export async function openEnvDialog(opener) {
    const dlg = $('#v7-env-dialog');
    if (!dlg) return;
    S.envOpener = opener || document.activeElement;
    let cfg = S.settings;
    try { cfg = await apiGet('/api/settings'); S.settings = cfg; } catch (e) {}
    cfg = cfg || {};
    const errEl = $('#v7-env-error');
    if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
    const j = $('#v7-env-java');
    if (j) j.value = cfg.java_path || '';
    try { dlg.showModal(); } catch (e) { dlg.setAttribute('open', ''); }
    setTimeout(() => { if (j) j.focus(); }, 30);
  }
  export function closeEnvDialog() {
    const dlg = $('#v7-env-dialog');
    if (dlg && dlg.open) dlg.close();
  }
  export async function submitEnvForm(e) {
    e.preventDefault();
    const inp = $('#v7-env-java');
    const errEl = $('#v7-env-error');
    const val = inp ? inp.value.trim() : '';
    const showErr = (msg) => { if (errEl) { errEl.textContent = msg; errEl.hidden = false; } if (inp) inp.focus(); };
    if (!val) { showErr('请填写 Java 可执行文件路径。'); return; }
    const btn = $('#v7-env-save');
    if (btn) btn.disabled = true;
    try {
      const res = await apiPost('/api/settings', { java_path: val });
      if (res && res.ok === false) throw new Error(res.error || '保存失败');
      if (res && res.settings) S.settings = res.settings;
      closeEnvDialog();
      toast('Java 路径已保存', 'ok');
      await refreshCore();
      S.homeSig = '';
      renderAll(true);
    } catch (err) {
      showErr('保存失败：' + (err.message || '未知错误'));
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* ---------------- 确认弹窗（全站唯一 #v7-confirm-dialog） ---------------- */
  export function askConfirm({ title, message, okText = '确认', cancelText = '取消', tone = 'danger' }) {
    return new Promise((resolve) => {
      const dlg = $('#v7-confirm-dialog');
      if (!dlg) { resolve(window.confirm(message)); return; }
      if (S.confirmResolve) { S.confirmResolve(false); S.confirmResolve = null; }
      S.confirmResolve = resolve;
      const isWarn = tone === 'danger' || tone === 'warn';
      dlg.classList.toggle('is-warn', isWarn);
      const third = $('#v7-confirm-third');
      if (third) third.hidden = true;
      $('#v7-confirm-title').textContent = title || '确认操作';
      $('#v7-confirm-msg').textContent = message || '';
      const ok = $('#v7-confirm-ok');
      ok.textContent = okText || '确认';
      ok.className = isWarn ? 'gf-btn psl-btn--red' : 'gf-btn psl-btn--hl';
      const cancel = $('#v7-confirm-cancel');
      cancel.textContent = cancelText || '取消';
      cancel.hidden = !cancelText;
      dlg.returnValue = '';
      try { dlg.showModal(); } catch (e) { S.confirmResolve = null; resolve(window.confirm(message)); return; }
      setTimeout(() => { if (dlg.open) (cancelText ? cancel : ok).focus(); }, 20);
    });
  }
