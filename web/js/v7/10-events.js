import { $, $$, S, apiPost, curInst, statusOf, toast, usableInfo } from './01-core-state.js';
import { buildDiagnosisSummary, renderHome } from './03-overview.js';
import { closeMenu, navTo, openMenu, syncViewFromDom } from './05-chrome-nav.js';
import { closeInstanceModal, openInstanceModal } from './06-instance-dialog.js';
import { closeWizard, doWizIdentifyPath, handleWizardFile, openWizard, wizCaps, wizCleanupStage, wizInit, wizRegisterDir, wizShowMessage } from './07-wizard.js';
import { closeEnvDialog, openEnvDialog, submitEnvForm } from './08-dialogs.js';
import { openRulesImportDialog } from './13-rules-import.js';
import { openTools } from './14-tools.js';
import { openLogsMode, setLogViewMode, syncLogDigestView } from './15-logs-plain.js';
import { syncModManagerView, focusModInManager } from './16-mod-manager.js';
import { doAcceptEula, doBackup, doCleanMemory, doCopy, doMoveClientMods, doRemoveInstance, doSelectInstance, doStart, doStop, doSwitchStart, submitInstanceForm } from './09-actions.js';
import { loadLogsTail, loadSecondary, pollOnce, refreshCore, renderAll } from './12-boot.js';

  /* ---------------- 事件委托 ---------------- */
  export function bindEvents() {
    if (window.__v7EventsBound) return;
    window.__v7EventsBound = true;
    window.addEventListener('mcsc:open-env', (e) => { openEnvDialog(e && e.detail); });
    document.addEventListener('click', async (e) => {
      const t = e.target.closest('[data-v7-act]');
      if (!t) {
        if (S.menuOpen && !e.target.closest('#v7-inst-menu') && !e.target.closest('#v7-inst-switch')) closeMenu();
        return;
      }
      if (t.disabled) return;
      const act = t.getAttribute('data-v7-act');
      switch (act) {
        case 'noop': e.preventDefault(); break;
        case 'toggle-menu':
          e.preventDefault();
          if (S.menuOpen) closeMenu(true); else openMenu(t);
          break;
        case 'nav':
          closeMenu();
          if (t.getAttribute('data-log-mode')) setLogViewMode(t.getAttribute('data-log-mode'));
          navTo(t.getAttribute('data-view'));
          if (t.getAttribute('data-view') === 'logs') syncLogDigestView(false);
          if (t.getAttribute('data-view') === 'mods') syncModManagerView();
          break;
        case 'open-tools': await openTools(); break;
        case 'open-guide': { const m = await import('./18-guide.js'); m.openGuide(t.getAttribute('data-topic') || undefined, t.id === 'v7-help-btn'); break; }
        case 'guide-topic': { const m = await import('./18-guide.js'); m.openGuideTopic(t.getAttribute('data-topic') || 'start'); break; }
        case 'open-dir': {
          try {
            const r = await apiPost('/api/open', { what: t.getAttribute('data-what') || '' });
            if (r && r.ok === false) toast(r.error || '目录尚未存在', 'warn', 3200);
            else toast('已在资源管理器中打开', 'ok', 1800);
          } catch (err) { toast('打开目录失败：' + (err.message || err), 'error'); }
          break;
        }
        case 'open-logs-mode': openLogsMode(t.getAttribute('data-mode')); break;
        case 'set-mem':
        case 'set-mem-explicit': {
          const inst = curInst();
          if (inst && statusOf() === 'stopped' && !S.busy.start && inst.mem_mode !== 'auto') {
            const g = Number(t.getAttribute('data-mem'));
            if (Number.isFinite(g) && g > 0) {
              S.selMem[inst.id] = g;
              S.homeSig = '';
              renderHome(true);
              if (act === 'set-mem-explicit') toast(`启动内存已改为 ${g} GB（仅界面选择，未改实例配置）`, 'ok', 2400);
            }
          }
          break;
        }
        case 'focus-mem': {
          const first = $('#v7-home .v7-mem-seg button');
          if (first) { first.focus(); try { first.scrollIntoView({ block: 'nearest' }); } catch (e) {} }
          toast('请在上方内存挡中选择；或使用告警中的“改用 X GB”按钮（两者都不会改动实例配置）', 'info', 3600);
          break;
        }
        case 'back-overview': navTo('overview'); break;
        case 'diag-action': {
          const k = t.getAttribute('data-diag-act');
          if (k === 'env') await openEnvDialog(t);
          else if (k === 'mods') navTo('mods');
          else if (k === 'config') navTo('config');
          else if (k === 'logs') navTo('logs');
          else if (k === 'instances') navTo('instances');
          else if (k === 'instance') { const ci = curInst(); if (ci) openInstanceModal('edit', ci.id, t); }
          else if (k === 'eula') await doAcceptEula(t);
          break;
        }
        case 'accept-eula': await doAcceptEula(t); break;
        case 'move-client-mods': await doMoveClientMods(); break;
        case 'move-client-mod-one': await doMoveClientMods([t.getAttribute('data-file') || ''].filter(Boolean)); break;
        case 'find-risk-mod': closeMenu(); navTo('mods'); focusModInManager(t.getAttribute('data-q') || ''); break;
        case 'copy-diagnosis': await doCopy(buildDiagnosisSummary(), '排障摘要已复制（已脱敏）'); break;
        case 'open-env': await openEnvDialog(t); break;
        case 'open-rules-import': await openRulesImportDialog(); break;
        case 'close-env-dialog': closeEnvDialog(); break;
        case 'start': await doStart(); break;
        case 'stop': await doStop(); break;
        case 'backup-now': await doBackup(); break;
        case 'clean-memory': await doCleanMemory(); break;
        case 'copy': await doCopy(t.getAttribute('data-v7-text') || ''); break;
        case 'open-wizard': closeMenu(); await openWizard(t); break;
        case 'close-wizard': closeWizard(); break;
        case 'wiz-to-manual': { const op = S.wizOpener; closeWizard(); openInstanceModal('add', null, op || t); break; }
        case 'wiz-identify-path': await doWizIdentifyPath(); break;
        case 'wiz-init': await wizInit(); break;
        case 'wiz-register-dir': await wizRegisterDir(); break;
        case 'wiz-open-overview': closeWizard(); navTo('overview'); break;
        case 'wiz-go-skin': closeWizard(); navTo('config'); break;
        case 'goto-server-rules': closeInstanceModal(); if (usableInfo().ok) navTo('config'); else toast('请先选择或创建有效的服务器实例', 'warn'); break;
        case 'open-add': closeMenu(); openInstanceModal('add', null, t); break;
        case 'edit-instance': openInstanceModal('edit', t.getAttribute('data-inst') || null, t); break;
        case 'select-instance': await doSelectInstance(t.getAttribute('data-inst')); break;
        case 'switch-start': await doSwitchStart(t.getAttribute('data-inst')); break;
        case 'remove-instance': await doRemoveInstance(t.getAttribute('data-inst')); break;
        case 'refresh-logs': await loadLogsTail(true); renderHome(true); break;
        case 'retry-fetch':
          S.apiError = '';
          await refreshCore();
          await loadSecondary(true);
          S.homeSig = ''; S.instSig = '';
          renderAll(true);
          break;
        case 'dismiss-action-error': S.actionError = ''; renderHome(true); break;
        case 'close-inst-dialog': closeInstanceModal(); break;
        default: break;
      }
    });

    // 实例切换菜单键盘
    document.addEventListener('keydown', (e) => {
      if (S.menuOpen) {
        const menu = $('#v7-inst-menu');
        if (!menu) return;
        if (e.key === 'Escape') { e.preventDefault(); closeMenu(true); return; }
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          const items = $$('.v7-menu-item', menu).filter((x) => !x.disabled);
          if (!items.length) return;
          e.preventDefault();
          S.menuIndex = e.key === 'ArrowDown' ? (S.menuIndex + 1) % items.length : (S.menuIndex - 1 + items.length) % items.length;
          items[S.menuIndex].focus();
        }
      }
    });

    // 表单提交
    document.addEventListener('submit', (e) => {
      if (e.target && e.target.id === 'v7-inst-form') submitInstanceForm(e);
      else if (e.target && e.target.id === 'v7-env-form') submitEnvForm(e);
      else if (e.target && e.target.id === 'v7-confirm-form') {
        e.preventDefault();
        const dlg = $('#v7-confirm-dialog');
        if (dlg && dlg.open) dlg.close('ok');
      }
    });
    document.addEventListener('change', (e) => {
      if (e.target && e.target.id === 'v7-f-memmode') {
        const g = $('#v7-f-memgb');
        if (g) g.closest('.v7-field').style.opacity = e.target.value === 'auto' ? '.55' : '';
      }
    });

    // 原生 dialog 事件
    const instDlg = $('#v7-inst-dialog');
    if (instDlg) {
      instDlg.addEventListener('close', () => {
        if (S.modalOpener && S.modalOpener.isConnected) { try { S.modalOpener.focus(); } catch (e) {} }
        S.modalOpener = null;
      });
      instDlg.addEventListener('click', (e) => { if (e.target === instDlg) closeInstanceModal(); });
    }
    const wizDlg = $('#v7-wiz-dialog');
    if (wizDlg) {
      wizDlg.addEventListener('close', () => {
        wizCleanupStage();
        if (S.wizOpener && S.wizOpener.isConnected) { try { S.wizOpener.focus(); } catch (e) {} }
        S.wizOpener = null;
      });
      wizDlg.addEventListener('click', (e) => { if (e.target === wizDlg) closeWizard(); });
      const stop = (e) => { e.preventDefault(); e.stopPropagation(); };
      wizDlg.addEventListener('dragover', stop);
      wizDlg.addEventListener('drop', (e) => {
        stop(e);
        const dt = e.dataTransfer;
        if (!dt) return;
        let isDir = false;
        try { const it = dt.items && dt.items[0]; const en = it && it.webkitGetAsEntry && it.webkitGetAsEntry(); isDir = !!(en && en.isDirectory); } catch (err) {}
        if (isDir) { wizShowMessage('拖入的是文件夹：浏览器不会暴露真实磁盘路径，无法直接复制/初始化；请压缩为 ZIP 拖入，或在上方输入目录路径后点击“只读识别路径”。'); return; }
        const f = dt.files && dt.files[0];
        if (f) handleWizardFile(f);
      });
    }
    const dropZone = $('#v7-wiz-drop');
    const fileInput = $('#v7-wiz-file');
    if (dropZone && fileInput) {
      dropZone.addEventListener('click', (e) => {
        if (e.target === fileInput) return;
        if (!wizCaps()) { wizShowMessage('当前运行中的后端未加载向导接口，无法选择上传；请先重启客户端后端。'); return; }
        fileInput.click();
      });
      dropZone.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          if (!wizCaps()) { wizShowMessage('当前运行中的后端未加载向导接口，无法选择上传；请先重启客户端后端。'); return; }
          fileInput.click();
        }
      });
      dropZone.addEventListener('dragenter', (e) => { e.preventDefault(); dropZone.classList.add('is-over'); });
      dropZone.addEventListener('dragover', (e) => { e.preventDefault(); dropZone.classList.add('is-over'); });
      dropZone.addEventListener('dragleave', () => dropZone.classList.remove('is-over'));
      dropZone.addEventListener('drop', (e) => { e.preventDefault(); e.stopPropagation(); dropZone.classList.remove('is-over'); });
      fileInput.addEventListener('change', () => {
        const f = fileInput.files && fileInput.files[0];
        if (f) handleWizardFile(f);
        fileInput.value = '';
      });
    }
    window.addEventListener('dragover', (e) => {
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) e.preventDefault();
    });
    window.addEventListener('drop', (e) => {
      const dt = e.dataTransfer;
      if (!dt || !dt.files || !dt.files.length) return;
      const dlgNow = $('#v7-wiz-dialog');
      if (dlgNow && dlgNow.open && e.target.closest && e.target.closest('#v7-wiz-dialog')) return;
      e.preventDefault();
      let isDir = false;
      try { const it = dt.items && dt.items[0]; const en = it && it.webkitGetAsEntry && it.webkitGetAsEntry(); isDir = !!(en && en.isDirectory); } catch (err) {}
      const f = dt.files[0];
      openWizard(null, isDir ? { message: '拖入的是文件夹：浏览器不会暴露真实磁盘路径，无法直接复制/初始化；请压缩为 ZIP 拖入，或在上方输入目录路径后点击“只读识别路径”。' } : { file: f });
    });

    const envDlg = $('#v7-env-dialog');
    if (envDlg) {
      envDlg.addEventListener('close', () => { if (S.envOpener && S.envOpener.isConnected) { try { S.envOpener.focus(); } catch (e) {} } S.envOpener = null; });
      envDlg.addEventListener('click', (e) => { if (e.target === envDlg) closeEnvDialog(); });
    }
    const confirmDlg = $('#v7-confirm-dialog');
    if (confirmDlg) {
      confirmDlg.addEventListener('close', () => {
        if (S.confirmResolve) {
          const r = S.confirmResolve;
          S.confirmResolve = null;
          r(confirmDlg.returnValue === 'ok');
        }
      });
      confirmDlg.addEventListener('cancel', () => { confirmDlg.returnValue = 'cancel'; });
      confirmDlg.addEventListener('click', (e) => {
        if (e.target === confirmDlg) { confirmDlg.close('cancel'); }
      });
      const cancel = $('#v7-confirm-cancel');
      if (cancel) cancel.addEventListener('click', () => confirmDlg.close('cancel'));
    }

    // 原生 dialog 关闭按钮（form 内 type=button）
    const refreshBtn = document.getElementById('btn-refresh-all');
    if (refreshBtn) refreshBtn.addEventListener('click', () => setTimeout(() => pollOnce(true), 80));

    // 监听旧视图切换（data-goto 等）
    const vp = $('.gf-viewport');
    if (vp && 'MutationObserver' in window) {
      const mo = new MutationObserver(() => {
        // 只读 DOM 同步状态（syncViewFromDom 不直接改 .gf-view 的 class），避免自激重绘
        syncViewFromDom();
      });
      $$('.gf-view').forEach((sec) => mo.observe(sec, { attributes: true, attributeFilter: ['class'] }));
    }
  }
