import { $, apiPost, escapeHtml, flashActed, openConfirmDialog, showToast, store, svgIcon } from './01-core-state-ui.js';
import { fetchBackups, fetchState } from './02-theme-data.js';

  /* =========================================================================
   * 12. Page 3: 世界备份
   * ========================================================================= */
  export function renderWorldBanner() {
    const world = store.state?.world;
    if (!world) return;
    $('world-name').textContent = world.name || 'world';
    const existsTag = $('world-exists-tag');
    existsTag.textContent = world.exists ? '已就绪' : '尚未生成';
    existsTag.className = `gf-tag ${world.exists ? 'gf-tag--ok' : 'gf-tag--warn'}`;
    $('world-size').textContent = world.size || '--';
    $('world-mtime').textContent = world.mtime || '--';
    $('world-backup-count').textContent = `${store.backups.length || store.state?.backup_count || 0} 份`;
  }

  export function renderBackupsPage(force = false) {
    const isStopped = store.state?.status === 'stopped';
    const sig = `${isStopped}|${JSON.stringify(store.backups)}`;
    if (!force && sig === store.sig.backups) return;
    store.sig.backups = sig;

    const tbody = $('backups-tbody');
    const emptyEl = $('backups-empty');
    $('backups-count-tag').textContent = `${store.backups.length} 项`;
    renderWorldBanner();

    if (store.backups.length === 0) {
      tbody.innerHTML = '';
      emptyEl.classList.remove('is-hidden');
      return;
    }

    emptyEl.classList.add('is-hidden');
    tbody.innerHTML = store.backups.map((item, idx) => `
      <tr class="gf-stagger-item" style="--gf-i:${idx}" data-backup-row="${escapeHtml(item.name)}">
        <td>
          <div class="gf-backup-name">${escapeHtml(item.name)}${item.name.startsWith('pre-restore-') ? ' <span class="gf-tag gf-tag--warn" title="执行恢复备份前自动生成的保护点，可随时恢复回滚">恢复前保护点</span>' : (item.name.startsWith('auto-') ? ' <span class="gf-tag gf-tag--neutral" title="定时任务自动生成">定时备份</span>' : '')}</div>
        </td>
        <td class="gf-mono">${escapeHtml(item.size || '--')}</td>
        <td class="gf-mono">${escapeHtml(item.mtime || '--')}</td>
        <td class="col-right">
          <div class="gf-row" style="justify-content:flex-end;gap:8px;">
            <button
              type="button"
              class="gf-btn gf-btn--secondary gf-btn--sm"
              data-backup-restore="${escapeHtml(item.name)}"
              ${isStopped ? '' : 'disabled title="仅服务端停止时可恢复世界备份"'}
            >
              ${svgIcon('restore', 'gf-icon--sm')}
              <span>恢复</span>
            </button>
            <button
              type="button"
              class="gf-btn gf-btn--danger-soft gf-btn--sm"
              data-backup-delete="${escapeHtml(item.name)}"
            >
              ${svgIcon('trash', 'gf-icon--sm')}
              <span>删除</span>
            </button>
          </div>
        </td>
      </tr>
    `).join('');
  }

  export async function createBackup(triggerBtn = null) {
    if (store.busy.backupCreate) return;
    store.busy.backupCreate = true;

    const mainBtn = $('btn-backup-create');
    const quickBtn = $('btn-quick-backup');
    const setBusyUi = (busy) => {
      [mainBtn, quickBtn].forEach((b) => {
        if (!b) return;
        b.disabled = busy;
        b.classList.toggle('is-loading', busy);
        const span = b.querySelector('span');
        if (span) {
          if (busy) {
            b.dataset.prevLabel = span.textContent;
            span.textContent = '备份中…';
          } else if (b.dataset.prevLabel) {
            span.textContent = b.dataset.prevLabel;
          }
        }
      });
    };

    setBusyUi(true);
    try {
      const res = await apiPost('/api/backup/create', {});
      const sizeText = res?.size ? `（${res.size}）` : '';
      showToast(`世界备份已创建：${res?.name || '快照'}${sizeText}`, 'ok', 3600);
      await Promise.all([fetchBackups(), fetchState()]);
      if (res?.name) {
        const row = document.querySelector(`[data-backup-row="${CSS.escape(res.name)}"]`);
        flashActed(row || triggerBtn);
      }
    } catch (err) {
      showToast(`备份失败：${err.message}`, 'error', 4200);
    } finally {
      store.busy.backupCreate = false;
      setBusyUi(false);
    }
  }

  export async function restoreBackup(name) {
    if (store.state?.status !== 'stopped') {
      showToast('请先停止服务器，再执行世界恢复', 'warn');
      return;
    }
    const ok = await openConfirmDialog({
      title: '确认恢复此世界备份',
      message: '恢复操作会覆盖当前 world 存档内容，建议确认已有最新备份后再继续。',
      target: name,
      confirmText: '确认恢复',
      cancelText: '取消',
      tone: 'warn',
    });
    if (!ok) return;

    try {
      await apiPost('/api/backup/restore', { name });
      showToast(`已成功恢复备份：${name}`, 'ok', 3600);
      await Promise.all([fetchState(), fetchBackups()]);
      flashActed(document.querySelector(`[data-backup-row="${CSS.escape(name)}"]`));
    } catch (err) {
      showToast(`恢复失败：${err.message}`, 'error', 4200);
    }
  }

  export async function deleteBackup(name) {
    const ok = await openConfirmDialog({
      title: '确认删除世界备份',
      message: '删除后该压缩包将从磁盘永久移除，无法撤销。',
      target: name,
      confirmText: '永久删除',
      cancelText: '取消',
      tone: 'danger',
    });
    if (!ok) return;

    try {
      await apiPost('/api/backup/delete', { name });
      showToast(`已删除备份：${name}`, 'ok');
      await Promise.all([fetchBackups(), fetchState()]);
    } catch (err) {
      showToast(`删除失败：${err.message}`, 'error', 4200);
    }
  }
