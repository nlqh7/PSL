import { $, S, apiGet, apiPost, curInst, esc, icon, instList, toast } from './01-core-state.js';

/* ---------------- 工具箱：内存 / Modrinth 模组下载与分段提速 / 端口与 Java 环境 ---------------- */
const T = {
  q: '', mc: '', loader: 'neoforge', targetInst: '',
  results: null, searchErr: '', searching: false, searchMeta: '',
  openPid: '', versions: {}, versionsLoading: {},
  jobs: [], jobsSig: '', seenFinal: new Set(),
  portRes: null, portErr: '', portInput: '',
  manualClean: null, cleaning: false, structSig: '',
  timer: null,
};

function normLoader(inst) {
  const s = String((inst && inst.loader) || '').toLowerCase();
  if (s.includes('neoforge')) return 'neoforge';
  if (s.includes('fabric')) return 'fabric';
  if (s.includes('quilt')) return 'quilt';
  if (s.includes('forge')) return 'forge';
  return 'neoforge';
}

function ensureToolsDefaults() {
  const ci = curInst() || {};
  if (!T.targetInst) T.targetInst = ci.id || (instList()[0] && instList()[0].id) || '';
  if (!T.mc) T.mc = ci.mc || '1.21.1';
  if (!T.loader) T.loader = normLoader(ci);
  if (!T.portInput) T.portInput = String(ci.port || (S.st && S.st.port) || '25565');
}

export function ensureToolsSection() {
  ensureToolsDefaults();
  let sec = document.getElementById('view-tools');
  if (sec) return sec;
  sec = document.createElement('section');
  sec.id = 'view-tools';
  sec.className = 'v7-native-view';
  sec.setAttribute('aria-label', '工具箱');
  const vp = document.querySelector('.gf-viewport') || document.querySelector('main') || document.body;
  vp.appendChild(sec);
  bindSectionEvents(sec);
  window.addEventListener('mcsc:open-tools', () => { openTools(); });
  return sec;
}

export async function openTools() {
  ensureToolsSection();
  document.querySelectorAll('.gf-view, #view-instances').forEach((s) => s.classList.remove('is-active'));
  const sec = document.getElementById('view-tools');
  if (sec) sec.classList.add('is-active');
  S.view = 'tools';
  renderTools(true);
  try {
    const { renderChrome } = await import('./05-chrome-nav.js');
    renderChrome(true);
  } catch (e) {}
  const main = document.querySelector('.gf-main') || document.getElementById('view-tools');
  if (main) main.scrollTop = 0;
  pollJobs();
}

export function renderTools(force = false) {
  if (S.view !== 'tools') return;
  ensureToolsDefaults();
  const sec = ensureToolsSection();
  const sig = JSON.stringify([
    T.results, T.searchErr, T.searching, T.openPid, T.versions, T.versionsLoading,
    T.manualClean, T.cleaning, T.portRes, T.portErr,
    !!(S.settings && S.settings.auto_clean_before_start !== false),
    S.settings && S.settings.java_path,
    S.st && S.st.java, S.st && S.st.prestart_clean, T.targetInst, T.mc, T.loader,
  ]);
  if (!force && sig === T.structSig) {
    refreshLiveNumbers();
    renderJobs();
    return;
  }
  T.structSig = sig;
  // 保留正在输入的文本，避免重绘吞掉输入
  const prevQ = document.getElementById('tool-mod-q')?.value;
  const prevPort = document.getElementById('tool-port-input')?.value;
  if (prevQ != null) T.q = prevQ;
  if (prevPort != null) T.portInput = prevPort;

  sec.innerHTML = `
    <div class="v7-stack">
      <div class="v7-hero v7-hero--deck" data-st="global">
        <div class="v7-hero-main">
          <div class="v7-tool-plain-head">本机工具</div>
        </div>
        <div class="v7-hero-deckbox">
          <div class="v7-deckbox-head"><span>模组下载目标实例</span></div>
          <select id="tool-target-inst" class="gf-select" aria-label="模组下载目标实例">
            ${instList().map((x) => `<option value="${esc(x.id)}" ${x.id === T.targetInst ? 'selected' : ''}>${esc(x.name || x.id)}（MC ${esc(x.mc || '未知')}）</option>`).join('')}
          </select>
        </div>
      </div>

      <div class="v7-grid-2">
        <div class="v7-card">
          <div class="v7-card-head">
            <div class="v7-card-title">${icon('save', 'gf-icon gf-icon--sm')}<span>内存清理</span></div>
            <button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" data-tool-act="clean-now" ${T.cleaning ? 'disabled' : ''}>${T.cleaning ? '清理中…' : '立即清理'}</button>
          </div>
          <div id="tool-mem-summary" class="v7-tool-mem-box">${memSummaryHtml()}</div>
          <label class="v7-switch-row">
            <input type="checkbox" data-tool-change="auto-preclean" ${(S.settings && S.settings.auto_clean_before_start !== false) ? 'checked' : ''} />
            <b>每次开服前自动清理内存</b>
          </label>
          ${prestartCleanHtml()}
          ${T.manualClean ? (T.manualClean.ok === false ? `<p class="v7-card-desc" style="margin-top:8px;color:var(--gf-warn)">清理未释放内存：${esc(T.manualClean.error || T.manualClean.note || '无可收紧工作集')}</p>` : `<p class="v7-card-desc" style="margin-top:8px">可用内存 ${esc(T.manualClean.before_avail_gb ?? '—')} → ${esc(T.manualClean.after_avail_gb ?? '—')} GB${T.manualClean.freed_mb != null ? `（释放 ${esc(T.manualClean.freed_mb)} MB）` : ''}</p>`) : ''}
        </div>

        <div class="v7-card">
          <div class="v7-card-head">
            <div class="v7-card-title">${icon('shield', 'gf-icon gf-icon--sm')}<span>端口与运行环境</span></div>
            <button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" data-v7-act="open-env">配置 Java 路径</button>
          </div>
          <div class="v7-port-check-row">
            <input type="text" id="tool-port-input" class="gf-input" value="${esc(T.portInput)}" placeholder="端口号 1-65535" aria-label="待检测端口" />
            <button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-tool-act="port-check">检测端口</button>
          </div>
          <div class="v7-port-result">${portResultHtml()}</div>
          <div class="v7-java-mini">${javaMiniHtml()}</div>
        </div>
      </div>

      <div class="v7-card">
        <div class="v7-card-head">
          <div class="v7-card-title">${icon('mods', 'gf-icon gf-icon--sm')}<span>模组搜索与下载（Modrinth）</span></div>
        </div>
        <div class="v7-modsearch-bar">
          <input type="search" id="tool-mod-q" class="gf-input" value="${esc(T.q)}" placeholder="搜索模组英文名或中文名，如 Lithium / 锂" aria-label="搜索 Modrinth 模组" />
          <input type="text" id="tool-mod-mc" class="gf-input is-sm" value="${esc(T.mc)}" title="Minecraft 版本" aria-label="Minecraft 版本" />
          <select id="tool-mod-loader" class="gf-select is-sm" aria-label="加载器">
            ${[['neoforge', 'NeoForge'], ['forge', 'Forge'], ['fabric', 'Fabric'], ['quilt', 'Quilt']].map(([v, l]) => `<option value="${v}" ${T.loader === v ? 'selected' : ''}>${l}</option>`).join('')}
          </select>
          <button type="button" class="gf-btn gf-btn--primary" data-tool-act="mod-search" ${T.searching ? 'disabled' : ''}>${T.searching ? '搜索中…' : '搜索模组'}</button>
        </div>
        <div class="v7-quick-queries">
          <span>常用</span>
          <button type="button" class="v7-quicklink" data-tool-act="quick-query" data-q="lithium">Lithium</button>
          <button type="button" class="v7-quicklink" data-tool-act="quick-query" data-q="ferritecore">FerriteCore</button>
          <button type="button" class="v7-quicklink" data-tool-act="quick-query" data-q="chunky">Chunky</button>
        </div>
        ${T.searchMeta ? `<p class="v7-card-desc" style="margin-top:8px">${esc(T.searchMeta)}</p>` : ''}
        ${T.searchErr ? `<div class="v7-warn-strip" style="margin-top:8px" role="alert">${icon('alert', 'gf-icon gf-icon--sm')}<span>${esc(T.searchErr)}</span></div>` : ''}
        <div class="v7-mod-results">${searchResultsHtml()}</div>
      </div>

      <div class="v7-card">
        <div class="v7-card-head">
          <div class="v7-card-title">${icon('backups', 'gf-icon gf-icon--sm')}<span>下载任务</span></div>
        </div>
        <div id="tool-jobs-list">${jobsHtml()}</div>
      </div>
    </div>`;
  renderJobs();
  refreshLiveNumbers();
}

function refreshLiveNumbers() {
  if (S.view !== 'tools') return;
  const host = document.getElementById('tool-mem-summary');
  if (host) host.innerHTML = memSummaryHtml();
}

function memSummaryHtml() {
  const m = (S.st && S.st.memory) || S.memory || {};
  const avail = m.avail_gb != null ? m.avail_gb : '—';
  const total = m.total_gb != null ? m.total_gb : '—';
  const load = Number(m.load_pct) || 0;
  return `<div class="v7-tool-mem-nums"><b>可用 ${esc(avail)} / ${esc(total)} GB</b><span>内存负载 ${esc(load)}%</span></div>
    <div class="v7-res-bar" style="margin-top:8px"><i style="width:${Math.max(0, Math.min(100, load))}%"></i></div>`;
}

function prestartCleanHtml() {
  const pc = S.st && S.st.prestart_clean;
  if (!pc) return '';
  if (!pc.ok) return `<p class="v7-card-desc is-warn" style="margin-top:8px;color:var(--gf-warn)">上次启动前清理未成功（已继续启动）：${esc(pc.error || '未知原因')}</p>`;
  return `<p class="v7-card-desc" style="margin-top:8px;color:var(--gf-ok)">上次开服前已自动清理：可用内存 ${esc(pc.before_avail_gb ?? '—')} → ${esc(pc.after_avail_gb ?? '—')} GB（约释放 ${esc(pc.freed_mb ?? 0)} MB）。</p>`;
}

function javaMiniHtml() {
  const ji = S.st && S.st.java;
  if (!ji) return '<p class="v7-card-desc" style="margin-top:10px">Java 探测数据暂未返回。</p>';
  const cls = ji.status === 'ok' ? (ji.match === false ? 'is-warn' : 'is-ok') : 'is-warn';
  const txt = ji.status === 'ok' ? `Java ${ji.version}（主版本 ${ji.major}${ji.required_major ? ` / 需要 ≥${ji.required_major}` : ''}）` : (ji.detail || ji.status);
  return `<p class="v7-card-desc" style="margin-top:10px">Java：<b class="${cls}" style="color:inherit">${esc(txt)}</b><br><span style="word-break:break-all">${esc(ji.path || '')}</span></p>`;
}

function portResultHtml() {
  if (T.portErr) return `<p class="v7-card-desc" style="margin-top:8px;color:var(--gf-warn)">${esc(T.portErr)}</p>`;
  const r = T.portRes;
  if (!r) return '';
  const st = r.listening ? (r.is_java ? '疑似残留 Java' : '已被占用') : (r.listening === false ? '空闲' : '未知');
  const cls = r.listening ? 'is-warn' : 'is-ok';
  return `<div class="v7-port-result-box" style="margin-top:10px;padding:10px 12px;border-radius:10px;background:var(--gf-bg-surface-2)">
    <b class="${cls}" style="color:${r.listening ? 'var(--gf-warn)' : 'var(--gf-ok)'}">端口 ${esc(r.port)}：${esc(st)}</b>
    <p class="v7-card-desc" style="margin-top:4px">${r.pid ? `PID ${esc(r.pid)} · ${esc(r.process || '进程名未知')}<br>` : ''}${esc(r.advice || '')}</p>
  </div>`;
}

const CAT_ZH = { optimization: '性能优化', utility: '实用', library: '支持库', decoration: '装饰', adventure: '冒险', magic: '魔法', technology: '科技', food: '食物', combat: '战斗', storage: '仓储', transportation: '交通', worldgen: '世界生成' };
const LOADER_SET = new Set(['neoforge', 'forge', 'fabric', 'quilt']);

function formatDownloads(n) {
  const x = Number(n) || 0;
  if (x >= 100000000) return (x / 100000000).toFixed(2) + ' 亿';
  if (x >= 10000) return (x / 10000).toFixed(1) + ' 万';
  return String(x);
}

function searchResultsHtml() {
  if (!T.results) return '<div class="v7-logbox-empty" style="margin-top:12px">输入模组名搜索，或点击上方常用服务端辅助模组开始；默认按当前实例的 MC 版本与加载器筛选。</div>';
  if (!T.results.length) return `<div class="v7-logbox-empty" style="margin-top:12px">没有找到匹配「MC ${esc(T.mc)} · ${esc(T.loader)}」的模组，可调整上方筛选条件后重试。</div>`;
  return `<div class="v7-mod-list">${T.results.map((r) => {
    const open = T.openPid === r.project_id;
    const vs = T.versions[r.project_id];
    const tags = (r.categories || []).filter((c) => !LOADER_SET.has(String(c).toLowerCase()) && CAT_ZH[c]).slice(0, 2)
      .map((c) => `<span class="v7-mtag">${esc(CAT_ZH[c])}</span>`).join('');
    const ic = r.icon_url
      ? `<div class="v7-mod-icwrap"><img class="v7-mod-img" src="${esc(r.icon_url)}" alt="" loading="lazy" data-fb="${esc(r.title || '?')}" /></div>`
      : `<div class="v7-mod-icwrap"><div class="v7-mod-badge-ic">${esc((r.title || '?')[0].toUpperCase())}</div></div>`;
    return `<div class="v7-mod-item">
      <div class="v7-mod-item-head">
        ${ic}
        <div class="v7-mod-item-main">
          <div class="v7-mod-item-title">${r.zh_title ? `<b>${esc(r.zh_title)}</b><span class="v7-mod-sep">|</span>` : ''}<b>${esc(r.title)}</b><span class="v7-mod-sep">|</span><span class="v7-mod-subname">${esc(r.slug)}</span>${tags}${r.server_unsupported ? '<span class="v7-tag is-danger">纯客户端</span>' : ''}</div>
          <p class="v7-mod-desc">${esc(r.description || '')}</p>
          <div class="v7-mod-meta-pcl"><span>${esc((Array.isArray(r.loaders) && r.loaders.length ? r.loaders.map((l) => ({ neoforge: 'NeoForge', forge: 'Forge', fabric: 'Fabric' }[l] || l)).join(' / ') : T.loader))} · MC ${esc(mcRangeText(r.game_versions, T.mc))}</span><span class="sep">|</span><span>下载量 ${formatDownloads(r.downloads)}</span>${r.date_modified ? `<span class="sep">|</span><span>${esc(timeAgoShort(r.date_modified))}更新</span>` : ''}<span class="sep">|</span><span class="src">Modrinth</span></div>
        </div>
        <button type="button" class="gf-btn ${open ? 'gf-btn--secondary' : 'gf-btn--primary'} gf-btn--sm" data-tool-act="mod-versions" data-pid="${esc(r.project_id)}" ${r.server_unsupported ? 'disabled title="纯客户端模组不适合装到服务端"' : ''}>${r.server_unsupported ? '仅客户端' : open ? '收起版本' : '选版本下载'}</button>
      </div>
      ${open ? `<div class="v7-mod-versions">${versionsHtml(r.project_id, vs)}</div>` : ''}
    </div>`;
  }).join('')}</div>`;
}

function mcRangeText(gvs, fallback) {
  const list = (Array.isArray(gvs) ? gvs : []).filter((v) => /^\d+\.\d+(\.\d+)?$/.test(String(v)));
  if (!list.length) return fallback;
  const sorted = list.slice().sort((a, b) => {
    const pa = a.split('.').map(Number), pb = b.split('.').map(Number);
    return (pa[0] - pb[0]) || ((pa[1] || 0) - (pb[1] || 0)) || ((pa[2] || 0) - (pb[2] || 0));
  });
  return sorted.length === 1 ? sorted[0] : `${sorted[0]}–${sorted[sorted.length - 1]}`;
}

function timeAgoShort(iso) {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return '';
  const sec = Math.max(0, (Date.now() - t) / 1000);
  if (sec < 3600) return Math.max(1, Math.round(sec / 60)) + ' 分钟前';
  if (sec < 86400) return Math.round(sec / 3600) + ' 小时前';
  const d = Math.floor(sec / 86400);
  return d < 60 ? d + ' 天前' : new Date(t).toISOString().slice(0, 10) + ' ';
}

function versionsHtml(pid, vs) {
  if (T.versionsLoading[pid]) return '<p class="v7-card-desc">正在查询与实例匹配的版本…</p>';
  if (!vs || !vs.length) return '<p class="v7-card-desc">没有找到匹配当前 MC 版本与加载器的发布版本，可调整筛选条件。</p>';
  return vs.map((v) => {
    const f = v.file || {};
    const sizeMb = f.size ? (f.size / 1048576).toFixed(1) + ' MB' : '未知大小';
    return `<div class="v7-ver-row">
      <div class="v7-ver-info">
        <b>${esc(v.name)}</b>
        <span class="v7-tag ${v.version_type === 'release' ? 'is-accent' : ''}">${esc(v.version_type)}</span>
        <span class="v7-ver-meta">${esc(f.filename || '无 jar')} · ${sizeMb} · MC ${esc((v.game_versions || []).join('/'))}</span>
      </div>
      <button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-tool-act="mod-install" data-pid="${esc(pid)}" data-vid="${esc(v.id)}" ${!f.filename ? 'disabled' : ''}>下载到 mods</button>
    </div>`;
  }).join('');
}

function jobsHtml() {
  if (!T.jobs.length) return '<div class="v7-logbox-empty">暂无下载任务。</div>';
  return `<div class="v7-dl-jobs">${T.jobs.map((j) => {
    const stMap = { preparing: '准备中', running: '下载中', verifying: '哈希校验中', done: '已完成', error: '失败' };
    const label = stMap[j.status] || j.status;
    const modeTxt = j.mode === 'segmented' ? '多线程分段' : j.mode === 'single' ? '单流下载' : '待连接';
    const active = ['preparing', 'running', 'verifying'].includes(j.status);
    const speed = j.speed_bps ? (j.speed_bps / 1048576).toFixed(1) + ' MB/s' : '';
    const mb = (b) => b ? (b / 1048576).toFixed(1) + ' MB' : '0 MB';
    return `<div class="v7-dl-job" data-status="${esc(j.status)}">
      <div class="v7-dl-job-top">
        <b>${esc(j.filename || ('任务 ' + j.id))}</b>
        <span class="v7-tag ${j.status === 'done' ? 'is-accent' : j.status === 'error' ? 'is-danger' : ''}">${esc(label)}</span>
        <span class="v7-ver-meta">${esc(modeTxt)}${active && speed ? ' · ' + esc(speed) : ''}${j.version_name ? ' · v' + esc(j.version_name) : ''}</span>
      </div>
      ${active ? `<div class="v7-res-bar" style="margin-top:7px"><i style="width:${Math.min(100, Number(j.percent) || 0)}%"></i></div>` : ''}
      ${j.status === 'running' ? `<div class="v7-ver-meta" style="margin-top:4px">${mb(j.downloaded_bytes)} / ${mb(j.total_bytes)}（${esc(j.percent)}%）</div>` : ''}
      ${j.status === 'done' ? `<div class="v7-ver-meta" style="margin-top:4px;color:var(--gf-ok)">已写入：${esc(j.path)}</div>` : ''}
      ${j.status === 'error' ? `<div class="v7-ver-meta" style="margin-top:4px;color:var(--gf-danger)">${esc(j.error || '下载失败')}</div>` : ''}
    </div>`;
  }).join('')}</div>`;
}

function renderJobs() {
  const host = document.getElementById('tool-jobs-list');
  if (!host) return;
  const sig = JSON.stringify(T.jobs.map((j) => [j.id, j.status, j.percent, Math.round(j.speed_bps / 65536), j.error]));
  if (sig === T.jobsSig && host.innerHTML) return;
  T.jobsSig = sig;
  host.innerHTML = jobsHtml();
}

function formatCount(n) {
  const x = Number(n) || 0;
  return x >= 10000 ? (x / 10000).toFixed(1) + ' 万' : String(x);
}

async function pollJobs() {
  if (T.timer) { clearTimeout(T.timer); T.timer = null; }
  let hasActive = false;
  try {
    const d = await apiGet('/api/tools/mod-jobs');
    T.jobs = (d && Array.isArray(d.jobs)) ? d.jobs : [];
    for (const j of T.jobs) {
      if (j.status === 'done' || j.status === 'error') {
        if (!T.seenFinal.has(j.id)) {
          T.seenFinal.add(j.id);
          if (j.status === 'done') toast(`模组 ${j.filename} 已下载并通过哈希校验（重启服务端后生效）`, 'ok', 4200);
          else toast(`下载失败：${j.error || j.filename}`, 'error', 5200);
          try {
            const { refreshCore, loadSecondary } = await import('./12-boot.js');
            await refreshCore(); await loadSecondary(true);
          } catch (e) {}
          if (S.view === 'tools') T.structSig = '';
        }
      }
    }
    hasActive = T.jobs.some((j) => ['preparing', 'running', 'verifying'].includes(j.status));
    if (S.view === 'tools') renderJobs();
  } catch (e) {}
  if (hasActive || S.view === 'tools') T.timer = setTimeout(pollJobs, hasActive ? 900 : 4500);
}

function bindSectionEvents(sec) {
  sec.addEventListener('change', async (e) => {
    const ch = e.target.getAttribute('data-tool-change');
    if (ch === 'auto-preclean') {
      const val = !!e.target.checked;
      try {
        const r = await apiPost('/api/settings', { auto_clean_before_start: val });
        if (r && r.settings) S.settings = r.settings;
        toast(val ? '已开启：每次开服前自动清理内存' : '已关闭开服前自动清理内存', 'ok');
      } catch (err) {
        toast('保存设置失败：' + (err.message || ''), 'error');
      }
      T.structSig = '';
      renderTools(true);
      return;
    }
    if (e.target.id === 'tool-target-inst') { T.targetInst = e.target.value; T.openPid = ''; T.versions = {}; T.structSig = ''; renderTools(true); return; }
    if (e.target.id === 'tool-mod-loader') { T.loader = e.target.value; }
    if (e.target.id === 'tool-mod-mc') { T.mc = e.target.value.trim(); }
  });
  sec.addEventListener('error', (e) => {
    const img = e.target;
    if (img && img.classList && img.classList.contains('v7-mod-img')) {
      const fb = document.createElement('div');
      fb.className = 'v7-mod-badge-ic';
      fb.textContent = String(img.getAttribute('data-fb') || '?').slice(0, 1).toUpperCase();
      img.replaceWith(fb);
    }
  }, true);
  sec.addEventListener('input', (e) => {
    if (e.target.id === 'tool-mod-q') T.q = e.target.value;
    if (e.target.id === 'tool-port-input') T.portInput = e.target.value;
    if (e.target.id === 'tool-mod-mc') T.mc = e.target.value;
  });
  sec.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.target.id === 'tool-mod-q' || e.target.id === 'tool-port-input')) {
      e.preventDefault();
      if (e.target.id === 'tool-mod-q') doSearch();
      else doPortCheck();
    }
  });
  sec.addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-tool-act]');
    if (!btn || btn.disabled) return;
    const act = btn.getAttribute('data-tool-act');
    if (act === 'clean-now') {
      T.cleaning = true; renderTools(true);
      try {
        const r = await apiPost('/api/memory/clean', {});
        T.manualClean = r;
        try { const { refreshCore } = await import('./12-boot.js'); await refreshCore(); } catch (e) {}
        if (r.ok) toast(`内存清理完成：收紧 ${r.trimmed ?? '—'} 个进程工作集，释放约 ${r.freed_mb ?? '—'} MB，可用内存 ${r.after_avail_gb ?? '—'} GB`, 'ok', 4200);
        else toast(`本次未释放内存（${r.error || r.note || '没有可收紧的工作集或权限不足'}）；不会把未成功清理报成成功`, 'warn', 4800);
      } catch (err) {
        toast('内存清理失败：' + (err.message || ''), 'error');
      } finally {
        T.cleaning = false; T.structSig = ''; renderTools(true);
      }
    } else if (act === 'port-check') {
      doPortCheck();
    } else if (act === 'mod-search') {
      doSearch();
    } else if (act === 'quick-query') {
      T.q = btn.getAttribute('data-q') || '';
      const qInput = document.getElementById('tool-mod-q');
      if (qInput) qInput.value = T.q;
      doSearch();
    } else if (act === 'mod-versions') {
      const pid = btn.getAttribute('data-pid');
      if (T.openPid === pid) { T.openPid = ''; renderTools(true); return; }
      T.openPid = pid;
      renderTools(true);
      if (!T.versions[pid]) {
        T.versionsLoading[pid] = true; renderTools(true);
        try {
          const r = await apiPost('/api/mods/versions', { project_id: pid, mc: T.mc, loader: T.loader });
          if (r && r.ok === false) { toast(r.error || '查询版本失败', 'error', 4200); T.versions[pid] = []; }
          else T.versions[pid] = (r && r.versions) || [];
        } catch (err) {
          T.versions[pid] = [];
          toast('查询版本失败：' + (err.message || ''), 'error', 4200);
        } finally {
          T.versionsLoading[pid] = false; T.structSig = ''; renderTools(true);
        }
      }
    } else if (act === 'mod-install') {
      const pid = btn.getAttribute('data-pid');
      const vid = btn.getAttribute('data-vid');
      const v = ((T.versions[pid] || []).find((x) => x.id === vid)) || { name: vid, file: { filename: '' } };
      const tInst = instList().find((x) => x.id === T.targetInst) || {};
      const { askConfirm } = await import('./08-dialogs.js');
      const ok = await askConfirm({
        title: '下载模组到服务端 mods？',
        message: `将把「${v.name}」下载到实例「${tInst.name || T.targetInst}」的 mods 目录（${(v.file && v.file.filename) || '模组 jar'}）。\n下载自动启用多线程分段（服务端支持时）与 SHA512 校验，绝不覆盖同名文件；目标实例正在运行时会被拒绝。\n注意：朋友客户端通常也需要安装相同模组（纯性能类除外），下载后需重启服务器生效。`,
        okText: '确认下载',
        cancelText: '取消',
        tone: 'primary',
      });
      if (!ok) return;
      try {
        const r = await apiPost('/api/mods/install', { version_id: vid, instance_id: T.targetInst });
        if (r && r.ok === false) throw new Error(r.error || '启动下载失败');
        toast('已开始下载模组，进度见下方任务列表', 'ok');
        pollJobs();
      } catch (err) {
        toast('无法开始下载：' + (err.message || ''), 'error', 4600);
      }
    }
  });
}

async function doSearch() {
  T.q = document.getElementById('tool-mod-q')?.value || T.q;
  T.mc = (document.getElementById('tool-mod-mc')?.value || T.mc).trim();
  T.loader = document.getElementById('tool-mod-loader')?.value || T.loader;
  T.targetInst = document.getElementById('tool-target-inst')?.value || T.targetInst;
  if (!T.q.trim()) { toast('请输入想搜索的模组名称，如 lithium', 'warn'); return; }
  T.searching = true; T.searchErr = ''; renderTools(true);
  try {
    const r = await apiPost('/api/mods/search', { q: T.q, mc: T.mc, loader: T.loader, limit: 10 });
    if (r && r.ok === false) { T.results = null; T.searchErr = r.error || '搜索失败'; }
    else {
      T.results = (r && r.results) || [];
      T.searchMeta = `按 MC ${r.mc_version || '不限'} · 加载器 ${r.loader || '不限'} 筛选，共 ${r.total_hits ?? T.results.length} 个匹配项目（显示前 ${T.results.length} 个）`;
    }
  } catch (err) {
    T.searchErr = '请求失败：' + (err.message || '');
  } finally {
    T.searching = false; T.structSig = ''; renderTools(true);
  }
}

async function doPortCheck() {
  T.portInput = document.getElementById('tool-port-input')?.value || T.portInput;
  T.portErr = ''; T.portRes = null;
  try {
    const r = await apiPost('/api/tools/port-check', { port: T.portInput });
    if (r && r.ok === false) T.portErr = r.error || '端口参数错误';
    else T.portRes = r;
  } catch (err) {
    T.portErr = '检测失败：' + (err.message || '');
  }
  T.structSig = ''; renderTools(true);
}
