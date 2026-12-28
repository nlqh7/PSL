import { $, apiPost, escapeHtml, flashActed, openConfirmDialog, showToast, store, svgIcon } from './01-core-state-ui.js';
import { fetchPlayers } from './02-theme-data.js';

  /* =========================================================================
   * 14. Page 5: 玩家管理
   * ========================================================================= */
  export function renderPlayersPage(force = false) {
    const isRunning = store.state?.status === 'running';
    const q = store.playerSearch.trim().toLowerCase();

    const cntAll = store.players.length;
    const cntOnline = isRunning ? store.players.filter((p) => p.online).length : 0;
    const cntOp = store.players.filter((p) => p.op).length;
    const cntWl = store.players.filter((p) => p.whitelist).length;

    $('players-cnt-all').textContent = String(cntAll);
    $('players-cnt-online').textContent = String(cntOnline);
    $('players-cnt-op').textContent = String(cntOp);
    $('players-cnt-wl').textContent = String(cntWl);

    const filtered = store.players.filter((p) => {
      const onlineNow = isRunning && Boolean(p.online);
      if (store.playerFilter === 'online' && !onlineNow) return false;
      if (store.playerFilter === 'op' && !p.op) return false;
      if (store.playerFilter === 'whitelist' && !p.whitelist) return false;
      if (q && !String(p.name || '').toLowerCase().includes(q)) return false;
      return true;
    });

    const sig = `${isRunning}|${store.playerFilter}|${q}|${JSON.stringify(filtered)}`;
    if (!force && sig === store.sig.players) return;
    store.sig.players = sig;

    const tbody = $('players-tbody');
    const emptyEl = $('players-empty');

    if (filtered.length === 0) {
      tbody.innerHTML = '';
      emptyEl.classList.remove('is-hidden');
      return;
    }

    emptyEl.classList.add('is-hidden');
    tbody.innerHTML = filtered.map((p, idx) => {
      const onlineNow = isRunning && Boolean(p.online);
      const initial = (p.name || '?').trim().charAt(0).toUpperCase() || '?';
      return `
        <tr class="gf-stagger-item" style="--gf-i:${idx}" data-player-row="${escapeHtml(p.name)}">
          <td>
            <div class="gf-player-cell">
              <div class="gf-avatar ${onlineNow ? 'is-online' : ''}" aria-hidden="true">
                <span>${escapeHtml(initial)}</span>
                <span class="gf-avatar-dot"></span>
              </div>
              <div>
                <div class="gf-player-name">${escapeHtml(p.name)}</div>
                <div class="gf-player-tags">
                  ${p.op ? '<span class="gf-tag gf-tag--warn">OP 管理员</span>' : ''}
                  ${p.whitelist ? '<span class="gf-tag gf-tag--accent">白名单</span>' : ''}
                  ${!p.op && !p.whitelist ? '<span class="gf-tag gf-tag--neutral">普通玩家</span>' : ''}
                </div>
              </div>
            </div>
          </td>
          <td>
            <span class="gf-tag ${onlineNow ? 'gf-tag--ok' : 'gf-tag--neutral'}">
              ${onlineNow ? '在线' : '离线'}
            </span>
          </td>
          <td>
            <div class="gf-row" style="gap:6px;flex-wrap:wrap;">
              <span class="gf-tag ${p.op ? 'gf-tag--warn' : 'gf-tag--neutral'}">${p.op ? '拥有 OP' : '无 OP'}</span>
              <span class="gf-tag ${p.whitelist ? 'gf-tag--ok' : 'gf-tag--neutral'}">${p.whitelist ? '白名单已加' : '未入白名单'}</span>
            </div>
          </td>
          <td class="col-right">
            <div class="gf-player-actions">
              <button
                type="button"
                class="gf-btn ${p.op ? 'gf-btn--secondary' : 'gf-btn--ghost'} gf-btn--sm"
                data-player-op="${escapeHtml(p.name)}"
              >
                ${svgIcon('crown', 'gf-icon--sm')}
                <span>${p.op ? '撤销 OP' : '设为 OP'}</span>
              </button>
              <button
                type="button"
                class="gf-btn gf-btn--ghost gf-btn--sm"
                data-player-wl="${escapeHtml(p.name)}"
              >
                ${svgIcon('shield', 'gf-icon--sm')}
                <span>${p.whitelist ? '移出白名单' : '加白名单'}</span>
              </button>
              <button
                type="button"
                class="gf-btn gf-btn--danger-soft gf-btn--sm"
                data-player-kick="${escapeHtml(p.name)}"
                ${onlineNow ? '' : 'disabled title="仅在线玩家可执行踢出操作"'}
              >
                ${svgIcon('kick', 'gf-icon--sm')}
                <span>踢出</span>
              </button>
            </div>
          </td>
        </tr>
      `;
    }).join('');
  }

  export async function togglePlayerOp(name) {
    try {
      const res = await apiPost('/api/players/op', { name });
      const isOp = Boolean(res?.op);
      showToast(isOp ? `已将 ${name} 设为 OP 管理员` : `已撤销 ${name} 的 OP 权限`, 'ok');
      await fetchPlayers();
      flashActed(document.querySelector(`[data-player-row="${CSS.escape(name)}"]`));
    } catch (err) {
      showToast(`权限变更失败：${err.message}`, 'error');
    }
  }

  export async function togglePlayerWhitelist(name) {
    try {
      await apiPost('/api/players/whitelist', { name });
      showToast(`已更新 ${name} 的白名单状态`, 'ok');
      await fetchPlayers();
      flashActed(document.querySelector(`[data-player-row="${CSS.escape(name)}"]`));
    } catch (err) {
      showToast(`白名单操作失败：${err.message}`, 'error');
    }
  }

  export async function addPlayerWhitelist(rawName) {
    const name = String(rawName || '').trim();
    if (!name) {
      showToast('请输入要加入白名单的玩家 ID', 'warn');
      $('players-add-wl-input')?.focus();
      return;
    }
    const btn = $('btn-players-add-wl');
    if (btn) btn.disabled = true;
    try {
      await apiPost('/api/players/whitelist', { name });
      $('players-add-wl-input').value = '';
      showToast(`已将 ${name} 加入白名单`, 'ok');
      await fetchPlayers();
      flashActed(document.querySelector(`[data-player-row="${CSS.escape(name)}"]`));
    } catch (err) {
      showToast(`添加白名单失败：${err.message}`, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  export async function kickPlayer(name) {
    if (store.state?.status !== 'running') return;
    const ok = await openConfirmDialog({
      title: '确认踢出玩家',
      message: '将立即断开该玩家的当前服务器连接。',
      target: name,
      confirmText: '踢出玩家',
      cancelText: '取消',
      tone: 'danger',
    });
    if (!ok) return;

    try {
      await apiPost('/api/players/kick', { name });
      showToast(`已踢出玩家 ${name}`, 'warn');
      await fetchPlayers();
    } catch (err) {
      showToast(`踢出失败：${err.message}`, 'error');
    }
  }
