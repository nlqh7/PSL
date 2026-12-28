import { $, STATUS_META, apiPost, copyToClipboard, escapeHtml, showToast, store } from './01-core-state-ui.js';
import { animateFold } from '../v7/22-smooth-folds.js';

  /* =========================================================================
   * 11. Page 2: 邀请联机（极简三原则：发对地址 / 软件代劳白名单与安全 / 检测只在需要时真跑）
   * ========================================================================= */
  const L = {
    lanAddr: '',
    lanSig: '',
    wlBusy: false,
    diagOpen: false,
    diagBusy: false,
    diagLoadedOnce: false,
    bound: false,
  };

  function cleanLans(st) {
    const all = Array.isArray(st && st.addresses) ? st.addresses : [];
    return all.filter((a) => a && a.ip && a.scope !== 'virtual'
      && !String(a.ip).startsWith('127.') && !String(a.ip).startsWith('169.254.'));
  }

  function pickLanInfo(st) {
    const lans = cleanLans(st);
    const primary = lans.find((a) => a.primary) || lans[0] || null;
    const port = (st && (st.port || (st.props && st.props['server-port']))) || '25565';
    const addr = primary ? `${primary.ip}:${primary.port || port}` : '';
    const extras = lans
      .filter((a) => !primary || a.ip !== primary.ip)
      .map((a) => ({ ip: a.ip, addr: `${a.ip}:${a.port || port}`, label: '备用网卡' }));
    const seenExtra = new Set(extras.map((e) => e.ip));
    (Array.isArray(st && st.addresses) ? st.addresses : [])
      .filter((a) => a && a.scope === 'virtual' && a.ip && !seenExtra.has(a.ip))
      .forEach((a) => {
        extras.push({ ip: a.ip, addr: `${a.ip}:${a.port || port}`, label: a.net_label || '虚拟组网' });
      });
    return { addr, extras: extras.slice(0, 4) };
  }

  export function buildInviteMessage(kind = 'lan') {
    const st = store.state || {};
    const props = st.props || {};
    const inst = st.instance || {};
    const wlOn = String(props['white-list'] ?? 'false') === 'true';
    if (kind === 'public') {
      const tun = window.__v7TunnelGet ? window.__v7TunnelGet() : null;
      const pub = tun && tun.state === 'running' && tun.public_address ? tun.public_address : '';
      if (!pub) return '';
      return `来一起玩 MC！公网地址：${pub}\n直接打开多人游戏 → 添加服务器，把上面这串地址粘进去就能进服（不用装任何内网穿透软件）。`;
    }
    const addr = pickLanInfo(st).addr;
    if (!addr) return '服务器当前还没有可用的局域网地址（请确认已启动服务器且电脑已连接 Wi-Fi / 网线）。';
    const verParts = [
      inst.mc ? `Minecraft ${inst.mc}` : '',
      inst.loader || '',
    ].filter(Boolean).join(' · ');
    const lines = [
      `来一起玩 MC！服务器地址：${addr}`,
      `版本：${verParts || '与服务器相同'}（同一 Wi-Fi 直连）`,
      '打开游戏：多人游戏 → 添加服务器 → 粘贴上面的地址就能进。',
    ];
    if (wlOn) lines.push('小提示：服务器开了白名单，提示没白名单的话把你的游戏 ID 发给服主加一下就能进。');
    return lines.join('\n');
  }

  export function renderInvitePage(force = false) {
    ensureBound();
    const st = store.state;
    if (!st) return;

    const status = STATUS_META[st.status] ? st.status : 'unknown';
    const isRunning = status === 'running';
    const failed = status === 'stopped' && !!(st.error || '').trim();

    // 右上角安静的小状态文字（只用一枚小圆点，不堆彩色 tag）
    const stateEl = $('vln-lan-state');
    if (stateEl) {
      const cls = isRunning ? 'is-ok' : (status === 'starting' || status === 'stopping') ? 'is-busy' : '';
      const txt = isRunning ? '服务器运行中' : (status === 'starting' ? '服务器启动中' : status === 'stopping' ? '服务器停止中' : '服务器未运行');
      if (stateEl.__lastCls !== cls) { stateEl.className = `vln-state ${cls}`.trim(); stateEl.__lastCls = cls; }
      if (stateEl.textContent !== txt) stateEl.textContent = txt;
    }

    const { addr, extras } = pickLanInfo(st);
    L.lanAddr = addr;
    const wlOn = String(st.props?.['white-list'] ?? 'false') === 'true';

    // 白名单行只切 hidden，不重建 DOM，正在输入 ID 绝不被打断
    const wlRow = $('vln-wl-row');
    if (wlRow) {
      if (wlRow.hidden === wlOn) wlRow.hidden = !wlOn;
      const tip = $('vln-wl-tip');
      const tipText = wlOn ? '已开白名单：朋友 ID 加进来他才能进（对公网和局域网同时生效）' : '';
      if (tip && tip.textContent !== tipText) tip.textContent = tipText;
    }

    const body = $('vln-lan-body');
    if (!body) return;
    const key = `${status}|${failed}|${addr}|${JSON.stringify(extras)}`;
    if (body.__lastKey === key) return;
    body.__lastKey = key;

    if (isRunning && addr) {
      const chips = extras.map((e) => `
        <button type="button" class="vln-chip" data-vln-act="copy-chip" data-addr="${escapeHtml(e.addr)}" title="点击复制 ${escapeHtml(e.label)}地址 ${escapeHtml(e.addr)}">
          <span class="vln-chip-ip">${escapeHtml(e.addr)}</span>
          <span class="vln-chip-tag">${escapeHtml(e.scopeLabel || e.label.replace(' 组网', ''))}</span>
        </button>`).join('');
      body.innerHTML = `
        <div class="vln-addr-row">
          <div class="vln-addr-box">
            <div class="vln-addr-label">发给同一个 Wi-Fi 的朋友</div>
            <div class="vln-addr-val" id="invite-primary-addr">${escapeHtml(addr)}</div>
          </div>
          <div class="vln-addr-acts">
            <button type="button" class="vln-btn-sub" data-vln-act="copy-addr">复制地址</button>
            <button type="button" class="vln-btn-primary" data-vln-act="copy-msg">复制邀请文案</button>
          </div>
        </div>
        <div class="vln-lan-foot">
          <span class="vln-foot-tip">朋友进游戏：多人游戏 → 添加服务器 → 粘贴上面的地址即可</span>
          ${extras.length ? `<div class="vln-extras"><span class="vln-extra-label">其它可用地址（点一下复制）：</span>${chips}</div>` : ''}
        </div>`;
    } else if (isRunning && !addr) {
      body.innerHTML = `
        <div class="vln-stopped-row">
          <div>
            <div class="vln-stopped-title">没检测到可用的局域网地址</div>
            <div class="vln-stopped-sub">电脑可能没连 Wi-Fi / 网线（或网卡只有虚拟地址）。异地朋友可以直接用上方「异地朋友连接」公网穿透。</div>
          </div>
          <button type="button" class="vln-btn-sub" data-vln-act="focus-tunnel">用上方异地穿透</button>
        </div>`;
    } else {
      const sub = failed
        ? `上次启动没有成功（${escapeHtml(String(st.error || '').slice(0, 60))}），修好并启动后朋友才能进来。`
        : '去总览把服务器开起来，跑起来后这里会直接给出可以发给朋友的局域网地址。';
      body.innerHTML = `
        <div class="vln-stopped-row">
          <div>
            <div class="vln-stopped-title">${failed ? '服务器未在运行（上次异常退出）' : '服务器还没开，朋友暂时进不来'}</div>
            <div class="vln-stopped-sub">${sub}</div>
          </div>
          <button type="button" class="vln-btn-primary" data-goto="overview">去总览启动</button>
        </div>`;
    }
  }

  // 供 02-theme-data.js 拉取模组后调用：不展示伪模组一致性，只同步 LAN 卡状态
  export function renderInviteChecklist() {
    renderInvitePage(false);
  }

  function toggleDiag(open) {
    L.diagOpen = !!open;
    const card = $('vln-diag-card');
    const fold = $('vln-diag-fold');
    const tog = $('vln-diag-toggle');
    const pill = $('vln-diag-pill');
    if (card) card.classList.toggle('is-open', L.diagOpen);
    if (tog) tog.setAttribute('aria-expanded', L.diagOpen ? 'true' : 'false');
    if (pill) pill.textContent = L.diagOpen ? '收起' : '展开排查';
    if (fold) {
      if (fold.dataset.foldOpen === undefined) fold.dataset.foldOpen = '0';
      animateFold(fold, L.diagOpen);
    }
    if (L.diagOpen && !L.diagLoadedOnce) runDiagnose(false);
  }

  function resizeDiagFold() {
    const fold = $('vln-diag-fold');
    if (!fold || fold.dataset.foldOpen !== '1') return;
    const cur = fold.getBoundingClientRect().height;
    fold.style.height = 'auto';
    const target = fold.getBoundingClientRect().height;
    if (Math.abs(target - cur) > 1 && fold.animate
        && !(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)) {
      fold.style.height = cur + 'px';
      const a = fold.animate([{ height: cur + 'px' }, { height: target + 'px' }], {
        duration: 200, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)',
      });
      a.onfinish = () => { if (!fold.__foldAnim) fold.style.height = 'auto'; };
    }
  }

  function renderActionHtml(act) {
    if (!act) return '';
    if (act.type === 'goto') {
      return `<button type="button" class="vln-btn-sub-sm" data-goto="${escapeHtml(act.target)}">${escapeHtml(act.label)}</button>`;
    }
    if (act.type === 'clear_server_ip') {
      return `<button type="button" class="vln-btn-sub-sm is-fix" data-vln-act="fix-clear-ip">${escapeHtml(act.label)}</button>`;
    }
    if (act.type === 'focus_tunnel') {
      return `<button type="button" class="vln-btn-sub-sm" data-vln-act="focus-tunnel">${escapeHtml(act.label)}</button>`;
    }
    return '';
  }

  function renderCheckHtml(c) {
    const level = ['ok', 'warn', 'err', 'info'].includes(c.level) ? c.level : 'info';
    let rightHtml = renderActionHtml(c.action);
    let inlineWlHtml = '';
    if (c.action && c.action.type === 'add_wl') {
      if (c.action.name) {
        rightHtml = `<button type="button" class="vln-btn-sub-sm is-fix" data-vln-act="fix-add-wl" data-name="${escapeHtml(c.action.name)}">${escapeHtml(c.action.label)}</button>`;
      } else {
        inlineWlHtml = `
          <div class="vln-inline-wl">
            <input type="text" class="vln-input vln-input--sm" data-vln-inline-input placeholder="输入朋友游戏 ID" maxlength="32" autocomplete="off" spellcheck="false" />
            <button type="button" class="vln-btn-sub-sm is-fix" data-vln-act="fix-add-wl-inline">${escapeHtml(c.action.label || '加白名单')}</button>
          </div>`;
        rightHtml = '';
      }
    }
    return `
      <div class="vln-chk is-${level}">
        <span class="vln-chk-dot" aria-hidden="true"></span>
        <div class="vln-chk-main">
          <div class="vln-chk-title">${escapeHtml(c.title)}</div>
          ${c.detail ? `<div class="vln-chk-detail">${escapeHtml(c.detail)}</div>` : ''}
          ${inlineWlHtml}
        </div>
        ${rightHtml ? `<div class="vln-chk-act">${rightHtml}</div>` : ''}
      </div>`;
  }

  async function runDiagnose(manual = false) {
    if (L.diagBusy) return;
    L.diagBusy = true;
    const runBtn = $('vln-diag-run');
    const fidInput = $('vln-friend-id');
    const fid = fidInput ? fidInput.value.trim() : '';
    const resultsEl = $('vln-diag-results');
    if (runBtn) { runBtn.disabled = true; runBtn.textContent = '检查中…'; }

    try {
      const r = await apiPost('/api/invite/diagnose', { friend_id: fid });
      if (!r || !r.ok) throw new Error((r && r.error) || '检查接口返回异常');
      L.diagLoadedOnce = true;
      const nErr = (r.summary && r.summary.err) || 0;
      const nWarn = (r.summary && r.summary.warn) || 0;
      const vLevel = nErr ? 'err' : nWarn ? 'warn' : 'ok';
      const listHtml = (Array.isArray(r.checks) ? r.checks : []).map(renderCheckHtml).join('');
      const nextHtml = `
        <div class="vln-verdict is-${vLevel}">
          <span class="vln-verdict-text">${escapeHtml(r.summary?.text || '')}</span>
        </div>
        <div class="vln-chk-list">${listHtml}</div>`;
      if (resultsEl && resultsEl.__lastHtml !== nextHtml) {
        resultsEl.innerHTML = nextHtml;
        resultsEl.__lastHtml = nextHtml;
      }
      resizeDiagFold();
      if (manual) {
        const t = nErr ? `检查完成：有 ${nErr} 个问题需要处理` : (nWarn ? `检查完成：有 ${nWarn} 处提示可留意` : '检查完成：本机没有拦人的配置问题');
        showToast(t, nErr ? 'warn' : 'ok', 2600);
      }
    } catch (e) {
      const errHtml = `<div class="vln-chk is-err"><span class="vln-chk-dot"></span><div class="vln-chk-main"><div class="vln-chk-title">检查没有跑成</div><div class="vln-chk-detail">${escapeHtml((e && e.message) || '请确认本地后端服务正常')}</div></div></div>`;
      if (resultsEl) { resultsEl.innerHTML = errHtml; resultsEl.__lastHtml = errHtml; }
      resizeDiagFold();
    } finally {
      L.diagBusy = false;
      if (runBtn) {
        runBtn.disabled = false;
        runBtn.textContent = L.diagLoadedOnce ? '重新检查' : '开始检查';
      }
    }
  }

  async function doAddWhitelist(name, sourceInput) {
    name = String(name || '').trim();
    if (L.wlBusy) return;
    if (!name) {
      showToast('请先输入朋友的游戏 ID', 'warn', 2400);
      if (sourceInput) sourceInput.focus();
      return;
    }
    // 同步到诊断面板的 ID 框：加完后立即复检，能亲眼看到那一项变绿
    const fidInput = $('vln-friend-id');
    if (fidInput) fidInput.value = name;
    L.wlBusy = true;
    const btn = $('vln-wl-inline-btn');
    if (btn && sourceInput && sourceInput.id === 'vln-wl-inline-input') btn.disabled = true;
    try {
      const r = await apiPost('/api/players/whitelist', { name });
      if (r && r.ok) {
        showToast(r.msg || `${name} 已加入白名单`, 'ok', 3400);
        // 只清空用户原本输入的那个框（底部行或内联输入框）；顶部 #vln-friend-id 保留 name 供复检定位具体玩家
        if (sourceInput && sourceInput !== fidInput && sourceInput.value !== undefined) sourceInput.value = '';
        const wlIn = $('vln-wl-inline-input');
        if (wlIn && wlIn !== sourceInput) wlIn.value = '';
      } else {
        const msg = (r && r.error) || '加白名单失败';
        showToast(msg, r && r.already ? 'info' : 'error', 3200);
      }
      // 若诊断面板已展开且有结果，立即复检展示最新白名单状态（不覆盖正在编辑的输入框内容，上面已写入目标 fid）
      if (L.diagOpen && L.diagLoadedOnce) {
        await runDiagnose(false);
      }
    } catch (e) {
      showToast(`加白名单失败：${(e && e.message) || e}`, 'error', 3600);
    } finally {
      L.wlBusy = false;
      if (btn) btn.disabled = false;
    }
  }

  async function doClearServerIp(btn) {
    if (btn) btn.disabled = true;
    try {
      const r = await apiPost('/api/invite/clear-server-ip', {});
      if (r && r.ok) {
        showToast(r.message || '已清空 server-ip 绑定', 'ok', 4200);
        await runDiagnose(false);
      } else {
        showToast((r && r.error) || '清空绑定失败', 'error', 3600);
        if (btn) btn.disabled = false;
      }
    } catch (e) {
      showToast(`操作失败：${(e && e.message) || e}`, 'error', 3600);
      if (btn) btn.disabled = false;
    }
  }

  function focusTunnelCard() {
    const card = document.getElementById('v7-tunnel-card');
    if (!card) return;
    card.scrollIntoView({ behavior: 'smooth', block: 'start' });
    const inp = document.getElementById('v7-sak-inline-token');
    if (inp && card.offsetParent !== null) {
      setTimeout(() => { try { inp.focus({ preventScroll: true }); } catch (_) { inp.focus(); } }, 320);
    }
  }

  function ensureBound() {
    if (L.bound) return;
    const view = document.getElementById('view-invite');
    if (!view) return;
    L.bound = true;

    view.addEventListener('click', (e) => {
      const t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('#vln-diag-toggle')) { toggleDiag(!L.diagOpen); return; }
      if (t.closest('#vln-diag-run')) { runDiagnose(true); return; }
      if (t.closest('#vln-wl-inline-btn')) { doAddWhitelist($('vln-wl-inline-input')?.value, $('vln-wl-inline-input')); return; }

      const actBtn = t.closest('[data-vln-act]');
      if (!actBtn) return;
      const act = actBtn.dataset.vlnAct;
      if (act === 'copy-addr') {
        if (L.lanAddr) copyToClipboard(L.lanAddr, `已复制地址 ${L.lanAddr}`, actBtn.closest('.vln-addr-box'));
      } else if (act === 'copy-msg') {
        const msg = buildInviteMessage('lan');
        if (msg) copyToClipboard(msg, '邀请文案已复制，直接发到群里吧', actBtn.closest('.vln-addr-box'));
      } else if (act === 'copy-chip') {
        const a = actBtn.dataset.addr || '';
        if (a) copyToClipboard(a, `已复制地址 ${a}`, actBtn);
      } else if (act === 'fix-add-wl') {
        doAddWhitelist(actBtn.dataset.name || '', null);
      } else if (act === 'fix-add-wl-inline') {
        const wrap = actBtn.closest('.vln-inline-wl');
        const inp = wrap ? wrap.querySelector('input') : null;
        doAddWhitelist(inp ? inp.value : '', inp);
      } else if (act === 'fix-clear-ip') {
        doClearServerIp(actBtn);
      } else if (act === 'focus-tunnel') {
        focusTunnelCard();
      }
    });

    view.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || !e.target) return;
      if (e.target.id === 'vln-friend-id') {
        e.preventDefault();
        runDiagnose(true);
      } else if (e.target.id === 'vln-wl-inline-input') {
        e.preventDefault();
        doAddWhitelist(e.target.value, e.target);
      } else if (e.target.hasAttribute('data-vln-inline-input')) {
        e.preventDefault();
        const wrap = e.target.closest('.vln-inline-wl');
        const btn = wrap ? wrap.querySelector('[data-vln-act="fix-add-wl-inline"]') : null;
        if (btn) btn.click();
      }
    });
  }
