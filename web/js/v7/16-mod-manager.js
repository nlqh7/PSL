import { MOD_CUBE_SVG as CUBE_SVG, MOD_INFO_SVG as INFO_SVG, MOD_DIS_SVG as DIS_SVG, MOD_EN_SVG as EN_SVG, MOD_FOLDER_SVG as FOLDER_SVG, MOD_TRASH_SVG as TRASH_SVG, MOD_DL_SVG as DL_SVG } from '../icons/icons.js';
import { S, apiGet, apiPost, curInst, esc, toast } from './01-core-state.js';
import { animateFold, updateFoldContent } from './22-smooth-folds.js';

/* PCL 风 Mod 管理：模组列表（图标/中文名/差异筛选/4 行操作） | 下载模组（页内 Modrinth） */
const M = {
  mode: 'manage', filter: 'all', q: '', data: null, loading: false, lastFetch: 0, bound: false,
  dlInit: false, qText: '', targetInst: '', loader: '', mc: '',
  results: null, totalHits: 0, searching: false, searchErr: '', openPid: '',
  versions: {}, versionsLoading: {}, jobs: [], jobsTimer: null, seenFinal: new Set(), targetDirty: false,
  dlKind: localStorage.getItem('gf-dl-kind') === 'modpack' ? 'modpack' : 'mod',
  srcMod: localStorage.getItem('gf-dl-src-mod') || 'modrinth',
  srcPack: localStorage.getItem('gf-dl-src-pack') || 'bbsmc',
  customApi: localStorage.getItem('gf-dl-custom-api') || '',
  totalHits: 0, _seq: 0,
};
const DL_SOURCES = [
  { key: 'modrinth', label: 'Modrinth 官方', api: 'https://api.modrinth.com/v2' },
  { key: 'bbsmc', label: 'BBSMC 中文社区', api: 'https://api.bbsmc.net/v2' },
  { key: 'mcim', label: 'MCIM 国内镜像', api: 'https://mod.mcimirror.top/modrinth/v2' },
  { key: 'custom', label: '自定义源…', api: '' },
];


const STATE_LABEL = { both: '双端一致', size_diff: '大小不同', only_server: '仅服务端', only_client: '仅客户端', disabled: '已禁用' };
const LOADER_NAMES = { neoforge: 'NeoForge', forge: 'Forge', fabric: 'Fabric', quilt: 'Quilt' };
const DL_PALETTE = ['#2f7fe0', '#7a5af8', '#1d9d74', '#d97706', '#d9467f', '#0d9488', '#6366f1', '#ea580c'];

function instList() {
  if (S.instances && Array.isArray(S.instances.list)) return S.instances.list;
  if (S.st && Array.isArray(S.st.instances)) return S.st.instances;
  return [];
}

export function ensureModManagerUI() {
  const sec = document.getElementById('view-mods');
  if (!sec || document.getElementById('v7-mgr-root')) return;
  const root = document.createElement('div');
  root.id = 'v7-mgr-root';
  root.className = 'v7-mgr-root';
  root.innerHTML = `
    <div class="v7-mgr-tabs" role="tablist" aria-label="模组视图模式">
      <button type="button" data-mgr-mode="manage" class="is-active">模组列表</button>
      <button type="button" data-mgr-mode="download">下载模组</button>
    </div>
    <div class="v7-mgr-body">
      <div class="v7-mgr-toolbar">
        <div class="v7-mgr-pills" role="tablist" aria-label="模组筛选"></div>
        <div class="v7-mgr-tools">
          <input type="search" id="v7-mgr-search" class="gf-input gf-input--sm" placeholder="搜索模组名称 / 文件名…" aria-label="搜索模组" />
          <button type="button" class="gf-btn gf-btn--ghost gf-btn--sm v7-mgr-tbtn" data-v7-act="open-dir" data-what="mods" title="打开服务端 mods 目录">${FOLDER_SVG}<span>打开目录</span></button>
          <button type="button" class="gf-btn gf-btn--ghost gf-btn--sm v7-mgr-tbtn" data-mgr-act="refresh" title="重新读取模组列表">刷新</button>
        </div>
      </div>
      <div id="v7-mgr-list" class="v7-mgr-list" aria-live="polite"></div>
    </div>
    <div id="v7-mgr-download" class="v7-mgr-dl" style="display:none"></div>`;
  sec.insertBefore(root, sec.firstChild);

  const search = root.querySelector('#v7-mgr-search');
  search.addEventListener('input', () => { M.q = search.value; renderList(); });
  root.addEventListener('input', (e) => {
    if (e.target.id === 'v7-dl-q') M.qText = e.target.value;
    if (e.target.id === 'v7-dl-mc') M.mc = e.target.value.trim();
  });
  root.addEventListener('change', (e) => {
    if (e.target.id === 'v7-dl-inst') {
      M.targetInst = e.target.value;
      M.targetDirty = true;
      const ch = instList().find((x) => x.id === M.targetInst) || {};
      if (ch.loader) M.loader = loaderSlugOf(ch.loader);
      if (ch.mc) M.mc = ch.mc;
      M.openPid = ''; M.versions = {};
      renderDownloadPanel();
    }
    if (e.target.id === 'v7-dl-loader') M.loader = e.target.value;
    if (e.target.id === 'v7-dl-source') {
      const v = e.target.value;
      if (M.dlKind === 'modpack') { M.srcPack = v; localStorage.setItem('gf-dl-src-pack', v); }
      else { M.srcMod = v; localStorage.setItem('gf-dl-src-mod', v); }
      M.qText = ''; M.openPid = ''; M.versions = {}; M.results = null; M.searchErr = '';
      renderDownloadPanel();
      if (v !== 'custom') doDlSearch(true);
    }
  });
  root.addEventListener('input', (e) => {
    if (e.target && e.target.id === 'v7-dl-custom-api') M.customApi = e.target.value;
  });
  root.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target.id === 'v7-dl-q') { e.preventDefault(); doDlSearch(); }
  });
  root.addEventListener('error', (e) => {
    const img = e.target;
    if (img && img.tagName === 'IMG' && img.classList.contains('v7-mgr-icon')) {
      const fb = document.createElement('div');
      fb.className = 'v7-mgr-icon is-ph';
      fb.textContent = (img.getAttribute('data-fb') || 'M').slice(0, 1);
      img.replaceWith(fb);
    } else if (img && img.tagName === 'IMG' && img.classList.contains('v7-dl-icon')) {
      const fb = document.createElement('div');
      fb.className = 'v7-dl-icon is-letter';
      fb.style.background = img.getAttribute('data-clr') || '#2f7fe0';
      fb.textContent = (img.getAttribute('data-fb') || 'M').slice(0, 1);
      img.replaceWith(fb);
    }
  }, true);
  root.addEventListener('click', async (e) => {
    const modeBtn = e.target.closest('[data-mgr-mode]');
    if (modeBtn) { setMode(modeBtn.getAttribute('data-mgr-mode')); return; }
    const dlBtn = e.target.closest('[data-dl-act]');
    if (dlBtn && !dlBtn.disabled) { await onDlAction(dlBtn); return; }
    // PCL 习惯：直接点模组/整合包卡片的图标、标题、简介或行内空白即可展开/收起，不必瞄准右侧按钮
    const dlRow = e.target.closest('#v7-dl-results .v7-dl-row');
    if (dlRow && !e.target.closest('.v7-dl-verbox')) {
      await toggleDlRow(dlRow.getAttribute('data-pid') || '', dlRow.getAttribute('data-k') || '', dlRow);
      return;
    }
    const actBtn = e.target.closest('[data-mgr-act]');
    if (!actBtn || actBtn.disabled) return;
    const act = actBtn.getAttribute('data-mgr-act');
    if (act === 'pill') { M.filter = actBtn.getAttribute('data-filter') || 'all'; syncPills(); renderList(); return; }
    if (act === 'refresh') {
      if (M.mode === 'download') { doDlSearch(); } else { await fetchMgr(true); }
      return;
    }
    if (act === 'go-download') { setMode(M.mode === 'download' ? 'manage' : 'download'); return; }
    if (act === 'detail') { showDetail(actBtn.getAttribute('data-key') || ''); return; }
    if (act === 'disable') { await doToggle(actBtn.getAttribute('data-file') || '', false); return; }
    if (act === 'enable') { await doToggle(actBtn.getAttribute('data-file') || '', true); return; }
    if (act === 'open') {
      const r = await apiPost('/api/mods/open', { filename: actBtn.getAttribute('data-file') || '', disabled: actBtn.getAttribute('data-disabled') === '1' });
      if (r && r.ok === false) toast('打开目录失败：' + (r.error || ''), 'error', 4200);
      else toast('已在资源管理器中定位该模组文件', 'ok', 2200);
      return;
    }
    if (act === 'delete') { await doDelete(actBtn.getAttribute('data-file') || '', actBtn.getAttribute('data-disabled') === '1'); return; }
  });
  syncModeDom();
}

function setMode(m) {
  if (m === 'compare') {
    // 原「双端比对」收敛到模组列表的「有差异」筛选，统一用 PCL 风图标行而非旧式 KPI+重复文件名表
    M.filter = 'sync';
    M.mode = 'manage';
  } else {
    M.mode = m === 'download' ? 'download' : 'manage';
  }
  syncModeDom();
  syncPills();
}

function syncModeDom() {
  const root = document.getElementById('v7-mgr-root');
  const sec = document.getElementById('view-mods');
  if (!root || !sec) return;
  root.querySelectorAll('[data-mgr-mode]').forEach((b) => {
    b.classList.toggle('is-active', b.getAttribute('data-mgr-mode') === M.mode);
  });
  const body = root.querySelector('.v7-mgr-body');
  const dl = document.getElementById('v7-mgr-download');
  const prevVisible = body && body.style.display !== 'none' ? 'manage' : (dl && dl.style.display !== 'none' ? 'download' : '');
  if (body) body.style.display = M.mode === 'manage' ? '' : 'none';
  if (dl) dl.style.display = M.mode === 'download' ? '' : 'none';
  const shown = M.mode === 'manage' ? body : dl;
  if (prevVisible && prevVisible !== M.mode && shown) playSoftEnter(shown);
  const legacy = sec.querySelector(':scope > .gf-stack');
  if (legacy) legacy.style.display = 'none';
  if (M.mode === 'manage') fetchMgr(false);
  if (M.mode === 'download') {
    // 仅在下载面板尚未初始化时渲染骨架；已存在则原样保留（切走再切回不重置搜索词、展开态与输入焦点）
    if (!dl || !dl.querySelector('#v7-dl-results')) renderDownloadPanel();
    if (!M.jobsTimer) pollDlJobs();
    if (M.results === null && !M.searching) doDlSearch(true);
  } else if (M.jobsTimer) { clearTimeout(M.jobsTimer); M.jobsTimer = null; }
}

export function syncModManagerView() {
  ensureModManagerUI();
  if (S.view === 'mods') syncModeDom();
}

export function focusModInManager(query) {
  ensureModManagerUI();
  M.filter = 'all';
  M.q = String(query || '');
  setMode('manage');
  syncPills();
  const inp = document.getElementById('v7-mgr-search');
  if (inp) inp.value = M.q;
  renderList();
}

export function maybeRefreshModManager() {
  if (S.view !== 'mods') return;
  if (M.mode === 'manage' && Date.now() - M.lastFetch > 4000) fetchMgr(false);
}

// 轻过渡（只动 transform/opacity，可打断，无蒙版无模糊；系统减动态时跳过）
function playSoftEnter(el) {
  if (!el || !el.animate) return;
  if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  try { el.animate([{ opacity: 0, transform: 'translateY(5px)' }, { opacity: 1, transform: 'translateY(0)' }], { duration: 140, easing: 'cubic-bezier(0.2, 0.85, 0.3, 1)' }); } catch (e) {}
}

function mgrSkeletonHtml() {
  let rows = '';
  for (let i = 0; i < 8; i++) {
    const w1 = [34, 26, 42, 30, 38][i % 5];
    const w2 = [62, 48, 70, 54][i % 4];
    rows += `<div class="v7-skel-mgr-row"><span class="v7-skel-block v7-skel-mgr-icon"></span><div class="v7-skel-lines"><span class="v7-skel-block" style="width:${w1}%;height:13px"></span><span class="v7-skel-block" style="width:${w2}%;height:11px;margin-top:7px"></span></div></div>`;
  }
  return `<div class="v7-skel-wrap" aria-label="正在加载模组列表">${rows}</div>`;
}

function dlSkeletonHtml() {
  let rows = '<div class="v7-skel-rechead"><span class="v7-skel-block" style="width:260px;height:12px"></span></div>';
  for (let i = 0; i < 6; i++) {
    const w1 = [36, 48, 42, 30, 52, 40][i];
    const w2 = [72, 64, 78, 58, 69, 63][i];
    rows += `<div class="v7-skel-dl-row"><span class="v7-skel-block v7-skel-dl-icon"></span><div class="v7-skel-lines"><span class="v7-skel-block" style="width:${w1}%;height:14px"></span><span class="v7-skel-block" style="width:${w2}%;height:12px;margin-top:7px"></span><span class="v7-skel-block" style="width:34%;height:11px;margin-top:7px"></span></div><span class="v7-skel-block v7-skel-dl-btn"></span></div>`;
  }
  return `<div class="v7-skel-wrap" aria-label="正在加载列表">${rows}</div>`;
}

async function fetchMgr(force) {
  if (M.loading) return;
  if (!force && Date.now() - M.lastFetch < 1200) { renderList(); return; }
  M.loading = true;
  // 首次无缓存数据时用同几何骨架占位（90ms 内完成则不显示骨架，防闪烁）；后续刷新保留旧行
  if (!M.data) {
    const listEl = document.getElementById('v7-mgr-list');
    if (listEl && !listEl.children.length) listEl.innerHTML = mgrSkeletonHtml();
  }
  try {
    const d = await apiGet('/api/mods');
    M.data = d;
    S.mods = d;
    M.lastFetch = Date.now();
    syncPills();
    renderList();
  } catch (e) {
    const list = document.getElementById('v7-mgr-list');
    if (list && !M.data) list.innerHTML = `<div class="v7-logbox-empty">读取模组列表失败：${esc(e.message || '')}</div>`;
  } finally {
    M.loading = false;
  }
}

function counts() {
  const es = (M.data && M.data.entries) || [];
  const ds = (M.data && M.data.disabled_entries) || [];
  const diff = es.filter((x) => x.state !== 'both').length;
  return {
    all: es.length + ds.length,
    server: es.filter((x) => x.server_name).length,
    disabled: ds.length,
    sync: diff,
    client: es.filter((x) => x.state === 'only_client').length,
  };
}

function syncPills() {
  const wrap = document.querySelector('.v7-mgr-pills');
  if (!wrap) return;
  const c = counts();
  const items = [
    ['all', '全部', c.all], ['disabled', '已禁用', c.disabled],
    ['client', '仅客户端', c.client], ['sync', '有差异', c.sync],
  ];
  wrap.innerHTML = items.map(([k, label, n]) =>
    `<button type="button" role="tab" aria-selected="${M.filter === k}" class="v7-mgr-pill ${M.filter === k ? 'is-active' : ''}" data-mgr-act="pill" data-filter="${k}">${label} <span class="v7-mgr-cnt">${n}</span></button>`
  ).join('');
}

function allRows() {
  const es = (M.data && M.data.entries) || [];
  const ds = (M.data && M.data.disabled_entries) || [];
  return [...es.map((x) => ({ ...x, key: 'e:' + x.name })), ...ds.map((x) => ({ ...x, key: 'd:' + x.name }))];
}

function filteredRows() {
  const rows = allRows().filter((x) => {
    if (M.filter === 'server' && !x.server_name) return false;
    if (M.filter === 'disabled' && !x.disabled) return false;
    if (M.filter === 'sync' && (x.disabled || x.state === 'both')) return false;
    if (M.filter === 'client' && x.state !== 'only_client') return false;
    return true;
  });
  const q = M.q.trim().toLowerCase();
  if (!q) return rows;
  return rows.filter((x) => `${x.zh || ''} ${x.display || ''} ${x.name} ${x.desc || ''}`.toLowerCase().includes(q));
}

function iconHtml(m) {
  const letter = (m.zh || m.display || m.name || 'M').trim().slice(0, 1);
  if (m.icon) return `<img class="v7-mgr-icon" src="${esc(m.icon)}" data-fb="${esc(letter)}" alt="" loading="lazy" />`;
  return `<div class="v7-mgr-icon is-ph">${esc(letter)}</div>`;
}

function rowHtml(m) {
  const first = m.zh || m.display || m.name;
  let titleLine = `<span class="v7-mgr-name">${esc(first)}</span>`;
  if (m.zh && m.display && m.zh !== m.display) titleLine += `<span class="v7-mgr-pipe">|</span><span class="v7-mgr-en">${esc(m.display)}</span>`;
  if (m.version) titleLine += `<span class="v7-mgr-ver">${esc(m.version)}</span>`;
  const stLabel = STATE_LABEL[m.state] || m.state;
  const stTag = m.state === 'both' ? '' : `<span class="v7-mgr-state ${m.state === 'size_diff' ? 'is-warn' : ''}">${stLabel}</span>`;
  const acts = [];
  acts.push(`<button type="button" class="v7-iconbtn" data-mgr-act="detail" data-key="${esc(m.key)}" title="查看模组详情">${INFO_SVG}</button>`);
  if (m.server_name || m.disabled) {
    acts.push(`<button type="button" class="v7-iconbtn" data-mgr-act="open" data-file="${esc(m.name)}" data-disabled="${m.disabled ? '1' : '0'}" title="打开所在文件夹并定位这个 jar">${FOLDER_SVG}</button>`);
  }
  if (m.disabled) {
    acts.push(`<button type="button" class="v7-iconbtn is-ok" data-mgr-act="enable" data-file="${esc(m.name)}" title="启用模组（移回 mods）">${EN_SVG}</button>`);
  } else if (m.server_name) {
    acts.push(`<button type="button" class="v7-iconbtn" data-mgr-act="disable" data-file="${esc(m.server_name)}" title="禁用模组（移入 mods_disabled，不删除）">${DIS_SVG}</button>`);
  }
  if (m.server_name || m.disabled) {
    acts.push(`<button type="button" class="v7-iconbtn is-danger" data-mgr-act="delete" data-file="${esc(m.name)}" data-disabled="${m.disabled ? '1' : '0'}" title="移入 Windows 回收站（可恢复，需先停止服务器）">${TRASH_SVG}</button>`);
  }
  return `<div class="v7-mgr-row ${m.disabled ? 'is-disabled' : ''}">
    ${iconHtml(m)}
    <div class="v7-mgr-row-main">
      <div class="v7-mgr-title">${titleLine}</div>
      <div class="v7-mgr-sub">
        <span class="v7-mtag">${esc(m.category || '实用')}</span>${stTag}
        <span class="v7-mgr-sep">·</span>
        <span class="v7-mgr-desc">${esc(m.desc || m.name)}</span>
      </div>
    </div>
    <div class="v7-mgr-row-acts">${acts.join('')}</div>
  </div>`;
}

function renderList() {
  const list = document.getElementById('v7-mgr-list');
  if (!list) return;
  if (!M.data) { list.innerHTML = '<div class="v7-mgr-empty"><div class="v7-mgr-empty-txt">正在读取模组列表…</div></div>'; return; }
  const rows = filteredRows();
  const hasFilter = M.filter !== 'all' || !!M.q.trim();
  const emptyHtml = `<div class="v7-mgr-empty">
      <div class="v7-mgr-empty-ic">${CUBE_SVG}</div>
      <div class="v7-mgr-empty-txt">${hasFilter ? '没有符合条件的模组' : '当前服务端还没有模组'}</div>
      <div class="v7-mgr-empty-sub">${hasFilter ? '试试切换上方筛选胶囊，或清空搜索关键字' : '把 .jar 模组放进服务端 mods 文件夹，或切到「下载模组」在线安装'}</div>
    </div>`;
  const html = rows.length ? rows.map(rowHtml).join('') : emptyHtml;
  if (list.innerHTML !== html) list.innerHTML = html;
}

async function doToggle(filename, enable) {
  if (!filename) return;
  if (S.st && S.st.status !== 'stopped') {
    toast('服务器正在运行或状态非停止，请先停止服务器再启用/禁用模组', 'warn', 3600);
    return;
  }
  const { askConfirm } = await import('./08-dialogs.js');
  const ok = await askConfirm({
    title: enable ? '启用这个模组？' : '禁用这个模组？',
    message: enable
      ? `将把 ${filename} 从 mods_disabled 移回 mods。下次启动服务器时生效。`
      : `将把 ${filename} 移入 mods_disabled 文件夹（不会删除文件，可随时在「已禁用」中重新启用）。下次启动服务器时生效。`,
    okText: enable ? '启用模组' : '移入 mods_disabled',
    cancelText: '取消',
    tone: enable ? 'primary' : 'danger',
  });
  if (!ok) return;
  try {
    const path = enable ? '/api/mods/restore-disabled' : '/api/mods/move-disabled';
    const r = await apiPost(path, { names: [filename] });
    if (r && r.ok === false) throw new Error(r.error || '操作失败');
    toast(enable ? `已启用 ${filename}` : `已禁用 ${filename}（可随时恢复）`, 'ok');
    M.lastFetch = 0;
    await fetchMgr(true);
  } catch (err) {
    toast((enable ? '启用失败：' : '禁用失败：') + (err.message || ''), 'error', 4600);
  }
}

async function doDelete(filename, disabled) {
  if (!filename) return;
  if (S.st && S.st.status !== 'stopped') {
    toast('服务器正在运行或状态非停止，不能删除模组；请先停止服务器', 'warn', 3800);
    return;
  }
  const { askConfirm } = await import('./08-dialogs.js');
  const ok = await askConfirm({
    title: '把模组移入回收站？',
    message: `将把 ${disabled ? 'mods_disabled（禁用目录）' : 'mods'} 中的 ${filename} 移入 Windows 回收站。\n\n不是直接粉碎：误删可以在回收站里还原。操作只在服务端停止时执行。`,
    okText: '移入回收站',
    cancelText: '取消',
    tone: 'danger',
  });
  if (!ok) return;
  try {
    const r = await apiPost('/api/mods/delete', { filename, disabled });
    if (!r || r.ok === false) throw new Error((r && r.error) || '删除失败');
    toast(`${filename} ${r.detail || '已移入回收站'}`, 'ok', 4200);
    M.lastFetch = 0;
    await fetchMgr(true);
    const { loadSecondary } = await import('./12-boot.js');
    await loadSecondary(true).catch(() => {});
  } catch (err) {
    toast('删除失败：' + (err.message || ''), 'error', 4800);
  }
}

function showDetail(key) {
  const m = allRows().find((x) => x.key === key);
  if (!m) return;
  let dlg = document.getElementById('v7-mgr-detail');
  if (!dlg) {
    dlg = document.createElement('dialog');
    dlg.id = 'v7-mgr-detail';
    dlg.className = 'v7-dialog';
    document.body.appendChild(dlg);
    dlg.addEventListener('click', (e) => { if (e.target === dlg || e.target.closest('[data-mgr-close]')) dlg.close(); });
  }
  dlg.className = 'v7-dialog psl-mod-detail';
  dlg.innerHTML = `<div class="v7-dialog-inner">
    <div class="v7-dialog-head">
      <h3 class="v7-dialog-title">${esc(m.zh || m.display || m.name)}</h3>
      ${(m.display && m.display !== (m.zh || '')) || m.version ? `<p class="v7-dialog-sub">${esc(m.display || '')}${m.version ? (m.display ? ' · ' : '') + 'v' + esc(m.version) : ''}</p>` : ''}
      <button type="button" class="v7-dialog-x" data-mgr-close aria-label="关闭">×</button>
    </div>
    <div class="v7-dialog-body">
      <dl class="v7-kv">
        <div class="v7-kv-row"><dt>模组 ID</dt><dd>${esc(m.mod_id || '—')}</dd></div>
        <div class="v7-kv-row"><dt>分类 / 状态</dt><dd>${esc(m.category || '实用')} · ${esc(STATE_LABEL[m.state] || m.state)}</dd></div>
        <div class="v7-kv-row"><dt>文件大小</dt><dd>${esc(m.size_kb)} KB</dd></div>
        <div class="v7-kv-row"><dt>服务端文件</dt><dd>${esc(m.server_name || '未安装')}</dd></div>
        <div class="v7-kv-row"><dt>客户端对应文件</dt><dd>${esc(m.client_name || '未找到')}</dd></div>
      </dl>
      <div class="psl-mod-desc-box">
        <b>模组简介</b>
        <p>${esc(m.desc || '（该模组未在配置文件中填写描述）')}</p>
      </div>
    </div>
  </div>`;
  try { dlg.showModal(); } catch (e) { dlg.setAttribute('open', ''); }
}

/* ---------------- 页内 Modrinth 下载（对标 PCL 下载列表行信息） ---------------- */
function hashColor(s) {
  let h = 0;
  for (const ch of String(s || 'x')) h = ((h << 5) - h + ch.charCodeAt(0)) | 0;
  return DL_PALETTE[Math.abs(h) % DL_PALETTE.length];
}

function fmtDownloads(n) {
  const v = Number(n || 0);
  if (v >= 1e8) return (v / 1e8).toFixed(2) + ' 亿';
  if (v >= 1e4) return (v / 1e4).toFixed(1) + ' 万';
  return String(v);
}

function timeAgo(iso) {
  if (!iso) return '';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return '';
  const sec = Math.max(0, Math.floor((Date.now() - t) / 1000));
  if (sec < 3600) return Math.max(1, Math.floor(sec / 60)) + ' 分钟前';
  if (sec < 86400) return Math.floor(sec / 3600) + ' 小时前';
  const d = Math.floor(sec / 86400);
  if (d < 60) return d + ' 天前';
  return new Date(t).toISOString().slice(0, 10);
}

function verSort(a, b) {
  const pa = String(a).split('.').map((x) => parseInt(x, 10) || 0);
  const pb = String(b).split('.').map((x) => parseInt(x, 10) || 0);
  for (let i = 0; i < 4; i++) { if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) - (pb[i] || 0); }
  return 0;
}

function mcRangeLabel(gvs) {
  const vs = (gvs || []).slice().sort(verSort);
  if (!vs.length) return '';
  if (vs.length === 1) return vs[0];
  return `${vs[0]}–${vs[vs.length - 1]}`;
}

function loaderSlugOf(text) {
  const s = String(text || '').toLowerCase();
  if (s.includes('neoforge')) return 'neoforge';
  if (s.includes('forge')) return 'forge';
  if (s.includes('fabric')) return 'fabric';
  return 'neoforge';
}

function ensureDlDefaults() {
  const ci = curInst() || {};
  // 锁定当前实例环境，避免小白手滑改错加载器/版本导致装完崩服
  if (ci && ci.id) {
    if (M._lastLockInstId !== ci.id) {
      M._lastLockInstId = ci.id;
      M.results = null;
      M.openPid = '';
      M.versions = {};
    }
    M.targetInst = ci.id;
    M.loader = loaderSlugOf(ci.loader || ci.name || '');
    M.mc = ci.mc || M.mc || '1.21.1';
  } else {
    const ins = instList();
    if (!M.targetInst || !ins.some((x) => x.id === M.targetInst)) {
      M.targetInst = (ins[0] && ins[0].id) || '';
    }
    const chosen = ins.find((x) => x.id === M.targetInst) || {};
    if (!M.loader) M.loader = loaderSlugOf(chosen.loader || '');
    if (!M.mc) M.mc = chosen.mc || '1.21.1';
  }
}

function curSrcKey() { return M.dlKind === 'modpack' ? M.srcPack : M.srcMod; }
function defaultApiForKind(kind) {
  const k = kind === 'modpack' ? M.srcPack : M.srcMod;
  if (k === 'custom') {
    const v = (M.customApi || '').trim().replace(/\/+$/, '');
    return v || (kind === 'modpack' ? 'https://api.bbsmc.net/v2' : 'https://api.modrinth.com/v2');
  }
  const f = DL_SOURCES.find((x) => x.key === k);
  return f ? f.api : '';
}
function dlItemKey(r) { return (r.project_type === 'modpack' || M.dlKind === 'modpack') ? `p:${r.project_id}` : `m:${r.project_id}`; }
function fmtBytes(n) {
  n = Number(n) || 0;
  if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
  if (n >= 1024) return (n / 1024).toFixed(0) + ' KB';
  return n + ' B';
}
async function launchPackWizard(btn, opts) {
  try {
    const { openWizard } = await import('./07-wizard.js');
    openWizard(btn, opts || {});
  } catch (e) {
    toast('导入向导打开失败：' + (e.message || e), 'error');
  }
}

function renderDownloadPanel() {
  const wrap = document.getElementById('v7-mgr-download');
  if (!wrap) return;
  ensureDlDefaults();
  const ins = instList();
  const chosen = ins.find((x) => x.id === M.targetInst) || curInst() || {};
  const loaderText = LOADER_NAMES[M.loader] || M.loader || '';
  const targetLabel = esc(chosen.name || '当前实例');
  const isPack = M.dlKind === 'modpack';
  const srcKey = curSrcKey();
  const srcOpts = DL_SOURCES.map((s) => `<option value="${s.key}"${s.key === srcKey ? ' selected' : ''}>${esc(s.label)}</option>`).join('');
  const customBar = srcKey === 'custom'
    ? `<div class="v7-dl-custombar">
        <span>自定义源（Modrinth 兼容 /v2 接口，以后你的个人网站也能按这个接口接入）：</span>
        <input id="v7-dl-custom-api" class="gf-input gf-input--sm" placeholder="https://api.example.com/v2" value="${esc(M.customApi)}" />
        <button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-dl-act="save-custom-api">保存并使用</button>
      </div>` : '';
  const chips = isPack
    ? [['', '热门推荐'], ['乌托邦', '乌托邦'], ['愚者', '愚者'], ['冒险', '冒险类'], ['科技', '科技类']]
    : [['', '热门推荐'], ['Lithium', 'Lithium'], ['FerriteCore', 'FerriteCore'], ['Create', '机械动力'], ['AppleSkin', 'AppleSkin'], ['Jade', 'Jade']];
  const curQ = (M.qText || '').trim().toLowerCase();
  const chipHtml = chips.map(([q, label]) =>
    `<button type="button" class="v7-dl-chip${curQ === q.toLowerCase() ? ' is-active' : ''}" data-dl-act="quick" data-q="${esc(q)}">${esc(label)}</button>`).join('');
  const placeholder = isPack ? '搜整合包（留空看社区热门推荐）' : '搜索模组英文名（留空看当前版本热门推荐）';
  const lockLine = isPack
    ? '<div class="v7-dl-target-lock">整合包会安装为<b>全新独立实例</b>，不会改动或覆盖你现在的服务器</div>'
    : `<div class="v7-dl-target-lock" title="自动锁定当前实例，下载时自动带所需前置模组">自动匹配当前实例：<b>${targetLabel}</b> · ${esc(loaderText)} · MC ${esc(M.mc)}</div>`;

  wrap.innerHTML = `
    <div class="v7-dl-toolbar" style="flex-wrap:wrap">
      <div class="v7-dl-filters" style="flex-wrap:wrap">
        <div class="v7-dl-kindseg">
          <button type="button" class="${!isPack ? 'is-active' : ''}" data-dl-act="kind" data-kind="mod">模组</button>
          <button type="button" class="${isPack ? 'is-active' : ''}" data-dl-act="kind" data-kind="modpack">整合包</button>
        </div>
        <input id="v7-dl-q" class="gf-input gf-input--sm v7-dl-q" value="${esc(M.qText)}" placeholder="${esc(placeholder)}" />
        <button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-dl-act="search" ${M.searching ? 'disabled' : ''}>${M.searching ? '加载中…' : '搜索'}</button>
        <select id="v7-dl-source" class="v7-dl-srcsel" title="选择下载源">${srcOpts}</select>
      </div>
      ${lockLine}
    </div>
    ${customBar}
    <div class="v7-dl-chips">${chipHtml}</div>
    <div class="v7-dl-results" id="v7-dl-results"></div>
    <div class="v7-dl-jobs-wrap" id="v7-dl-jobs-card" ${M.jobs.length ? '' : 'style="display:none"'}>
      <div class="v7-dl-jobs-title">下载任务</div>
      <div class="v7-dl-jobs">${M.jobs.slice(0, 10).map(dlJobHtml).join('')}</div>
    </div>`;
  renderDlResults();
}

function syncChipActiveDom() {
  const wrap = document.getElementById('v7-mgr-download');
  if (!wrap) return;
  const q = (M.qText || '').trim().toLowerCase();
  wrap.querySelectorAll('.v7-dl-chip').forEach((c) => {
    c.classList.toggle('is-active', (c.getAttribute('data-q') || '').toLowerCase() === q);
  });
}

function renderDlResults() {
  const box = document.getElementById('v7-dl-results');
  if (!box) return;
  const isPack = M.dlKind === 'modpack';
  const loaderText = LOADER_NAMES[M.loader] || M.loader || '';
  const hasOldRows = !!(M.results && M.results.length);
  box.classList.toggle('is-refreshing', !!(M.searching && hasOldRows));
  let bodyHtml = '';
  if (M.searching && !hasOldRows) {
    // 空列表加载 → 骨架屏原位占位；已有旧结果搜索 → 保留旧行轻微降透明，绝不蒙版突变
    bodyHtml = dlSkeletonHtml();
  } else if (M.searchErr) {
    bodyHtml = `<div class="v7-dl-empty"><div class="v7-dl-empty-title" style="color:var(--gf-red,#dc2626)">搜索未完成</div><div class="v7-dl-empty-sub">${esc(M.searchErr)} <button type="button" class="v7-dl-quicklink" data-dl-act="search">重试</button></div></div>`;
  } else if (M.results === null) {
    bodyHtml = dlSkeletonHtml();
  } else if (!M.results.length) {
    bodyHtml = `<div class="v7-dl-empty"><div class="v7-dl-empty-title">没有找到匹配的结果</div><div class="v7-dl-empty-sub">可以切换右上角下载源（如 BBSMC 中文社区）或换个关键词再试试。</div></div>`;
  } else {
    const head = M.qText.trim() ? `搜索「${esc(M.qText)}」 · 前 ${M.results.length} 个结果` : (isPack ? '社区热门整合包推荐 · 点击卡片直接展开版本与下载' : `热门模组推荐 · 已按当前实例 ${esc(loaderText)} / MC ${esc(M.mc)} 筛选`);
    bodyHtml = `<div class="v7-dl-rechead">${head}</div>` + M.results.map(dlRowHtml).join('');
  }
  box.innerHTML = bodyHtml;
}

/* 只替换某一行卡片自身的 DOM：搜索框、其他行与图标完全不动，杜绝整页闪一下/输入失焦 */
function findDlRowEl(k) {
  const box = document.getElementById('v7-dl-results');
  if (!box) return null;
  const rows = box.querySelectorAll('.v7-dl-row');
  for (const r of rows) { if (r.getAttribute('data-k') === k) return r; }
  return null;
}

function setRowOpenDom(rowEl, k, open, animate = true) {
  if (!rowEl) return;
  rowEl.classList.toggle('is-open', open);
  const btn = rowEl.querySelector('.v7-dl-expand-btn');
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  const fold = rowEl.querySelector('.v7-dl-fold');
  if (fold) animateFold(fold, open, { immediate: !animate });
}

async function toggleDlRow(pid, k, anchorEl) {
  if (!pid || !k) return;
  const prevOpen = M.openPid;
  const isPack = M.dlKind === 'modpack';

  if (prevOpen === k) {
    // 收起：不销毁行 DOM，保留内部缓存内容直接平滑收拢
    M.openPid = '';
    setRowOpenDom(findDlRowEl(k), k, false, true);
    return;
  }

  M.openPid = k;
  const hasCache = Array.isArray(M.versions[k]);
  if (!hasCache) M.versionsLoading[k] = true;

  // 旧行同步平滑收起，新行原位平滑展开（可同时反向打断，不 outerHTML 重建、图标不重载）
  if (prevOpen) setRowOpenDom(findDlRowEl(prevOpen), prevOpen, false, true);
  let rowEl = findDlRowEl(k);
  if (!rowEl) { renderDlResults(); rowEl = findDlRowEl(k); }
  if (!rowEl) return;

  const fold = rowEl.querySelector('.v7-dl-fold');
  const inner = fold ? fold.querySelector('.v7-dl-fold-in') : null;
  if (inner) {
    // 缓存命中则直接填最终版本 HTML 一次动画到位；未缓存先放加载占位，接口回来后再平滑过渡到列表高度
    inner.innerHTML = dlVersionBoxHtml(k, pid, isPack);
  }
  setRowOpenDom(rowEl, k, true, true);

  if (hasCache) return;

  try {
    const r = await apiPost('/api/mods/versions', {
      project_id: pid, mc: isPack ? '' : M.mc, loader: isPack ? '' : M.loader,
      project_type: M.dlKind, api_base: defaultApiForKind(M.dlKind),
    });
    if (r && r.ok === false) { toast(r.error || '查询版本失败', 'error', 4200); M.versions[k] = []; }
    else M.versions[k] = (r && r.versions) || [];
  } catch (err) {
    M.versions[k] = [];
    toast('查询版本失败：' + (err.message || ''), 'error', 4200);
  } finally {
    M.versionsLoading[k] = false;
    const curRow = findDlRowEl(k);
    const curFold = curRow ? curRow.querySelector('.v7-dl-fold') : null;
    const curInner = curFold ? curFold.querySelector('.v7-dl-fold-in') : null;
    if (curInner) {
      const html = dlVersionBoxHtml(k, pid, isPack);
      if (M.openPid === k) {
        // 若高度动画还没播完/正在展开中，直接以最终内容重算目标高度平滑过渡
        updateFoldContent(curFold, html, { animate: true });
      } else {
        // 用户已收起或改开别的卡：静默更新缓存，下次点开直接到最终高度
        updateFoldContent(curFold, html, { animate: false });
      }
    }
  }
}

function dlRowHtml(r) {
  const isPack = (r.project_type || M.dlKind) === 'modpack';
  const pid = r.project_id || '';
  const k = dlItemKey(r);
  const isOpen = M.openPid === k;
  const ldNames = (r.loaders && r.loaders.length ? r.loaders : (isPack ? [] : [M.loader])).map((l) => LOADER_NAMES[l] || l);
  const ldText = Array.from(new Set(ldNames)).filter(Boolean).join(' / ');
  const titleHtml = (r.zh_title && r.zh_title.toLowerCase() !== r.title.toLowerCase())
    ? `<strong>${esc(r.zh_title)}</strong><span class="v7-dl-pipe">|</span><span class="v7-dl-en">${esc(r.title)}</span>`
    : `<strong>${esc(r.title || r.slug)}</strong>`;
  const iconHtmlRow = r.icon_url
    ? `<img class="v7-dl-icon" src="${esc(r.icon_url)}" data-fb="${esc((r.title || '?').slice(0, 1))}" data-clr="${hashColor(r.slug || pid)}" alt="" loading="lazy" />`
    : `<div class="v7-dl-icon is-letter" style="background:${hashColor(r.slug || pid)}">${esc((r.title || '?').slice(0, 1))}</div>`;
  const metaVer = isPack
    ? esc([r.game_versions?.length ? '支持 MC ' + r.game_versions.slice(-3).join(' / ') : '', ldText].filter(Boolean).join(' · '))
    : esc(`${ldText || loaderTextFallback()} · 适配当前 MC ${M.mc}`);
  const btnLabel = '查看版本';
  return `<div class="v7-dl-row v7-dl-cardclick ${isOpen ? 'is-open' : ''}" data-pid="${esc(pid)}" data-k="${esc(k)}">
    ${iconHtmlRow}
    <div class="v7-dl-main">
      <div class="v7-dl-title">${titleHtml}${r.installed ? '<span class="v7-dl-installed-tag">已安装</span>' : ''}</div>
      <div class="v7-dl-desc">${esc(r.description || r.slug)}</div>
      <div class="v7-dl-meta">
        <span class="v7-dl-ver">${metaVer || '整合包'}</span>
        <span>下载量 ${esc(fmtDownloads(r.downloads))}</span>
      </div>
    </div>
    <div class="v7-dl-row-act">
      <button type="button" class="v7-dl-expand-btn" data-dl-act="versions" data-pid="${esc(pid)}" data-k="${esc(k)}" aria-expanded="${isOpen ? 'true' : 'false'}"><span>${btnLabel}</span><span class="v7-dl-caret" aria-hidden="true">▾</span></button>
    </div>
    <div class="v7-dl-fold" data-fold-open="${isOpen ? '1' : '0'}" style="height:${isOpen ? 'auto' : '0px'};overflow:hidden"${isOpen ? '' : ' inert'}><div class="v7-dl-fold-in">${isOpen ? dlVersionBoxHtml(k, pid, isPack) : ''}</div></div>
  </div>`;
}

function loaderTextFallback() { return LOADER_NAMES[M.loader] || M.loader || ''; }

function dlVersionBoxHtml(k, pid, isPack) {
  const vers = M.versions[k] || [];
  if (M.versionsLoading[k]) return '<div class="v7-dl-verbox"><div class="v7-dl-hint">正在查询兼容版本…</div></div>';
  if (!vers.length) return `<div class="v7-dl-verbox"><div class="v7-dl-hint">${isPack ? '暂未找到可用的版本文件' : '没有找到完全匹配当前加载器和 MC 版本的构建。'}</div></div>`;
  const hasExt = vers.some((v) => v.external_url && !v.file);
  const rows = vers.map((v) => {
    const subMeta = isPack
      ? [v.game_versions?.length ? 'MC ' + v.game_versions.slice(-3).join('/') : '', (v.loaders || []).map((l) => LOADER_NAMES[l] || l).join('/')].filter(Boolean).join(' · ')
      : '自动补齐所需前置';
    let act = '';
    if (!isPack) {
      act = `<button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-dl-act="install" data-pid="${esc(pid)}" data-vid="${esc(v.id)}" ${v.file ? '' : 'disabled'}>下载到此实例</button>`;
    } else if (v.file) {
      act = `<button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-dl-act="pack-dl" data-vid="${esc(v.id)}">下载包文件${v.file.size ? ' · ' + fmtBytes(v.file.size) : ''}</button>`;
    } else if (v.external_url) {
      act = `<button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" data-dl-act="open-url" data-url="${esc(v.external_url)}">在浏览器打开${esc(v.netdisk_name || '下载页')}</button>`;
    } else {
      act = '<span class="v7-dl-sub">暂无可下载文件</span>';
    }
    return `<div class="v7-dl-veritem">
      <div><strong>${esc(v.name || v.version_number)}</strong><span class="v7-dl-sub"> · ${esc(subMeta)}${v.file && v.file.filename ? ' · ' + esc(v.file.filename) : ''}</span></div>
      ${act}
    </div>`;
  }).join('');
  const foot = isPack ? `<div class="v7-dl-hint" style="margin-top:6px">${hasExt ? '带网盘的版本：在浏览器下载好 .mrpack/.zip 后拖进左上角「导入整合包」即可自动转服务端。' : ''} <button type="button" class="v7-dl-quicklink" data-dl-act="open-import">选择本地整合包文件导入</button></div>` : '';
  return `<div class="v7-dl-verbox">${rows}${foot}</div>`;
}

function dlJobHtml(j) {
  const pct = Math.max(0, Math.min(100, Number(j.percent ?? j.progress ?? 0) || 0));
  const done = j.status === 'done';
  const err = j.status === 'error';
  const isPk = j.job_type === 'modpack';
  const stMap = { queued: '排队中', preparing: '准备下载', verifying: '校验完整性', running: `${pct.toFixed(0)}%` };
  const label = done ? (isPk ? '整合包已就绪' : '已完成') : err ? `失败：${j.error || ''}` : (stMap[j.status] || `${pct.toFixed(0)}%`);
  const name = j.filename || j.version_name || j.project_id || '文件';
  const tag = j.is_dependency ? '前置 · ' : '';
  const actBtn = (isPk && done && j.stage_id)
    ? `<button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-dl-act="import-staged" data-stage="${esc(j.stage_id)}" data-fname="${esc(name)}" style="margin-top:6px">导入为服务器</button>` : '';
  return `<div class="v7-dl-job">
    <div class="v7-dl-job-row"><span>${esc(tag + name)}</span><span class="${err ? 'is-err' : ''}">${esc(label)}</span></div>
    <div class="v7-dl-bar"><div class="v7-dl-bar-in" style="width:${done ? 100 : pct}%;background:${err ? 'var(--gf-red,#dc2626)' : ''}"></div></div>
    ${actBtn}
  </div>`;
}

function syncDlSearchBtn() {
  const wrap = document.getElementById('v7-mgr-download');
  if (!wrap) return;
  const sb = wrap.querySelector('[data-dl-act="search"]');
  if (sb) { sb.disabled = !!M.searching; sb.textContent = M.searching ? '搜索中…' : '搜索'; }
}
async function doDlSearch(fromAuto = false) {
  ensureDlDefaults();
  const inp = document.getElementById('v7-dl-q');
  if (inp) M.qText = inp.value;
  const srcK = curSrcKey();
  if (srcK === 'custom' && !(M.customApi || '').trim()) {
    M.results = []; M.searchErr = '';
    if (!fromAuto) toast('请先在上方填写自定义源 API 地址（https:// 开头）再点保存', 'warn');
    renderDlResults();
    return;
  }
  const isPack = M.dlKind === 'modpack';
  const seq = ++M._seq;
  M.searching = true; M.searchErr = '';
  syncChipActiveDom();
  syncDlSearchBtn();
  renderDlResults();
  try {
    const r = await apiPost('/api/mods/search', {
      q: (M.qText || '').trim(),
      mc: isPack ? '' : M.mc,
      loader: isPack ? '' : M.loader,
      project_type: M.dlKind,
      api_base: defaultApiForKind(M.dlKind),
      limit: 16,
    });
    if (seq !== M._seq) return;
    if (r && r.ok === false) { M.results = null; M.searchErr = r.error || '搜索失败'; }
    else { M.results = (r && r.results) || []; M.totalHits = (r && r.total_hits) || M.results.length; }
  } catch (e) {
    if (seq !== M._seq) return;
    M.results = null; M.searchErr = '搜索失败：' + (e.message || '');
  } finally {
    if (seq === M._seq) { M.searching = false; syncDlSearchBtn(); renderDlResults(); }
  }
}

async function onDlAction(btn) {
  const act = btn.getAttribute('data-dl-act');
  if (act === 'kind') {
    const kind = btn.getAttribute('data-kind') === 'modpack' ? 'modpack' : 'mod';
    if (kind === M.dlKind) return;
    M.dlKind = kind;
    localStorage.setItem('gf-dl-kind', kind);
    M.qText = ''; M.results = null; M.openPid = ''; M.versions = {}; M.searchErr = '';
    renderDownloadPanel();
    await doDlSearch(true);
    return;
  }
  if (act === 'search') { await doDlSearch(false); return; }
  if (act === 'quick') {
    M.qText = btn.getAttribute('data-q') || '';
    const inp = document.getElementById('v7-dl-q');
    if (inp) inp.value = M.qText;
    await doDlSearch(false);
    return;
  }
  if (act === 'save-custom-api') {
    const val = (M.customApi || '').trim().replace(/\/+$/, '');
    if (!/^https:\/\/.+/i.test(val) && !/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?\//i.test(val)) {
      toast('自定义源需以 https:// 开头（例如 https://api.bbsmc.net/v2）', 'warn');
      return;
    }
    M.customApi = val;
    localStorage.setItem('gf-dl-custom-api', val);
    M.qText = ''; M.results = null; M.openPid = '';
    toast('自定义源已保存，正在拉取推荐', 'ok');
    await doDlSearch(true);
    return;
  }
  if (act === 'open-url') {
    const url = btn.getAttribute('data-url') || '';
    try {
      const r = await apiPost('/api/mods/open-url', { url });
      if (r && r.ok === false) toast(r.error || '无法打开链接', 'error', 4200);
      else toast('已在默认浏览器中打开下载页', 'ok', 2600);
    } catch (e) { toast('打开失败：' + (e.message || ''), 'error'); }
    return;
  }
  if (act === 'open-import') {
    await launchPackWizard(btn, {});
    return;
  }
  if (act === 'import-staged') {
    const sid = btn.getAttribute('data-stage') || '';
    const fn = btn.getAttribute('data-fname') || '已下载整合包';
    if (sid) await launchPackWizard(btn, { stageId: sid, stageName: fn });
    return;
  }
  if (act === 'pack-dl') {
    const vid = btn.getAttribute('data-vid') || '';
    if (!vid) return;
    btn.disabled = true;
    try {
      const r = await apiPost('/api/mods/download-pack', { version_id: vid, api_base: defaultApiForKind('modpack') });
      if (r && r.ok === false) throw new Error(r.error || '下载启动失败');
      toast('开始下载整合包，完成后点击下方「导入为服务器」即可转服务端', 'ok', 4600);
      pollDlJobs();
    } catch (e) { toast('无法开始下载整合包：' + (e.message || ''), 'error', 4800); }
    finally { btn.disabled = false; }
    return;
  }
  if (act === 'versions') {
    const pid = btn.getAttribute('data-pid');
    const k = btn.getAttribute('data-k') || `m:${pid}`;
    await toggleDlRow(pid, k, btn);
    return;
  }
  if (act === 'install') {
    const pid = btn.getAttribute('data-pid');
    const vid = btn.getAttribute('data-vid');
    const k = `m:${pid}`;
    const v = ((M.versions[k] || []).find((x) => x.id === vid)) || { name: vid, file: { filename: '' } };
    const tInst = instList().find((x) => x.id === M.targetInst) || {};
    const { askConfirm } = await import('./08-dialogs.js');
    const ok = await askConfirm({
      title: '下载模组到当前实例？',
      message: `下载「${v.name}」到「${tInst.name || M.targetInst}」，缺少的必需前置模组会自动一并下载（已存在同名文件自动跳过，绝不覆盖）。\n若朋友客户端也需要装此模组，记得同步给他们。`,
      okText: '确认下载',
      cancelText: '取消',
      tone: 'primary',
    });
    if (!ok) return;
    try {
      const r = await apiPost('/api/mods/install', { version_id: vid, instance_id: M.targetInst, api_base: defaultApiForKind('mod') });
      if (r && r.ok === false) throw new Error(r.error || '启动下载失败');
      toast(`已开始下载${r.deps_count ? `（含 ${r.deps_count} 个前置模组）` : ''}，进度见下方任务列表`, 'ok');
      pollDlJobs();
    } catch (err) {
      toast('无法开始下载：' + (err.message || ''), 'error', 4600);
    }
  }
}

async function pollDlJobs() {
  if (S.view !== 'mods' || M.mode !== 'download') { M.jobsTimer = null; return; }
  try {
    const d = await apiGet('/api/tools/mod-jobs');
    M.jobs = (d && Array.isArray(d.jobs)) ? d.jobs : [];
    for (const j of M.jobs) {
      if (j.status === 'done' || j.status === 'error') {
        if (!M.seenFinal.has(j.id)) {
          M.seenFinal.add(j.id);
          if (j.status === 'done') {
            toast(j.job_type === 'modpack' ? `整合包 ${j.filename} 已下载并通过校验，点任务下方「导入为服务器」继续` : `模组 ${j.filename} 已下载并通过哈希校验（重启服务端后生效）`, 'ok', 4200);
          } else {
            toast(`${j.job_type === 'modpack' ? '整合包' : '模组'}下载失败：${j.error || j.filename}`, 'error', 5200);
          }
          if (j.job_type !== 'modpack') {
            M.lastFetch = 0;
            const { loadSecondary } = await import('./12-boot.js');
            await loadSecondary(true).catch(() => {});
          }
        }
      }
    }
    const card = document.getElementById('v7-dl-jobs-card');
    if (card) {
      card.style.display = M.jobs.length ? '' : 'none';
      const box = card.querySelector('.v7-dl-jobs');
      if (box) box.innerHTML = M.jobs.slice(0, 10).map(dlJobHtml).join('');
    }
  } catch (e) {}
  if (M.jobsTimer) clearTimeout(M.jobsTimer);
  M.jobsTimer = setTimeout(pollDlJobs, 2000);
}
