import { $, escapeHtml, formatKb, store } from './01-core-state-ui.js';
import { updateTopbarHeading } from './02-theme-data.js';

  /* =========================================================================
   * 15. Page 6: 模组对比
   * ========================================================================= */
  export function extractModName(entry) {
    if (typeof entry === 'string') return entry;
    return entry?.name || '';
  }

  export function getModDiffTotal(mods) {
    if (!mods) return 0;
    return (mods.only_server?.length || 0)
      + (mods.only_client?.length || 0)
      + (mods.size_diff?.length || 0);
  }

  export function buildModRows(mods) {
    if (!mods) return [];
    const onlyServerSet = new Set((mods.only_server || []).map(extractModName));
    const onlyClientSet = new Set((mods.only_client || []).map(extractModName));
    const sizeDiffMap = new Map();
    (mods.size_diff || []).forEach((item) => {
      const name = extractModName(item);
      if (name) sizeDiffMap.set(name, item);
    });

    const rowMap = new Map();

    // 合并 server_list
    (mods.server_list || []).forEach((item) => {
      const name = extractModName(item);
      if (!name) return;
      let status = 'common';
      let scope = '双端';
      let note = '服务端与客户端完全一致';

      if (onlyServerSet.has(name)) {
        status = 'only_server';
        scope = '仅服务端';
        note = '客户端缺少此模组，建议同步给同学';
      } else if (sizeDiffMap.has(name)) {
        status = 'diff';
        scope = '双端 · 体积不同';
        const diffInfo = sizeDiffMap.get(name);
        if (diffInfo && typeof diffInfo === 'object' && (diffInfo.client_kb != null || diffInfo.server_kb != null)) {
          note = `服务端 ${formatKb(diffInfo.server_kb)} / 客户端 ${formatKb(diffInfo.client_kb)}`;
        } else {
          note = '文件大小不一致，可能存在版本差异';
        }
      }

      rowMap.set(name, {
        name,
        kb: typeof item === 'object' ? item.kb : null,
        status,
        scope,
        note,
      });
    });

    // 合并 only_server 中可能不在 server_list 里的项
    (mods.only_server || []).forEach((item) => {
      const name = extractModName(item);
      if (!name || rowMap.has(name)) return;
      rowMap.set(name, {
        name,
        kb: typeof item === 'object' ? item.kb : null,
        status: 'only_server',
        scope: '仅服务端',
        note: '客户端缺少此模组，建议同步给同学',
      });
    });

    // 合并 only_client
    (mods.only_client || []).forEach((item) => {
      const name = extractModName(item);
      if (!name || rowMap.has(name)) return;
      rowMap.set(name, {
        name,
        kb: typeof item === 'object' ? item.kb : null,
        status: 'only_client',
        scope: '仅客户端',
        note: '仅存在于本地客户端（若为渲染/优化类可忽略）',
      });
    });

    return Array.from(rowMap.values()).sort((a, b) => a.name.localeCompare(b.name, 'en', { sensitivity: 'base' }));
  }

  export function renderModsPage(force = false) {
    const mods = store.mods;
    if (!mods) return;

    const allRows = buildModRows(mods);
    const cntAll = allRows.length;
    const cntCommon = allRows.filter((r) => r.status === 'common').length;
    const cntDiff = allRows.filter((r) => r.status === 'diff').length;
    const cntOnlyServer = allRows.filter((r) => r.status === 'only_server').length;
    const cntOnlyClient = allRows.filter((r) => r.status === 'only_client').length;
    const totalDiff = cntDiff + cntOnlyServer + cntOnlyClient;

    $('mods-stat-server').textContent = String(mods.server_count ?? 0);
    $('mods-stat-client').textContent = String(mods.client_count ?? 0);
    $('mods-stat-common').textContent = String(mods.common ?? cntCommon);
    $('mods-stat-diff').textContent = String(totalDiff);

    const diffCard = $('mods-stat-diff-card');
    if (diffCard) {
      diffCard.classList.toggle('gf-mod-stat--warn', totalDiff > 0);
      diffCard.classList.toggle('gf-mod-stat--ok', totalDiff === 0);
    }

    $('mods-cnt-all').textContent = String(cntAll);
    $('mods-cnt-common').textContent = String(cntCommon);
    $('mods-cnt-diff').textContent = String(cntDiff);
    $('mods-cnt-only-server').textContent = String(cntOnlyServer);
    $('mods-cnt-only-client').textContent = String(cntOnlyClient);

    const q = store.modSearch.trim().toLowerCase();
    const filtered = allRows.filter((r) => {
      if (store.modFilter !== 'all' && r.status !== store.modFilter) return false;
      if (q && !r.name.toLowerCase().includes(q)) return false;
      return true;
    });

    const sig = `${store.modFilter}|${q}|${totalDiff}|${filtered.length}|${filtered[0]?.name || ''}`;
    if (!force && sig === store.sig.mods) return;
    store.sig.mods = sig;

    const tbody = $('mods-tbody');
    const emptyEl = $('mods-empty');

    if (filtered.length === 0) {
      tbody.innerHTML = '';
      emptyEl.classList.remove('is-hidden');
      if (store.view === 'mods') updateTopbarHeading();
      return;
    }

    emptyEl.classList.add('is-hidden');

    const statusTagMap = {
      common: { text: '一致', cls: 'gf-tag--ok' },
      diff: { text: '大小不同', cls: 'gf-tag--danger' },
      only_server: { text: '仅服务端', cls: 'gf-tag--warn' },
      only_client: { text: '仅客户端有', cls: 'gf-tag--info' },
    };

    tbody.innerHTML = filtered.map((row, idx) => {
      const badge = statusTagMap[row.status] || statusTagMap.common;
      const displayName = row.name.replace(/\.jar$/i, '');
      return `
        <tr class="gf-stagger-item" style="--gf-i:${idx}">
          <td>
            <div class="gf-row" style="gap:10px;">
              <span class="gf-tag gf-tag--neutral">${idx + 1}</span>
              <div>
                <div class="gf-mod-jar" title="${escapeHtml(row.name)}">${escapeHtml(displayName)}</div>
                <div class="gf-hint gf-mono">${escapeHtml(row.name)}</div>
              </div>
            </div>
          </td>
          <td>
            <div class="gf-row" style="gap:6px;flex-wrap:wrap;">
              <span class="gf-tag ${badge.cls}">${badge.text}</span>
              <span class="gf-tag gf-tag--neutral">${escapeHtml(row.scope)}</span>
            </div>
          </td>
          <td class="gf-mono">${escapeHtml(formatKb(row.kb))}</td>
          <td class="col-right">
            <span class="gf-hint">${escapeHtml(row.note)}</span>
          </td>
        </tr>
      `;
    }).join('');

    if (store.view === 'mods') updateTopbarHeading();
  }
