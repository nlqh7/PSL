// v7 整合包一键分享/入服前端（26-pack-join.js）
// 职责边界：
// - 房主侧：隧道运行且有公网地址时，在隧道卡下方显示一条克制的「复制分享地址」横条（#vpj-host-strip）。
// - 朋友侧：在「加好友」输入框粘贴房主地址时静默识别名片；识别到整合包则展开 #vpj-fold 预览卡，
//   点大按钮或按回车即可「补齐并自动进服」（普通口令/普通地址完全不改变原有加好友逻辑，不弹窗不报错）。
// 性能与交互红线：所有节点常驻复用，绝不 innerHTML 重绘；文案一律 textContent（防远端内容注入）；
// 折叠只走 animateFold（不手写 inert 时序），隐藏态不做高度测量；进度条只改 transform/width。
import { apiGet, apiPost, toast } from './01-core-state.js';
import { animateFold, animateFoldResize } from './22-smooth-folds.js';
import { openAccountDialog } from './24-account-login.js';

const el = (id) => document.getElementById(id);

const PJ = {
  bound: false,
  open: false,
  wantOpenWhenVisible: false,
  mode: 'preview',              // preview | progress | result
  preview: null,
  previewText: '',
  previewToken: 0,
  previewAt: 0,
  previewTimer: null,
  job: null,
  jobTimer: null,
  jobPollBusy: false,
  lastLaunchArg: true,
  resultAction: 'close',        // close | retry-launch | retry-sync | relaunch
  hostAt: 0,
  hostBuilt: false,
  hostInflight: false,
  hostCopyTimer: null,
  lastBarW: -1,
  lastPctTxt: '',
  lastDetailTxt: '',
};

function onInvitePage() {
  const v = el('view-invite');
  return !!(v && v.classList.contains('is-active')) && !document.hidden;
}

function fmtMB(n) {
  const b = Math.max(0, Number(n) || 0);
  if (b < 1024 * 1024) return (b / 1024).toFixed(0) + ' KB';
  return (b / (1024 * 1024)).toFixed(b >= 100 * 1024 * 1024 ? 0 : 1) + ' MB';
}

function setText(id, s) {
  const n = el(id);
  if (n && n.textContent !== s) n.textContent = s;
}

function setOpen(open) {
  const fold = el('vpj-fold');
  if (!fold) return;
  PJ.open = !!open;
  if (!open) {
    // 用户主动收起面板后，已结束任务的轮询定时器立即停掉，绝不后台继续改视图
    if (PJ.jobTimer && (!PJ.job || !PJ.job.running)) {
      clearInterval(PJ.jobTimer);
      PJ.jobTimer = null;
      PJ.jobPollMs = 0;
    }
    animateFold(fold, false);
  } else if (onInvitePage()) {
    PJ.wantOpenWhenVisible = false;
    animateFold(fold, true);
  } else {
    PJ.wantOpenWhenVisible = true;
  }
  syncAddSubmitLabel();
}

function syncFoldHeight() {
  const fold = el('vpj-fold');
  if (!fold || !PJ.open || !onInvitePage()) return;
  // 内容区切换时平滑过渡高度（force 保证从当前高度起算）
  animateFold(fold, true, { force: true });
}

function syncAddSubmitLabel() {
  const btn = el('vfr-btn-do-add');
  if (!btn) return;
  const shouldOnlyFriend = PJ.open && PJ.mode === 'preview' && !!PJ.preview;
  const want = shouldOnlyFriend ? '仅加好友' : '添加';
  if (btn.textContent !== want) btn.textContent = want;
}

// ---------------------------------------------------------------------------
// 预览渲染
// ---------------------------------------------------------------------------

function setMode(mode) {
  PJ.mode = mode;
  const p = el('vpj-view-preview');
  const g = el('vpj-view-progress');
  const r = el('vpj-view-result');
  if (p) p.hidden = mode !== 'preview';
  if (g) g.hidden = mode !== 'progress';
  if (r) r.hidden = mode !== 'result';
  syncAddSubmitLabel();
  syncFoldHeight();
}

function renderPreview(p) {
  if (!p) return;
  const lc = p.local || {};
  const st = p.stats || {};
  const mcTotal = Number(st.mods_total ?? st.public_cdn ?? 0) || 0;
  setText('vpj-name', p.name || '个人服务器');
  setText('vpj-meta', `MC ${p.mc || ''} · ${p.loader || ''}`.trim());

  const pubN = Number(st.public_cdn || 0);
  const hostN = Number(st.host_only || 0);
  const ovN = Number(p.overrides_count || 0);
  setText('vpj-stats', `${mcTotal} 个模组（${pubN} 个公网源下载${hostN ? `，${hostN} 个房主直传` : ''}） · ${ovN} 个客户端配置文件`);

  const statusEl = el('vpj-status');
  if (statusEl) statusEl.classList.toggle('is-ok', !!lc.all_ready);
  if (lc.all_ready) {
    setText('vpj-status', '✓ 本机已具备这套整合包与全部模组，可直接进服');
  } else {
    const parts = [];
    if (Number(lc.need_mods || 0) > 0) {
      parts.push(`已有 ${lc.have_mods || 0}/${mcTotal} 个模组，需补 ${lc.need_mods} 个（约 ${fmtMB(lc.need_bytes)}）`);
    } else if (mcTotal > 0) {
      parts.push(`${mcTotal} 个模组已齐`);
    }
    if (!lc.runtime_ready) parts.push('首次需安装游戏核心与 ' + (p.loader || '加载器') + ' 客户端（自动下载）');
    if (lc.java_ready === false && lc.java_label) parts.push('本机缺少匹配的 ' + lc.java_label + '，将自动下载（无需手动安装）');
    if (lc.overrides_needed) parts.push('将同步房主配置');
    setText('vpj-status', parts.join(' · '));
  }

  const acc = p.account || {};
  setText('vpj-acc', acc.found ? `启动账号：${acc.label}` : '提示：尚未登录游戏账号，补齐后会提示登录（也可先点「登录游戏账号」）');
  const loginBtn = el('vpj-btn-login-preview');
  if (loginBtn) loginBtn.hidden = !!acc.found;

  const mainBtn = el('vpj-btn-main');
  if (mainBtn) {
    mainBtn.textContent = lc.all_ready ? '启动并进服' : '一键补齐并进服';
    mainBtn.disabled = false;
  }
  const dlBtn = el('vpj-btn-dl');
  if (dlBtn) {
    dlBtn.textContent = lc.all_ready ? '重新启动' : '仅下载';
    dlBtn.hidden = lc.all_ready;
  }
}

function renderProgress(j) {
  if (!j) return;
  setText('vpj-prog-name', j.pack_name || (PJ.preview && PJ.preview.name) || '好友的整合包');
  const pct = Math.max(0, Math.min(100, Math.round(Number(j.percent) || 0)));
  setText('vpj-prog-pct', pct + '%');
  const bar = el('vpj-prog-fill');
  if (bar && PJ.lastBarW !== pct) {
    PJ.lastBarW = pct;
    bar.style.width = pct + '%';
  }
  const detail = String(j.detail || j.summary || '正在处理…');
  if (detail !== PJ.lastDetailTxt) {
    PJ.lastDetailTxt = detail;
    setText('vpj-prog-detail', detail);
  }
  const cancelBtn = el('vpj-btn-cancel');
  if (cancelBtn) {
    cancelBtn.disabled = !j.running;
    cancelBtn.textContent = j.cancel ? '正在取消…' : '取消';
  }
}

// 崩溃诊断块只在结论签名变化时原地重建一次（全部 textContent，绝不 innerHTML），轮询期间零 DOM 变更、零闪烁
function renderDiagBlock(diag, showDiag) {
  const box = el('vpj-res-diag');
  if (!box) return '';
  const active = !!(showDiag && diag && typeof diag.headline === 'string' && diag.headline.trim());
  const key = active ? JSON.stringify([
    diag.headline || '',
    Array.isArray(diag.items) ? diag.items.slice(0, 4) : [],
    Array.isArray(diag.mods) ? diag.mods.slice(0, 6) : [],
    Array.isArray(diag.deps) ? diag.deps.slice(0, 3) : [],
    diag.report_name || '',
  ]) : '';
  if (PJ.diagKey === key) return key;
  PJ.diagKey = key;
  if (!active) {
    box.hidden = true;
    box.replaceChildren();
    return key;
  }
  const frag = document.createDocumentFragment();
  const items = Array.isArray(diag.items) ? diag.items.slice(0, 4) : [];
  items.forEach((it) => {
    const s = String(it || '').trim();
    if (!s) return;
    const d = document.createElement('div');
    d.className = 'vpj-diag-item';
    d.textContent = s;
    frag.appendChild(d);
  });
  const mods = Array.isArray(diag.mods) ? diag.mods.map((m) => String(m || '').trim()).filter(Boolean).slice(0, 6) : [];
  if (mods.length) {
    const m = document.createElement('div');
    m.className = 'vpj-diag-mods';
    m.textContent = '模组线索：' + mods.join('、');
    frag.appendChild(m);
  }
  const deps = Array.isArray(diag.deps) ? diag.deps.map((x) => String(x || '').trim()).filter(Boolean).slice(0, 3) : [];
  if (deps.length) {
    const wrap = document.createElement('div');
    wrap.className = 'vpj-diag-deps';
    const head = document.createElement('div');
    head.className = 'vpj-diag-deps-title';
    head.textContent = '加载器依赖详情';
    wrap.appendChild(head);
    deps.forEach((dp) => {
      const row = document.createElement('div');
      row.className = 'vpj-diag-deps-row';
      row.textContent = dp;
      wrap.appendChild(row);
    });
    frag.appendChild(wrap);
  }
  if (diag.report_name) {
    const r = document.createElement('div');
    r.className = 'vpj-diag-report';
    r.textContent = '错误报告：crash-reports/' + String(diag.report_name);
    frag.appendChild(r);
  }
  box.replaceChildren(frag);
  box.hidden = false;
  return key;
}

function renderResult(j) {
  if (!j) return;
  const foldEl = el('vpj-fold');
  // FLIP：在任何 DOM 文本/显隐修改前记录当前折叠高度（仅在已展开可见时）
  const preFoldH = (foldEl && foldEl.dataset.foldOpen === '1' && !foldEl.inert) ? foldEl.getBoundingClientRect().height : null;
  const title = el('vpj-res-title');
  const loginRes = el('vpj-btn-login-res');
  const mainBtn = el('vpj-btn-res-main');
  const subBtn = el('vpj-btn-res-sub');
  const logBox = el('vpj-res-log');

  let tTxt = '', desc = '', mainLabel = '继续', act = 'close', isErr = false, showLogin = false, subLabel = '收起', showSub = true, diagToShow = null;
  if (j.launched) {
    if (j.game_running) {
      tTxt = '✓ 游戏已启动，正在自动进入服务器';
      desc = `${j.summary || ''} · 地址 ${j.server_addr || ''}（若未自动进服，多人游戏列表里也已添加该服务器）`;
      mainLabel = '知道了';
      act = 'close';
      subLabel = '保持开着';
      showSub = false;
    } else {
      const exitedOk = j.exit_code === 0 || j.exit_code === null;
      tTxt = exitedOk ? '游戏窗口已关闭' : `游戏进程已退出（退出码 ${j.exit_code}）`;
      const d = (j.diag && typeof j.diag === 'object' && j.diag.headline) ? j.diag : null;
      diagToShow = !exitedOk ? d : null;
      desc = exitedOk
        ? '需要再进服时点右侧「再次启动」即可（不用再下载）。'
        : (diagToShow ? `诊断结论：${diagToShow.headline}` : '游戏未能正常启动，可展开下方日志看原因后重试。');
      isErr = !exitedOk;
      mainLabel = '再次启动';
      act = 'relaunch';
      subLabel = '收起';
    }
  } else if (j.stage === 'done') {
    tTxt = '✓ 整合包已补齐';
    desc = (j.summary ? j.summary + ' · ' : '') + '现在可以启动游戏并进服了';
    mainLabel = '启动并进服';
    act = 'retry-launch';
    subLabel = '收起';
  } else if (j.stage === 'cancelled') {
    tTxt = '已取消，已下载的部分不会重下';
    desc = '下次点击会继续从断点补齐';
    mainLabel = j.launch_requested ? '继续补齐并进服' : '继续下载';
    act = j.launch_requested ? 'retry-launch' : 'retry-sync';
    subLabel = '收起';
  } else {
    isErr = true;
    tTxt = j.need_account ? '环境已准备好，只差登录游戏账号' : '这次没能完成';
    desc = j.error || j.detail || '未知错误（可重试）';
    mainLabel = j.need_account ? '登录后直接进服' : '重试';
    act = j.launch_requested ? 'retry-launch' : 'retry-sync';
    showLogin = !!j.need_account;
  }

  if (title) {
    if (title.textContent !== tTxt) title.textContent = tTxt;
    title.classList.toggle('is-err', !!isErr);
    title.classList.toggle('is-ok', !isErr && j.stage === 'done');
  }
  setText('vpj-res-desc', desc);
  const diagKey = renderDiagBlock(diagToShow, !!diagToShow);
  if (logBox) {
    const lg = j.log_tail || '';
    logBox.hidden = !lg;
    if (lg && logBox.textContent !== lg) logBox.textContent = lg;
  }
  if (mainBtn) { if (mainBtn.textContent !== mainLabel) mainBtn.textContent = mainLabel; mainBtn.disabled = false; }
  if (subBtn) { if (subBtn.hidden !== !showSub) subBtn.hidden = !showSub; if (subBtn.textContent !== subLabel) subBtn.textContent = subLabel; }
  if (loginRes && loginRes.hidden !== !showLogin) loginRes.hidden = !showLogin;
  PJ.resultAction = act;

  // 仅在已在结果页且可见内容签名变化时才平滑重算折叠高度（纯 height 插值，无透明度闪烁、无跳变），杜绝 3s 轮询抖动
  const resSig = JSON.stringify([tTxt, desc, mainLabel, subLabel, showSub, showLogin, isErr, diagKey, logBox ? (logBox.hidden ? '' : logBox.textContent) : '']);
  if (PJ.resSig !== resSig) {
    PJ.resSig = resSig;
    if (PJ.mode === 'result' && preFoldH !== null && foldEl) animateFoldResize(foldEl, preFoldH);
  }
}

// ---------------------------------------------------------------------------
// 轮询
// ---------------------------------------------------------------------------

function ensureJobPolling(ms = 800) {
  if (PJ.jobTimer) {
    clearInterval(PJ.jobTimer);
    PJ.jobTimer = null;
  }
  PJ.jobPollMs = ms;
  PJ.lastGameRunningFlag = !!(PJ.job && PJ.job.launched && PJ.job.game_running);
  const tick = async () => {
    if (PJ.jobPollBusy) return;
    PJ.jobPollBusy = true;
    try {
      const r = await apiPost('/api/pack-share/sync-status', {});
      const j = r && r.status;
      if (!j) return;
      const prevRunning = !!(PJ.job && PJ.job.running);
      PJ.job = j;
      if (j.running) {
        if (PJ.mode !== 'progress') {
          setMode('progress');
          setOpen(true);
        }
        renderProgress(j);
      } else {
        const wasMode = PJ.mode;
        const curGameRunning = !!(j.launched && j.game_running);
        const gameFlagChanged = PJ.lastGameRunningFlag !== curGameRunning;
        PJ.lastGameRunningFlag = curGameRunning;
        // 只在面板展开且（正在看结果页 / 刚从运行中同步转入完成 / 结果页内游戏开关状态变化）时更新结果卡；
        // 用户在预览输入态或已收起面板时，后台轮询绝不抢切视图、不弹窗。
        const shouldRenderResult = PJ.open && (wasMode === 'result' || prevRunning || (wasMode === 'progress' && gameFlagChanged));
        if (shouldRenderResult) {
          renderResult(j);
          if (wasMode !== 'result') setMode('result');
        }
        // 纯定时器周期切换，绝不在这里立即重入 tick（防递归）；仅当结果页展开且游戏在跑时 3s 保活查退出，其余结束态停表
        if (curGameRunning && PJ.open && PJ.mode === 'result') {
          if (PJ.jobTimer && PJ.jobPollMs !== 3000) {
            clearInterval(PJ.jobTimer);
            PJ.jobPollMs = 3000;
            PJ.jobTimer = setInterval(tick, 3000);
          }
        } else {
          if (PJ.jobTimer) { clearInterval(PJ.jobTimer); PJ.jobTimer = null; }
          PJ.jobPollMs = 0;
          refreshPreviewQuiet();
        }
      }
    } catch (_) {
      // 轮询单次失败静默，下个周期自愈
    } finally {
      PJ.jobPollBusy = false;
    }
  };
  tick();
  PJ.jobTimer = setInterval(tick, ms);
}

async function startJoin(launch) {
  const p = PJ.preview;
  const inp = el('vfr-add-input');
  const addrText = (inp && inp.value || '').trim() || PJ.previewText || (p && p.address) || '';
  if (!addrText) {
    toast('请先粘贴房主发给你的地址', 'warn');
    return;
  }
  PJ.lastLaunchArg = !!launch;
  try {
    const r = await apiPost('/api/pack-share/sync-start', {
      address: addrText, launch: !!launch, save_friend: true,
    });
    if (r && r.ok) {
      PJ.job = r.status || { running: true, percent: 1, detail: '已开始准备…' };
      setMode('progress');
      setOpen(true);
      renderProgress(PJ.job);
      ensureJobPolling(800);
    } else {
      toast((r && r.error) || '任务启动失败', 'warn');
    }
  } catch (e) {
    toast('启动任务失败：' + (e && e.message ? e.message : e), 'error');
  }
}

async function cancelJoin() {
  try {
    await apiPost('/api/pack-share/sync-cancel', {});
    const c = el('vpj-btn-cancel');
    if (c) { c.disabled = true; c.textContent = '正在取消…'; }
  } catch (_) {}
}

// ---------------------------------------------------------------------------
// 地址输入自动识别（防抖 + token 防旧响应覆盖 + 非分享地址静默收起）
// ---------------------------------------------------------------------------

function refreshPreviewQuiet() {
  const inp = el('vfr-add-input');
  const txt = (inp && inp.value || '').trim();
  if (!txt || !PJ.preview) return;
  const tok = ++PJ.previewToken;
  apiPost('/api/pack-share/preview', { address: txt, timeout: 5 }).then((r) => {
    if (tok !== PJ.previewToken || !r || !r.ok || !r.has_pack_share) return;
    PJ.preview = r;
    if (PJ.mode === 'preview') renderPreview(r);
  }).catch(() => {});
}

function schedulePreviewDelay(ms = 420) {
  if (PJ.previewTimer) clearTimeout(PJ.previewTimer);
  PJ.previewTimer = setTimeout(() => {
    PJ.previewTimer = null;
    const inp = el('vfr-add-input');
    const txt = (inp && inp.value || '').trim();
    if (txt.length < 4) {
      if (!PJ.job || !PJ.job.running) {
        PJ.preview = null;
        if (PJ.open) setOpen(false);
      }
      return;
    }
    // 正在跑任务时若用户改输入框，不打扰进度视图
    if (PJ.mode === 'progress' && PJ.job && PJ.job.running) return;
    runPreview(txt);
  }, ms);
}

async function runPreview(txt) {
  if (!txt) return;
  // 命中 20 秒内本地缓存：面板已展开在预览态才免请求；被收起过或停在结果态时立即用缓存重开（避免同一地址二次粘贴无反应）
  if (txt === PJ.previewText && PJ.preview && Date.now() - PJ.previewAt < 20000) {
    if (!(PJ.open && PJ.mode === 'preview')) {
      setMode('preview');
      renderPreview(PJ.preview);
      setOpen(true);
    }
    return;
  }
  const tok = ++PJ.previewToken;
  try {
    const r = await apiPost('/api/pack-share/preview', { address: txt, timeout: 5 });
    if (tok !== PJ.previewToken) return;
    // 用户若在请求期间又改了内容，结果作废
    const cur = (el('vfr-add-input') && el('vfr-add-input').value || '').trim();
    if (cur && cur !== txt) return;
    PJ.previewAt = Date.now();
    if (r && r.ok && r.has_pack_share) {
      PJ.preview = r;
      PJ.previewText = txt;
      if (PJ.mode === 'result' && PJ.job && PJ.job.running) return;
      setMode('preview');
      renderPreview(r);
      setOpen(true);
    } else {
      if (PJ.job && PJ.job.running) return;
      PJ.preview = null;
      PJ.previewText = txt;
      if (PJ.open) setOpen(false);
      else syncAddSubmitLabel();
    }
  } catch (_) {
    // 自动识别失败绝不弹错打扰普通加好友
  }
}

// ---------------------------------------------------------------------------
// 房主侧：隧道卡下方分享横条
// ---------------------------------------------------------------------------

function buildHostStripOnce(hs) {
  if (PJ.hostBuilt) return;
  PJ.hostBuilt = true;
  // 静态骨架（不含远端字符串，远端字符串一律 textContent 填入）
  hs.innerHTML = `
    <div class="vpj-host-bar">
      <div class="vpj-host-main">
        <div class="vpj-host-t1">
          <span class="vpj-dot"></span>
          <strong class="vpj-host-title">发这一个地址给朋友就行</strong>
          <span class="vpj-host-sub" id="vpj-host-pack"></span>
        </div>
        <div class="vpj-host-t2" id="vpj-host-detail"></div>
      </div>
      <div class="vpj-host-acts">
        <code class="vpj-host-addr" id="vpj-host-addr"></code>
        <button type="button" class="vfr-btn-sub" id="vpj-btn-host-copy">复制地址</button>
        <button type="button" class="vfr-btn-ghost-sm vpj-icon-btn" id="vpj-btn-host-refresh" title="刷新整合包名片（模组/配置改动后点这里）" aria-label="刷新整合包名片">
          <svg class="gf-icon" viewBox="0 0 24 24"><use href="#icon-refresh"></use></svg>
        </button>
      </div>
    </div>`;
}

async function pollHostInfo(forceRefresh = false) {
  if (PJ.hostInflight) return;
  PJ.hostInflight = true;
  try {
    let r;
    if (forceRefresh) {
      await apiPost('/api/pack-share/host-refresh', {});
      r = await apiGet('/api/pack-share/host-info');
    } else {
      r = await apiGet('/api/pack-share/host-info');
    }
    const hs = el('vpj-host-strip');
    if (!hs || !r) return;
    buildHostStripOnce(hs);
    const addr = String(r.public_address || '').trim();
    const show = !!(r.tunnel_running && addr);
    hs.hidden = !show;
    if (show) {
      setText('vpj-host-pack', `「${r.name || '个人服务器'}」· ${r.loader || ''}`);
      const st = r.stats || {};
      const detailParts = [
        `朋友粘贴这个地址后会自动识别整合包、补齐 ${st.mods_total || 0} 个模组并进服`,
        `${st.public_cdn || 0} 个走公网源${st.host_only ? ` + ${st.host_only} 个从你家直传` : ''}`,
      ];
      setText('vpj-host-detail', detailParts.join(' · '));
      setText('vpj-host-addr', addr);
      hs.dataset.addr = addr;
    }
  } catch (_) {
    // 静默轮询，绝不报错打断房主
  } finally {
    PJ.hostInflight = false;
  }
}

async function copyHostAddr(btn) {
  const hs = el('vpj-host-strip');
  const addr = (hs && hs.dataset.addr) || '';
  if (!addr) return;
  let ok = false;
  try {
    await navigator.clipboard.writeText(addr);
    ok = true;
  } catch (_) {
    try {
      const ta = document.createElement('textarea');
      ta.value = addr;
      ta.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
      document.body.appendChild(ta);
      ta.select();
      ok = document.execCommand('copy');
      ta.remove();
    } catch (__) {}
  }
  if (ok) {
    if (btn) btn.textContent = '已复制';
    toast('已复制公网地址！发给朋友，让 ta 在「加好友」里粘贴并回车即可自动进服', 'ok', 4200);
    if (PJ.hostCopyTimer) clearTimeout(PJ.hostCopyTimer);
    PJ.hostCopyTimer = setTimeout(() => { if (btn) btn.textContent = '复制地址'; }, 1800);
  } else {
    toast('复制失败，请手动选中地址复制', 'warn');
  }
}

// ---------------------------------------------------------------------------
// 入口
// ---------------------------------------------------------------------------

export function initPackJoin() {
  if (PJ.bound) return;
  const card = el('vfr-card');
  if (!card) return;
  PJ.bound = true;

  const inp = el('vfr-add-input');
  if (inp) {
    inp.addEventListener('input', () => schedulePreviewDelay(420));
    inp.addEventListener('paste', () => schedulePreviewDelay(90));
  }

  // 加好友输入框收起时（如点了「仅加好友」提交成功或手动收起），同步收起整合包预览，不留孤儿面板
  const addFold = el('vfr-add-fold');
  if (addFold && typeof MutationObserver === 'function') {
    const mo = new MutationObserver(() => {
      if (addFold.dataset.foldOpen === '0' && PJ.open && !(PJ.job && PJ.job.running)) {
        PJ.preview = null;
        PJ.previewText = '';
        setOpen(false);
      }
    });
    mo.observe(addFold, { attributes: true, attributeFilter: ['data-fold-open'] });
  }

  // 捕获阶段拦截回车：若识别到整合包预览则执行主按钮动作，否则放行给 25-friends.js 原加好友逻辑
  card.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.shiftKey) return;
    const t = e.target;
    if (!t || t.id !== 'vfr-add-input') return;
    if (PJ.open && PJ.mode === 'preview' && PJ.preview) {
      e.preventDefault();
      e.stopPropagation();
      startJoin(true);
    }
  }, true);

  // 卡片自己容器内监听按钮点击（不用 data-vfr-act，避免与 25-friends.js 委托交叉）
  const fold = el('vpj-fold');
  if (fold) {
    fold.addEventListener('click', (e) => {
      const t = e.target;
      if (!t || !t.closest) return;
      e.stopPropagation();
      if (t.closest('#vpj-btn-main')) { startJoin(true); return; }
      if (t.closest('#vpj-btn-dl')) {
        // 「仅下载」语义恒为只同步不拉起游戏（all_ready 时该按钮本身隐藏）
        startJoin(false);
        return;
      }
      if (t.closest('#vpj-btn-login-preview') || t.closest('#vpj-btn-login-res')) {
        try { openAccountDialog(); } catch (_) {}
        return;
      }
      if (t.closest('#vpj-btn-cancel')) { cancelJoin(); return; }
      if (t.closest('#vpj-btn-res-sub')) { setOpen(false); return; }
      if (t.closest('#vpj-btn-res-main')) {
        const act = PJ.resultAction;
        if (act === 'close') {
          setOpen(false);
          // 收起后下次再看时显示最新预览
          setMode('preview');
          refreshPreviewQuiet();
        } else if (act === 'relaunch') {
          // 游戏已关闭想再进：用当前预览直接重跑启动（本地已具备会很快）
          startJoin(true);
        } else {
          startJoin(act === 'retry-launch');
        }
      }
    });
  }

  const hs = el('vpj-host-strip');
  if (hs) {
    hs.addEventListener('click', (e) => {
      const t = e.target;
      if (!t || !t.closest) return;
      e.stopPropagation();
      if (t.closest('#vpj-btn-host-copy')) { copyHostAddr(el('vpj-btn-host-copy')); return; }
      if (t.closest('#vpj-btn-host-refresh')) {
        toast('正在刷新整合包名片…', 'info', 2200);
        pollHostInfo(true).then(() => {
          setTimeout(() => pollHostInfo(false), 3500);
        });
      }
    });
  }

  // 定期维护：房主横条刷新 + 延迟展开补偿 + 游戏运行态展示
  setInterval(() => {
    if (PJ.wantOpenWhenVisible && onInvitePage()) {
      animateFold(el('vpj-fold'), true);
      PJ.wantOpenWhenVisible = false;
    }
    if (onInvitePage()) {
      const now = Date.now();
      if (now - PJ.hostAt > 6000) {
        PJ.hostAt = now;
        pollHostInfo(false);
      }
    }
  }, 2000);

  // 初次进入：查一次房主横条 + 若后台已有未完成任务（如刷新过页面）则恢复进度展示
  pollHostInfo(false);
  (async () => {
    try {
      const r = await apiPost('/api/pack-share/sync-status', {});
      const j = r && r.status;
      if (!j) return;
      PJ.job = j;
      if (j.running) {
        setMode('progress');
        renderProgress(j);
        setOpen(true);
        ensureJobPolling(900);
      } else if (j.launched && j.game_running) {
        renderResult(j);
        ensureJobPolling(3000);
      }
    } catch (_) {}
  })();
}
