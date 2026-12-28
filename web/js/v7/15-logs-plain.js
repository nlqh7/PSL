import { S, apiGet, esc, toast } from './01-core-state.js';
import { navTo } from './05-chrome-nav.js';
import { softEnter } from './22-smooth-folds.js';

/* ---------------- 日志双入口：状态与报错（中文诊断） / 完整日志（原版控制台） ---------------- */
const JAVA_CLASS_VER = { 52: 'Java 8', 55: 'Java 11', 60: 'Java 16', 61: 'Java 17', 65: 'Java 21', 67: 'Java 23', 69: 'Java 25' };

const ERROR_RULES = [
  { re: /UnsupportedClassVersionError|class file version \d+/, title: 'Java 版本不对',
    plain: '当前运行的 Java 太旧或版本不对，跑不动这个服务端。',
    explain(raw) {
      const m = String(raw || '').match(/class file version (\d+)(?:\.\d+)?/);
      if (m) {
        const need = JAVA_CLASS_VER[Number(m[1])] || `class 版本 ${m[1]}`;
        return `这个服务端需要 ${need} 才能运行（class file version ${m[1]}），当前启动用的 Java 版本偏低。去「环境设置」把 Java 路径改成 Java 21（MC 1.20.5+ / NeoForge 1.21.1 通常都需要 Java 21）。`;
      }
      return '当前运行的 Java 太旧或版本不对，跑不动这个服务端。MC 1.21.1 / NeoForge 通常需要 Java 21，去「环境设置」核对 Java 路径。';
    },
    act: { label: '去环境设置改 Java', kind: 'env' } },
  { re: /OutOfMemoryError|Java heap space|GC overhead limit/, title: '内存不够（崩溃类型：OutOfMemoryError）',
    plain: '服务端运行需要的内存超过了分配上限（或本机剩余可用内存太少）。',
    act: { label: '回概览调内存', kind: 'overview' } },
  { re: /FAILED TO BIND TO PORT|Address already in use|BindException|Perhaps a server is already running/, title: '端口被占用（开服后立刻退出常见原因）',
    plain: '服务端要监听的端口正被其它进程占用，最常见是上次开服的 Java 没完全退出。',
    explain(raw, port) {
      const m = String(raw || '').match(/(?:\D|^)(\d{4,5})(?!\d)/);
      const p = (port || (m && m[1])) || '';
      return `${p ? `端口 ${p}` : '服务端端口'} 已被占用。可用「工具箱 → 端口检测」查是谁占用了它，或换一个端口后再启动。`;
    },
    act: { label: '去工具箱查端口', kind: 'tools' } },
  { re: /You need to agree to the EULA/i, title: '还没同意 Mojang EULA',
    plain: 'Mojang 规定首次启动前必须同意 EULA 协议，软件不会替你自动勾同意。',
    act: { label: '回概览同意 EULA', kind: 'overview' } },
  { re: /SessionLock|already locked|session\.lock/i, title: '存档正被另一个进程锁定',
    plain: '世界存档文件被占用，通常是上一次的 Java 服务端进程还没退出。',
    act: { label: '去工具箱排查残留进程', kind: 'tools' } },
  { re: /Missing or unsupported mandatory dependencies|Mod ID\s+'[^']+'.*requires|ModLoadingException.*(?:missing|requires)/i, title: '缺少前置模组或前置版本不对',
    plain: '有模组要求的依赖没装，或已装的版本号不在它要求的范围内。',
    explain(raw) {
      const ids = [];
      const re = /(?:Mod ID\s+'([^']+)'|Missing or unsupported mandatory dependencies[^'\n]*|Dependency\s+'?([a-z0-9_.-]{2,50})'?|required mod\s+'?([a-z0-9_.-]{2,50})'?)/gi;
      let m;
      while ((m = re.exec(String(raw || ''))) && ids.length < 5) {
        const id = (m[1] || m[2] || m[3] || '').trim();
        if (id && !ids.includes(id)) ids.push(id);
      }
      if (ids.length) return `日志点名缺少或版本不符的模组 ID：${ids.join('、')}。去模组页「下载模组」搜英文名补上对应版本，或检查现有模组版本。`;
      return '有模组要求的前置没装或版本不对。点开下方「原始日志行」找 Mod ID / requires 字样，再去模组页下载补装。';
    },
    act: { label: '去模组页补模组', kind: 'mods' } },
  { re: /Invalid dist DEDICATED_SERVER|Attempted to load class .*client|Only supported on client/i, title: '把只能装在玩家电脑的模组装进了服务端',
    plain: '光影、小地图或渲染优化类模组在服务端加载会直接报错（服务端没有画面渲染层）。',
    act: { label: '去模组页核对并禁用', kind: 'mods' } },
  { re: /Incompatible mods found|ModLoadingException/, title: '模组之间冲突或加载出错（ModLoadingException）',
    plain: '某些模组版本互相不兼容，或模组自身在加载阶段抛了异常。',
    explain(raw) {
      const jars = String(raw || '').match(/[A-Za-z0-9_.+-]{3,80}\.jar/g) || [];
      const uniq = [...new Set(jars)].slice(0, 4);
      return uniq.length ? `报错行直接涉及这些模组文件：${uniq.join('、')}。去模组页查看它们的版本与依赖说明。` : '模组之间版本不兼容或加载出错；展开下方原始行看是哪个 mod id 抛错，再去模组页处理。';
    },
    act: { label: '去模组页排查', kind: 'mods' } },
  { re: /Watchdog|ServerHangWatchdog|SingleServerInstance|Ticking entity|Server thread.*(?:timed out|stalled)/i, title: '服务器卡死或单刻耗时过长（Watchdog）',
    plain: '服务端处理游戏逻辑卡了太久，被看门狗（Watchdog）强制判定死机并崩溃。',
    act: { label: '看完整日志找具体模组', kind: 'raw' } },
];

let mode = 'plain'; // 默认先看懂版；用户一键可切详细日志
let lastLines = [];
let lastMeta = null;
let lastSummaryText = '';
let lastFetchAt = 0;
let inflight = null;

export function getLogViewMode() { return mode; }

export function setLogViewMode(m) {
  mode = m === 'raw' ? 'raw' : 'plain';
  syncLogDigestView(true);
}

export function openLogsMode(m) {
  setLogViewMode(m);
  navTo('logs');
  syncLogDigestView(true);
}

export function ensureLogPlainUI() {
  const sec = document.getElementById('view-logs');
  if (!sec || document.getElementById('v7-log-plain-root')) return;
  const root = document.createElement('div');
  root.id = 'v7-log-plain-root';
  root.className = 'v7-log-plain-root';
  root.innerHTML = `
    <div class="v7-logmode-bar">
      <div class="v7-logmode-tabs" role="tablist" aria-label="日志查看方式">
        <button type="button" class="v7-logmode-tab is-active" data-log-mode-btn="plain" role="tab" aria-selected="true">状态与报错</button>
        <button type="button" class="v7-logmode-tab" data-log-mode-btn="raw" role="tab" aria-selected="false">完整日志</button>
      </div>
      <div class="v7-logmode-tools">
        <button type="button" class="gf-btn gf-btn--ghost gf-btn--sm" id="v7-log-digest-copy">复制诊断摘要</button>
        <button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" id="v7-log-digest-refresh">刷新</button>
      </div>
    </div>
    <div id="v7-log-digest" class="v7-log-digest" aria-live="polite"></div>`;
  sec.insertBefore(root, sec.firstChild);
  // 兼容通过 GearForge.switchView('logs') 直接切页的情况，确保页签与控制台显隐同步
  try {
    if (window.GearForge && typeof window.GearForge.switchView === 'function' && !window.GearForge.__v7LogsWrapped) {
      const origSwitch = window.GearForge.switchView.bind(window.GearForge);
      window.GearForge.switchView = function (view, ...rest) {
        const r = origSwitch(view, ...rest);
        if (view === 'logs') setTimeout(() => syncLogDigestView(false), 0);
        return r;
      };
      window.GearForge.__v7LogsWrapped = true;
    }
  } catch (e) {}
  root.addEventListener('click', async (e) => {
    const tab = e.target.closest('[data-log-mode-btn]');
    if (tab) {
      setLogViewMode(tab.getAttribute('data-log-mode-btn'));
      return;
    }
    if (e.target.closest('#v7-log-digest-refresh')) {
      if (mode === 'plain') { await refreshLogDigest(true); toast('已刷新日志状态与报错分析', 'ok', 1800); }
      else if (window.GearForge && window.GearForge.refreshAll) window.GearForge.refreshAll(false);
      return;
    }
    if (e.target.closest('#v7-log-digest-copy')) {
      const text = mode === 'plain' ? lastSummaryText : lastLines.join('\n');
      try {
        await navigator.clipboard.writeText(text || '（暂无日志）');
        toast(mode === 'plain' ? '已复制诊断摘要（可直接发给别人看）' : '已复制当前读取的完整日志', 'ok');
      } catch (err) {
        toast('复制失败，请手动选中复制', 'warn');
      }
      return;
    }
    const act = e.target.closest('[data-digest-act]');
    if (act) {
      const k = act.getAttribute('data-digest-act');
      if (k === 'raw') { setLogViewMode('raw'); return; }
      if (k === 'env') { window.dispatchEvent(new CustomEvent('mcsc:open-env', { detail: act })); return; }
      if (k === 'tools') { window.dispatchEvent(new CustomEvent('mcsc:open-tools')); return; }
      navTo(k);
    }
  });
}

export function syncLogDigestView(force = false) {
  ensureLogPlainUI();
  const sec = document.getElementById('view-logs');
  if (!sec) return;
  const consoleBox = sec.querySelector(':scope > .gf-console');
  const digest = document.getElementById('v7-log-digest');
  const copyBtn = document.getElementById('v7-log-digest-copy');
  sec.querySelectorAll('[data-log-mode-btn]').forEach((b) => {
    const on = b.getAttribute('data-log-mode-btn') === mode;
    b.classList.toggle('is-active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const switched = sec.dataset.logModeApplied !== mode;
  sec.dataset.logModeApplied = mode;
  if (consoleBox) consoleBox.style.display = mode === 'plain' ? 'none' : '';
  if (digest) digest.hidden = mode !== 'plain';
  if (switched) softEnter(mode === 'plain' ? digest : consoleBox, { y: -3, duration: 160 });
  if (copyBtn) copyBtn.textContent = mode === 'plain' ? '复制诊断摘要' : '复制日志';
  if (S.view === 'logs' && mode === 'plain') refreshLogDigest(force);
}

export function maybeAutoRefreshLogDigest() {
  if (S.view !== 'logs' || mode !== 'plain') return;
  if (Date.now() - lastFetchAt > 3500) refreshLogDigest(false);
}

async function refreshLogDigest(force) {
  if (inflight && !force) return;
  lastFetchAt = Date.now();
  if (inflight) return inflight;
  inflight = (async () => {
    try {
      const d = await apiGet('/api/logs?lines=800');
      lastLines = Array.isArray(d && d.lines) ? d.lines.map(String) : [];
      lastMeta = (d && d.meta && typeof d.meta === 'object') ? d.meta : null;
    } catch (e) {
      lastLines = [];
      lastMeta = null;
    }
    renderDigest();
  })().finally(() => { inflight = null; });
  return inflight;
}

function cleanLogLine(l) {
  let s = String(l || '').trim();
  s = s.replace(/^\s*\[?\[?[^\]]*\d{2}:\d{2}:\d{2}(?:\.\d+)?\]\s*/, '');
  s = s.replace(/^\s*\[[^\]]*\/[A-Z]+\]\s*/, '');
  s = s.replace(/^\s*\[[^\]]{1,100}\]\s*:\s*/, '');
  return s.replace(/\s+/g, ' ').trim();
}

function shortTime(l) {
  const m = String(l).match(/(\d{2}:\d{2}:\d{2})/);
  return m ? m[1] : '--:--:--';
}

export function buildLogDigest(lines, st, meta = null) {
  const arr = lines.slice(-800);
  const rulesHit = [];
  const hitRaw = {};
  let lastRuleIdx = -1;
  for (const r of ERROR_RULES) {
    for (let i = arr.length - 1; i >= 0; i--) {
      if (r.re.test(arr[i])) {
        if (!rulesHit.includes(r)) { rulesHit.push(r); hitRaw[r.title] = arr[i].trim(); }
        lastRuleIdx = Math.max(lastRuleIdx, i);
        break;
      }
    }
  }
  const recent = arr.slice(-180);
  const recentErrors = recent.filter((l) => /\b(ERROR|FATAL)\b|Exception:/i.test(l));
  const doneMatches = [];
  for (const l of arr) {
    const m = l.match(/Done \(([\d.]+)s\)!/);
    if (m) doneMatches.push({ time: shortTime(l), sec: m[1] });
  }
  const lastDone = doneMatches[doneMatches.length - 1] || null;
  const joins = []; const leaves = [];
  for (const l of recent) {
    const j = l.match(/([A-Za-z0-9_]{2,16}) joined the game/);
    const q = l.match(/([A-Za-z0-9_]{2,16}) left the game/);
    if (j) joins.push(j[1]);
    if (q) leaves.push(q[1]);
  }

  const diag = meta && meta.diag ? meta.diag : null;
  const status = (st && st.status) || '';
  const port = (st && (st.port || (st.props && st.props['server-port']))) || '';
  let tone = 'neutral', headline = '服务器当前状态', summary = '';

  // 客观关服事实：优先后端 meta，兜底本地行扫描
  let lastStopIdx = -1, saveAfterStop = false;
  for (let i = 0; i < arr.length; i++) {
    if (/Stopping the server|Stopping server/i.test(arr[i])) lastStopIdx = i;
  }
  if (lastStopIdx >= 0) {
    saveAfterStop = arr.slice(lastStopIdx).some((l) => /Saving worlds|Saved the world|Saved the game|All dimensions are saved/i.test(l));
  }
  const localClean = lastStopIdx >= 0 && saveAfterStop && !arr.slice(lastStopIdx).some((l) => /\bFATAL\b|OutOfMemoryError|Exception in thread/i.test(l));
  const cleanStop = (meta && typeof meta.clean_stop === 'boolean') ? meta.clean_stop : localClean;
  const fatalRun = (meta && typeof meta.fatal_run === 'boolean')
    ? meta.fatal_run
    : (lastRuleIdx >= 0 && (lastStopIdx < 0 || lastRuleIdx > lastStopIdx) && !cleanStop);

  if (status === 'running') {
    tone = 'ok'; headline = '服务器正在运行，玩家可以进服';
    summary = lastDone
      ? `最近一次在 ${lastDone.time} 启动完成（用时 ${lastDone.sec} 秒）${port ? `，监听端口 ${port}` : ''}。`
      : `服务端进程正在运行${port ? `，端口 ${port}` : ''}。`;
  } else if (status === 'starting') {
    tone = 'info'; headline = '服务器正在启动，还在加载中';
    summary = '正在加载模组和准备世界存档；出现「服务器启动完成」后朋友才能进服。';
  } else if (status === 'stopping') {
    tone = 'info'; headline = '服务器正在保存世界并关闭';
    summary = '正在把世界和玩家背包数据写回硬盘，请等它正常退完。';
  } else if (cleanStop) {
    // 正常保存关服：安静显示，不拿运行中非致命 ERROR 吓用户
    tone = 'neutral'; headline = '服务器已停止 · 上次正常关服';
    summary = lastDone
      ? `上次在 ${lastDone.time} 启动完成（用时 ${lastDone.sec} 秒），关服时已正常保存世界并退出，未发现导致退出的报错。`
      : '日志末尾记录了世界保存与服务端停止流程，属于正常关服，未发现导致退出的报错。';
  } else if (fatalRun || (diag && rulesHit.length)) {
    tone = 'danger';
    const first = rulesHit[0] || null;
    headline = first ? `上次运行报错：${first.title}` : `上次运行异常：${(diag && diag.title) || '异常退出'}`;
    summary = first
      ? `${first.explain ? first.explain(hitRaw[first.title], port) : first.plain} 当前服务器处于停止状态。`
      : `${(diag && diag.summary) || '服务端日志末尾出现了异常退出记录，展开下方证据行或切「完整日志」查看详情。'} 当前服务器处于停止状态。`;
  } else if (arr.length) {
    // 无明确报错证据（如手动关了服务端窗口 / 外部启动后被终止）：中性说明，不假报成功也不虚报故障
    tone = 'neutral'; headline = '服务器当前已停止';
    const lt = (meta && meta.last_time) || shortTime(arr[arr.length - 1]);
    summary = `最近一次日志在启动加载阶段结束（最后记录 ${lt}），没有捕获到明确的崩溃或配置报错，一般是手动关掉了服务端窗口或外部停止了进程。下次从这里点「启动服务器」若发生真实报错，这里会自动给出具体原因和处理办法。`;
  } else {
    summary = '还没读到服务端日志。先在启动页点「启动服务器」开一次服，这里就会显示运行状态和报错原因。';
  }

  const noiseRe = /C2ME|Storage thread|ThreadedAnvilChunkStorage|Storage io|chunk system|worker thread|Loaded \d+ advancements|Found library file|Found mod file|jarjar|locator:|Loading coremod|Compatibility level set|Loading properties/i;
  const items = [];
  const push = (l, text, kind) => { items.push({ time: shortTime(l), text, kind: kind || 'info', raw: l }); };

  const interestingRe = /Done \(|Starting minecraft server|Starting Minecraft server on|Launching target|Preparing level|Preparing start|Preparing spawn area|joined the game|left the game|Stopping the server|Stopping server|Saved the world|\b(ERROR|FATAL)\b|Exception:|You need to agree to the EULA/i;
  const picks = [];
  for (let i = 0; i < arr.length; i++) {
    const l = arr[i];
    if (noiseRe.test(l)) continue;
    if (interestingRe.test(l)) picks.push(l);
  }
  // 关键里程碑太少时，只用最后几条可读的非装载噪音行兜底
  if (picks.length < 3) {
    for (let i = arr.length - 1; i >= 0 && picks.length < 3; i--) {
      const l = arr[i];
      if (!noiseRe.test(l) && !/\.jar\b|locator|fml|forge/i.test(l) && /\d{2}:\d{2}:\d{2}/.test(l) && !picks.includes(l)) picks.unshift(l);
    }
  }
  for (const l of picks.slice(-14)) {
    let text = null, kind = 'info';
    let m;
    if ((m = l.match(/Done \(([\d.]+)s\)!/))) { text = `启动完成！用时 ${m[1]} 秒，玩家现在可以连进来`; kind = 'ok'; }
    else if ((m = l.match(/Starting minecraft server version (.*)$/))) { text = `开始启动服务端（Minecraft ${m[1].trim().replace(/["']/g, '').slice(0, 40)}）`; }
    else if ((m = l.match(/Starting Minecraft server on (.+)$/))) { text = `开始监听网络连接（${m[1].trim()}）`; }
    else if ((m = l.match(/JVM identified as (.*)$/))) { text = `当前运行的 Java 虚拟机：${m[1].trim()}`; }
    else if ((m = l.match(/ModLauncher .* java version ([\d.]+)/))) { text = `模组加载器启动（Java 版本 ${m[1]}）`; }
    else if ((m = l.match(/Launching target\s+'([^']+)'(?:\s+with arguments\s+\[([^\]]*)\])?/))) { text = `进入服务端主程序（${m[1]}${m[2] ? `，参数 ${m[2].trim()}` : ''}）`; }
    else if (/Launching target/.test(l)) text = '开始启动服务端主程序';
    else if ((m = l.match(/Preparing level ["']?([^"'\s]+)["']?/))) { text = `正在加载世界「${m[1]}」`; }
    else if (/Preparing (start|spawn area)/.test(l)) text = '正在准备出生点附近区块（开服前的正常步骤）';
    else if ((m = l.match(/([A-Za-z0-9_]{2,16}) joined the game/))) { text = `玩家 ${m[1]} 进服了`; kind = 'ok'; }
    else if ((m = l.match(/([A-Za-z0-9_]{2,16}) left the game/))) text = `玩家 ${m[1]} 退出了游戏`;
    else if (/Saved the world/.test(l)) text = '世界数据已保存到硬盘';
    else if (/Stopping the server|Stopping server/.test(l)) text = '服务端开始关闭并保存世界';
    else if (/You need to agree to the EULA/i.test(l)) { text = '报错：尚未同意 Mojang EULA，服务端拒绝启动'; kind = 'err'; }
    else if (/\b(ERROR|FATAL)\b|Exception:/.test(l)) {
      const rule = ERROR_RULES.find((r) => r.re.test(l));
      text = rule ? `报错：${rule.title}` : `报错：${cleanLogLine(l).slice(0, 130)}`;
      kind = 'err';
    } else text = cleanLogLine(l).slice(0, 120);
    if (text) push(l, text, kind);
  }

  const uniqJoins = [...new Set(joins)];
  const uniqLeaves = [...new Set(leaves)];
  const summaryLines = [
    `【服务器状态与报错】${headline}`,
    summary,
    port ? `端口：${port}` : '',
  ].filter(Boolean);
  if (rulesHit.length) {
    summaryLines.push('识别到的问题：', ...rulesHit.map((r) => `- ${r.title}：${r.explain ? r.explain(hitRaw[r.title], port) : r.plain}`));
  }
  if (items.length) summaryLines.push('最近关键事件：', ...items.slice(-8).map((it) => `${it.time} ${it.text}`));

  return { tone, headline, summary, lastDone, port, rulesHit, hitRaw, items,
           joins: uniqJoins, leaves: uniqLeaves, errors: recentErrors.length, summaryText: summaryLines.join('\n') };
}

function renderDigest() {
  const host = document.getElementById('v7-log-digest');
  if (!host) return;
  const d = buildLogDigest(lastLines, S.st || null, lastMeta);
  lastSummaryText = d.summaryText;
  const errCards = (d.tone === 'danger' || d.tone === 'warn') ? d.rulesHit.map((r) => `
    <div class="v7-digest-issue">
      <div class="v7-digest-issue-head"><b>${esc(r.title)}</b></div>
      <p>${esc(r.explain ? r.explain(d.hitRaw[r.title], d.port) : r.plain)}</p>
      <details class="v7-digest-ev"><summary>查看触发它的原始日志行</summary><pre class="v7-logbox">${esc(d.hitRaw[r.title] || '')}</pre></details>
      <div class="v7-action-row" style="margin-top:8px">
        <button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" data-digest-act="${esc(r.act.kind)}">${esc(r.act.label)}</button>
        <button type="button" class="gf-btn gf-btn--ghost gf-btn--sm" data-digest-act="raw">在完整日志里看前后上下文</button>
      </div>
    </div>`).join('') : '';

  const timeline = d.items.length ? d.items.slice().reverse().map((it) => `
    <div class="v7-tl-row" data-kind="${esc(it.kind)}">
      <span class="v7-tl-time">${esc(it.time)}</span>
      <span class="v7-tl-dot" aria-hidden="true"></span>
      <div class="v7-tl-body"><div>${esc(it.text)}</div>${it.kind === 'err' ? `<div class="v7-tl-raw">${esc(it.raw.slice(0, 180))}</div>` : ''}</div>
    </div>`).join('') : `<div class="v7-logbox-empty">${lastLines.length ? '当前日志片段主要是模组装载记录，没有玩家进出、启动完成或报错事件；要看完整原始输出可切「完整日志」。' : '还没有可整理的服务日志；启动一次服务器后，这里会按时间列出「启动完成 / 玩家进出 / 保存关服 / 报错」等事件。'}</div>`;

  const facts = [];
  if (d.port) facts.push(`端口 ${d.port}`);
  if (d.lastDone) facts.push(`最近启动完成：${d.lastDone.time}（用时 ${d.lastDone.sec} 秒）`);
  if (d.joins.length || d.leaves.length) facts.push(`最近玩家动态：${d.joins.length ? `进入 ${d.joins.length} 人（${d.joins.join('、')}）` : ''}${d.joins.length && d.leaves.length ? '，' : ''}${d.leaves.length ? `离开 ${d.leaves.length} 人` : ''}`);
  if (d.tone === 'danger' || d.tone === 'warn') facts.push(`近期 ERROR/FATAL 行：${d.errors}`);

  host.innerHTML = `
    <div class="v7-digest-hero" data-tone="${esc(d.tone)}">
      <div class="v7-digest-head">
        <h3>${esc(d.headline)}</h3>
      </div>
      <p>${esc(d.summary)}</p>
      ${facts.length ? `<div class="v7-digest-facts">${facts.map((f) => `<span>${esc(f)}</span>`).join('')}</div>` : ''}
    </div>
    ${errCards ? `<div class="v7-digest-section"><div class="v7-digest-section-title">具体问题和处理办法（${d.rulesHit.length}）</div><div class="v7-digest-issue-list">${errCards}</div></div>` : ''}
    <div class="v7-digest-section">
      <div class="v7-digest-section-head">
        <div class="v7-digest-section-title">最近关键事件（中文时间线）</div>
        <p class="v7-digest-section-desc">只看启动、进出、存档与报错；原始输出切「完整日志」。</p>
      </div>
      <div class="v7-timeline">${timeline}</div>
    </div>`;
}
