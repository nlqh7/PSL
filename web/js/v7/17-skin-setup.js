import { S, apiGet, apiPost, curInst, esc, toast } from './01-core-state.js';
import { softEnter } from './22-smooth-folds.js';

/* 服务器规则页：离线联机与皮肤 / UUID 保护（紧凑选项列表；先备份、逐项汇报、只在停止时执行） */
const SK = {
  loading: false, data: null, instId: '', lastLoad: 0,
  skinMode: 'none', netErr: '',
  applying: false, result: null,
};

export function ensureSkinSetupCard() {
  const sec = document.getElementById('view-config');
  if (!sec || document.getElementById('v7-skin-card')) {
    syncSkinVisibility();
    return;
  }
  const card = document.createElement('div');
  card.id = 'v7-skin-card';
  card.className = 'gf-card v7-skin-card v7-skin-inline-card';
  // 内联放进「正版验证」开关正下方：平时不占顶部黄金位置，只有关闭正版验证时才展开
  const inp = document.getElementById('cfg-online-mode');
  const onlineRow = inp ? (inp.closest('.gf-field') || inp.parentElement) : null;
  if (onlineRow && onlineRow.parentElement) onlineRow.parentElement.insertBefore(card, onlineRow.nextSibling);
  else {
    const form = document.getElementById('config-form');
    if (form) sec.insertBefore(card, form);
    else sec.appendChild(card);
  }
  if (inp && !inp.__skinBound) {
    inp.__skinBound = true;
    inp.addEventListener('change', () => syncSkinVisibility());
  }

  card.addEventListener('change', (e) => {
    if (e.target.name === 'v7-skin-mode') {
      SK.skinMode = e.target.value;
      renderCard();
    }
  });
  card.addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-skin-act]');
    if (!btn || btn.disabled) return;
    const act = btn.getAttribute('data-skin-act');
    if (act === 'reload') { loadOptions(true); return; }
    if (act === 'apply') { await doApply(); return; }
    if (act === 'goto-online') {
      const inp = document.getElementById('cfg-online-mode');
      if (inp) {
        const row = inp.closest('.gf-row') || inp.closest('label') || inp.parentElement || inp;
        row.scrollIntoView({ behavior: 'smooth', block: 'center' });
        row.classList.remove('v7-flash-target');
        void row.offsetWidth;
        row.classList.add('v7-flash-target');
        setTimeout(() => { try { inp.focus({ preventScroll: true }); } catch (err) {} }, 450);
      }
      return;
    }
    if (act === 'open-dist') {
      const rel = btn.getAttribute('data-rel') || '朋友客户端请放入-mods';
      try {
        const r = await apiPost('/api/open-subdir', { relpath: rel });
        if (r && r.ok === false) throw new Error(r.error || '打开失败');
      } catch (err) { toast('打开分发文件夹失败：' + (err.message || ''), 'error'); }
    }
  });
}

export function isOfflineChecked() {
  const inp = document.getElementById('cfg-online-mode');
  if (inp && S.st && S.st.props && 'online-mode' in S.st.props) return !inp.checked;
  return String(S.st?.props?.['online-mode'] ?? 'true') === 'false';
}

export function syncSkinVisibility() {
  const card = document.getElementById('v7-skin-card');
  if (!card) return;
  const show = isOfflineChecked();
  const nextDisp = show ? '' : 'none';
  if (!show) {
    if (card.style.display !== 'none') card.style.display = 'none';
    return;
  }
  // 显示前确保内容已渲染，避免只露出带边框/内边距的空壳；并且不用固定高度折叠
  if (!card.innerHTML.trim()) renderCard();
  if (card.style.display !== '') {
    card.style.display = '';
    softEnter(card, { y: -4, duration: 180 });
  }
  if ((!SK.data || SK.data.online_mode === 'true') && !SK.loading) loadOptions(false);
  else renderCard();
}

export function syncSkinSetupCard() {
  ensureSkinSetupCard();
  if (S.view !== 'config') return;
  syncSkinVisibility();
  if (!isOfflineChecked()) return;
  const ci = curInst() || {};
  const iid = ci.id || '';
  if (iid !== SK.instId) {
    SK.instId = iid;
    SK.skinMode = 'none'; SK.netErr = '';
    SK.result = null; SK.data = null;
    loadOptions(true);
    return;
  }
  if (!SK.data && !SK.loading) loadOptions(false);
  if (Date.now() - SK.lastLoad > 60000 && !SK.applying) loadOptions(false);
}

async function loadOptions(force) {
  if (SK.loading) return;
  SK.loading = true;
  SK.netErr = '';
  renderCard();
  let timer = null;
  try {
    // 15 秒前端硬兜底：后端或网络异常时绝不让按钮无限停在「检测中…」
    const req = apiGet('/api/skin/options' + (force ? '?force=1' : ''));
    const guard = new Promise((_, rej) => {
      timer = setTimeout(() => rej(new Error('查询超过 15 秒未完成，请检查网络/代理后重试')), 15000);
    });
    SK.data = await Promise.race([req, guard]);
    SK.lastLoad = Date.now();
    if (SK.skinMode !== 'none' && (!SK.data || !SK.data.options || !SK.data.options[SK.skinMode] || SK.data.options[SK.skinMode].available !== true)) {
      SK.skinMode = 'none';
    }
  } catch (e) {
    SK.netErr = e.message || '网络查询失败';
    SK.data = { ok: false, error: SK.netErr, options: {} };
    SK.skinMode = 'none';
  } finally {
    if (timer) clearTimeout(timer);
    SK.loading = false;
    renderCard();
  }
}

function optionRow(mode, label, badge, summary) {
  const opt = SK.data && SK.data.options ? SK.data.options[mode] : null;
  const avail = !!(opt && opt.available === true);
  const disabled = !avail;
  let rightText = '查询中…';
  if (opt) {
    if (avail) rightText = `兼容 ${opt.version_number || ''}`;
    else if (opt.short_reason) rightText = opt.short_reason;
    else rightText = opt.available === null ? (SK.netErr ? '网络查询失败，点右上角重试' : (opt.reason || '查询失败').slice(0, 22)) : '当前版本不可用';
  } else if (!SK.loading) {
    rightText = SK.netErr ? '网络查询失败，点右上角重试' : '未查询';
  }
  const tip = opt && opt.reason && !avail ? `${summary}\n${opt.reason}` : `${summary} · ${rightText}`;
  return `<label class="v7-skin-opt ${disabled ? 'is-off' : ''} ${SK.skinMode === mode ? 'is-sel' : ''}">
    <input type="radio" name="v7-skin-mode" value="${mode}" ${SK.skinMode === mode ? 'checked' : ''} ${disabled ? 'disabled' : ''} />
    <div class="v7-skin-opt-body">
      <div class="v7-skin-opt-top"><span class="v7-skin-opt-name">${esc(label)}</span>${badge ? `<span class="v7-skin-opt-badge">${esc(badge)}</span>` : ''}</div>
      <div class="v7-skin-opt-sub" title="${esc(tip)}">${esc(summary)} · ${esc(rightText)}</div>
    </div>
  </label>`;
}

function resultHtml() {
  const r = SK.result;
  if (!r) return '';
  const steps = (r.steps || []).map((s) => `<div class="v7-skin-step ${s.ok ? 'is-ok' : 'is-fail'}">
      <span class="v7-skin-dot">${s.ok ? '✓' : '✕'}</span>
      <div><strong>${esc(s.label || s.key || '步骤')}</strong>：${esc(s.detail || '')}</div>
    </div>`).join('');
  const warns = (r.warnings || []).map((w) => `<div class="v7-skin-risk">⚠ ${esc(w)}</div>`).join('');
  const statusBanner = r.ok
    ? '<div class="v7-skin-okline">已完成（重启服务器后生效）。</div>'
    : `<div class="gf-hint" style="color:var(--gf-red,#dc2626);font-weight:600">${r.partial ? '部分完成（未成功项已如实列出）：' : '未完成：'}${esc(r.error || '')}</div>`;
  return `<div class="v7-skin-result">
    ${statusBanner}
    <div class="v7-skin-steps">${steps}</div>
    ${warns}
    ${r.distribution_relpath ? `<div class="v7-skin-foot"><button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" data-skin-act="open-dist" data-rel="${esc(r.distribution_relpath)}">打开朋友客户端分发文件夹</button><span class="gf-hint">把里面的 jar 发给朋友放进客户端 mods。</span></div>` : ''}
  </div>`;
}

function renderCard() {
  const card = document.getElementById('v7-skin-card');
  if (!card) return;
  const d = SK.data;
  const ci = curInst() || {};
  const stopped = !S.st || S.st.status === 'stopped';
  const onlineVal = d ? d.online_mode : (S.st?.props?.['online-mode']);
  const loaderLabel = d ? d.loader_label : (ci.loader || '');
  const mcLabel = d ? d.mc_version : (ci.mc || '');
  const onlineStateText = '离线模式（正版验证已关闭）';
  const reloadLabel = SK.loading ? '检测中…' : ((SK.netErr || (d && d.ok === false)) ? '重试' : '重新检测');

  const html = `
    <div class="v7-skin-head">
      <div class="v7-skin-titlebox">
        <h3 class="gf-card-title">离线皮肤与防冒名（可选模组）</h3>
        <span class="v7-skin-statusline">${esc(onlineStateText)} · ${esc(loaderLabel)} · MC ${esc(mcLabel)}</span>
      </div>
      <button type="button" class="v7-linkbtn" data-skin-act="reload" ${SK.loading ? 'disabled' : ''}>${reloadLabel}</button>
    </div>
    ${!stopped ? '<div class="v7-skin-risk">服务器正在运行，请先停止服务器再安装模组。</div>' : ''}
    <div class="v7-skin-opts">
      <label class="v7-skin-opt ${SK.skinMode === 'none' ? 'is-sel' : ''}">
        <input type="radio" name="v7-skin-mode" value="none" ${SK.skinMode === 'none' ? 'checked' : ''} />
        <div class="v7-skin-opt-body">
          <div class="v7-skin-opt-top"><span class="v7-skin-opt-name">不安装皮肤模组</span><span class="v7-skin-opt-sub">直接用原版离线模式进服即可，记得在下方开启白名单</span></div>
        </div>
      </label>
      ${optionRow('trueuuid', 'TrueUUID', '推荐', '保留正版皮肤与 UUID 防冒名，需朋友客户端也装同一 jar')}
      ${optionRow('skinsrestorer', 'SkinsRestorer', '', '离线玩家可用 /skin 换肤')}
    </div>
    ${SK.netErr || (d && d.ok === false) ? `<div class="v7-skin-hint" style="margin-top:6px">查询失败：${esc(SK.netErr || d.error || '网络异常')}（不影响上方开关保存）</div>` : ''}
    <div class="v7-skin-subrow">
      <span class="v7-skin-hint">关闭正版验证后建议开启下方白名单，避免陌生人随意进服。</span>
    </div>
    ${SK.skinMode !== 'none' ? `<div class="v7-skin-foot">
      <button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-skin-act="apply" ${SK.applying || !stopped ? 'disabled' : ''}>${SK.applying ? '正在执行…' : '备份并安装'}</button>
    </div>` : ''}
    ${resultHtml()}`;

  if (card.innerHTML !== html) card.innerHTML = html;
}

async function doApply() {
  const ci = curInst() || {};
  const payload = {
    instance_id: ci.id || '',
    online_mode: null,
    whitelist: null,
    skin_mode: SK.skinMode,
  };
  if (SK.skinMode === 'none') return;
  if (S.st && S.st.status !== 'stopped') {
    toast('请先停止服务器再安装皮肤模组', 'warn', 3600);
    return;
  }
  const { askConfirm } = await import('./08-dialogs.js');
  const lines = [];
  lines.push(`安装/启用 ${payload.skin_mode === 'trueuuid' ? 'TrueUUID' : 'SkinsRestorer'}（校验精确兼容版本与内部模组描述符）`);
  if (payload.skin_mode === 'trueuuid') lines.push('TrueUUID 需要朋友客户端也放同一个 jar，完成后会生成可直接发给朋友的文件夹。');
  const ok = await askConfirm({
    title: '确认安装所选皮肤模组？',
    message: lines.join('\n') + '\n\n不会自动改动正版验证开关（请在下方单独设置）；写入前会自动备份 server.properties，不改动世界存档，也不会自动启动服务器。',
    okText: '确认应用',
    cancelText: '取消',
    tone: 'primary',
  });
  if (!ok) return;
  SK.applying = true; SK.result = null;
  renderCard();
  try {
    const r = await apiPost('/api/server/offline-setup', payload);
    SK.result = r;
    if (r.ok) toast('已完成（重启服务器后生效）', 'ok', 4200);
    else toast(r.partial ? '部分步骤未成功，请查看卡片明细' : '未完成：' + (r.error || ''), r.partial ? 'warn' : 'error', 5600);
    SK.skinMode = 'none';
    try {
      const { refreshCore, loadSecondary } = await import('./12-boot.js');
      await refreshCore(); await loadSecondary(true);
      // 后端已直接写入 server.properties，同步下方表单开关显示，避免两处状态不一致
      const cfgMod = await import('../app/06-config.js');
      const uiMod = await import('../app/01-core-state-ui.js');
      const fresh = (r.props && Object.keys(r.props).length ? r.props : (S.st && S.st.props)) || null;
      if (fresh) {
        uiMod.store.savedProps = null;
        uiMod.store.configDirtyCount = 0;
        cfgMod.syncConfigFromState(fresh, fresh['server-port']);
      }
    } catch (e) {}
    await loadOptions(true);
  } catch (err) {
    SK.result = { ok: false, error: err.message || '请求失败', steps: [] };
    renderCard();
  } finally {
    SK.applying = false;
    renderCard();
  }
}
