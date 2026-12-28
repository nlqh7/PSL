import { S, apiPost, curInst, esc, instList, toast } from './01-core-state.js';

/* ---------------- 跨实例规则导入（预览 -> 勾选 -> 确认 -> 写入） ---------------- */
const FILE_LABELS = { whitelist: '白名单 whitelist.json', ops: 'OP 列表 ops.json' };
const PROP_TIP = '不导入 server-port（避免与当前实例端口冲突）；仅导入源实例已设置的键。';

let pvData = null;
let pvSeq = 0;

function ensureDialog() {
  let dlg = document.getElementById('v7-rules-dialog');
  if (dlg) return dlg;
  dlg = document.createElement('dialog');
  dlg.id = 'v7-rules-dialog';
  dlg.className = 'v7-dialog v7-rules-dialog';
  dlg.setAttribute('aria-labelledby', 'rul-title');
  dlg.innerHTML = `<div class="v7-dialog-inner">
    <div class="v7-dialog-head">
      <h3 id="rul-title" class="v7-dialog-title">从其它实例导入规则</h3>
      <p class="v7-dialog-sub">勾选需要的配置后导入，写入前自动备份；重启服务器后生效。</p>
      <button type="button" class="v7-dialog-x" aria-label="关闭规则导入">×</button>
    </div>
    <div class="v7-dialog-body">
      <div class="v7-field">
        <label for="rul-source">源实例</label>
        <select id="rul-source" class="gf-select"></select>
      </div>
      <div id="rul-target" class="v7-rul-target"></div>
      <p id="rul-error" class="v7-warn-strip" role="alert" hidden></p>
      <div id="rul-result" aria-live="polite"></div>
      <p id="rul-status" class="v7-rul-status"></p>
    </div>
    <div class="v7-dialog-actions">
      <button type="button" id="rul-cancel" class="gf-btn gf-btn--ghost">取消</button>
      <button type="button" id="rul-apply" class="gf-btn gf-btn--primary" disabled>导入所选</button>
    </div>
  </div>`;
  document.body.appendChild(dlg);
  dlg.querySelector('#rul-source').addEventListener('change', () => { loadPreview(); });
  dlg.querySelector('#rul-cancel').addEventListener('click', () => dlg.close());
  dlg.querySelector('.v7-dialog-x').addEventListener('click', () => dlg.close());
  dlg.querySelector('#rul-apply').addEventListener('click', () => applyImport());
  dlg.querySelector('#rul-result').addEventListener('change', () => syncApplyState());
  return dlg;
}

function selectedWhat(dlg) {
  return ['props', 'whitelist', 'ops'].filter((k) => {
    const c = dlg.querySelector('#rul-chk-' + k);
    return c && c.checked && !c.disabled;
  });
}

function syncApplyState() {
  const dlg = document.getElementById('v7-rules-dialog');
  if (!dlg) return;
  const apply = dlg.querySelector('#rul-apply');
  if (apply) apply.disabled = !pvData || selectedWhat(dlg).length === 0;
}

function valTxt(v) {
  return v === null || v === undefined || v === '' ? '（未设置）' : String(v);
}

export async function openRulesImportDialog() {
  const dlg = ensureDialog();
  const cur = curInst();
  if (!cur) { toast('当前没有有效实例', 'warn'); return; }
  const meta = (S.st && Array.isArray(S.st.instances)) ? S.st.instances : [];
  const existsMap = new Map(meta.map((m) => [m.id, m.exists]));
  const sources = instList().filter((x) => x && x.id && x.id !== cur.id && existsMap.get(x.id) !== false);
  const sel = dlg.querySelector('#rul-source');
  const err = dlg.querySelector('#rul-error');
  const res = dlg.querySelector('#rul-result');
  const status = dlg.querySelector('#rul-status');
  const apply = dlg.querySelector('#rul-apply');
  err.hidden = true; err.textContent = '';
  res.innerHTML = '';
  status.textContent = '';
  apply.disabled = true;
  pvData = null;
  dlg.querySelector('#rul-target').innerHTML =
    `<b>写入目标</b>${esc(cur.name || cur.id)}`;
  if (!sources.length) {
    sel.innerHTML = '<option value="">没有其它已配置实例</option>';
    err.textContent = '需要至少两个实例才能导入规则；请先在「全部实例」中添加另一个实例。';
    err.hidden = false;
    try { dlg.showModal(); } catch (e) {}
    return;
  }
  sel.innerHTML = sources.map((x) => `<option value="${esc(x.id)}">${esc(x.name || x.id)} · ${esc(x.dir || '目录未返回')}</option>`).join('');
  try { dlg.showModal(); } catch (e) {}
  await loadPreview();
}

async function loadPreview() {
  const dlg = ensureDialog();
  const cur = curInst();
  const fromId = dlg.querySelector('#rul-source').value;
  const err = dlg.querySelector('#rul-error');
  const res = dlg.querySelector('#rul-result');
  const status = dlg.querySelector('#rul-status');
  const apply = dlg.querySelector('#rul-apply');
  pvData = null; apply.disabled = true; res.innerHTML = ''; err.hidden = true;
  if (!cur || !fromId) return;
  const seq = ++pvSeq;
  status.textContent = '正在读取差异…';
  try {
    const d = await apiPost('/api/instances/rules-preview', { from_id: fromId, to_id: cur.id });
    if (seq !== pvSeq) return;
    if (!d || d.ok === false) throw new Error((d && d.error) || '预览失败');
    pvData = d;
    renderPreview(dlg, d);
    status.textContent = d.diff_total > 0 ? `发现 ${d.diff_total} 处差异（仅预览，尚未写入）` : '两边规则一致，无需导入';
    syncApplyState();
  } catch (e) {
    if (seq !== pvSeq) return;
    status.textContent = '';
    err.textContent = '预览失败：' + (e.message || '未知错误');
    err.hidden = false;
  }
}

function renderPreview(dlg, d) {
  const res = dlg.querySelector('#rul-result');
  const parts = [];
  const propsDiff = (d.props && d.props.items || []).filter((x) => !x.same);
  parts.push(`<div class="v7-rul-sec">
    <label class="v7-rul-head">
      <input type="checkbox" id="rul-chk-props" ${propsDiff.length ? 'checked' : 'disabled'} />
      <b>server.properties 规则</b>
      <span class="v7-tag ${propsDiff.length ? 'is-warn' : ''}">${propsDiff.length ? propsDiff.length + ' 项不同' : '无差异'}</span>
    </label>
    <p class="v7-hint">${esc(PROP_TIP)}</p>
    ${propsDiff.length ? `<table class="v7-rul-table"><thead><tr><th>键</th><th>源实例「${esc(d.from.name)}」</th><th>当前「${esc(d.to.name)}」</th></tr></thead><tbody>${
      propsDiff.map((x) => `<tr><td><code>${esc(x.key)}</code></td><td>${esc(valTxt(x.source))}</td><td>${esc(valTxt(x.target))}</td></tr>`).join('')
    }</tbody></table>` : '<div class="v7-rul-empty">没有需要导入的差异。</div>'}
  </div>`);

  for (const key of ['whitelist', 'ops']) {
    const info = (d.files && d.files[key]) || {};
    const label = FILE_LABELS[key];
    const sourceImportable = info.source_exists && info.source_ok;
    const targetMissing = !info.target_exists;
    const targetInvalid = info.target_exists && !info.target_ok;
    const added = info.added || [];
    const removed = info.removed || [];
    const changed = info.changed || [];
    const hasDiff = added.length + removed.length + changed.length > 0 || targetMissing || targetInvalid;
    let body = '';
    if (!info.source_exists) {
      body = '<div class="v7-rul-empty">源实例没有该文件，不可导入。</div>';
    } else if (!info.source_ok) {
      body = `<div class="v7-rul-empty">源实例文件无效：${esc(info.source_error || '解析失败')}</div>`;
    } else {
      const bits = [];
      if (targetMissing) bits.push('<div class="v7-rul-empty">目标实例没有该文件：导入后会新建（源条目全部写入）。</div>');
      if (targetInvalid) bits.push(`<div class="v7-rul-empty">目标文件当前无效（${esc(info.target_error || '解析失败')}）；导入会用源内容覆盖，原文件会备份。</div>`);
      if (!hasDiff) bits.push('<div class="v7-rul-empty">两边条目一致。</div>');
      if (added.length) bits.push(`<div class="v7-rul-sub">将新增（${added.length}）：</div><ul class="v7-rul-list"><li class="v7-rul-added">${added.map(esc).join('、')}</li></ul>`);
      if (removed.length) bits.push(`<div class="v7-rul-sub">将移除（${removed.length}）：</div><ul class="v7-rul-list"><li class="v7-rul-removed">${removed.map(esc).join('、')}</li></ul>`);
      if (changed.length) bits.push(`<div class="v7-rul-sub">将变更（${changed.length}）：</div><ul class="v7-rul-list">${
        changed.map((c) => `<li class="v7-rul-changed">${esc(c.name)}：源 ${esc(JSON.stringify(c.source))} → 当前 ${esc(JSON.stringify(c.target))}</li>`).join('')
      }</ul>`);
      body = bits.join('');
    }
    parts.push(`<div class="v7-rul-sec">
      <label class="v7-rul-head">
        <input type="checkbox" id="rul-chk-${key}" ${sourceImportable && hasDiff ? 'checked' : 'disabled'} />
        <b>${esc(label)}</b>
        <span class="v7-tag ${hasDiff ? 'is-warn' : ''}">${!info.source_exists ? '源缺少' : targetMissing ? '目标缺失' : hasDiff ? '有差异' : '一致'}</span>
      </label>
      ${body}
    </div>`);
  }
  res.innerHTML = parts.join('');
}

async function applyImport() {
  const dlg = ensureDialog();
  const cur = curInst();
  if (!cur || !pvData) return;
  const fromId = dlg.querySelector('#rul-source').value;
  const what = selectedWhat(dlg);
  if (!what.length) { toast('没有勾选可导入的内容', 'warn'); return; }
  const names = what.map((k) => k === 'props' ? 'server.properties 规则' : FILE_LABELS[k]).join('、');
  const { askConfirm } = await import('./08-dialogs.js');
  const ok = await askConfirm({
    title: '导入规则到当前实例？',
    message: `将把源实例「${pvData.from.name}」的 ${names} 写入当前实例「${pvData.to.name}」。写入前会把目标原文件备份为 *.bak-<时间戳>；目标实例正在运行时会被拒绝。`,
    okText: '确认导入',
    cancelText: '取消',
    tone: 'primary',
  });
  if (!ok) return;
  const apply = dlg.querySelector('#rul-apply');
  apply.disabled = true;
  try {
    const res = await apiPost('/api/instances/rules-import', { from_id: fromId, to_id: cur.id, what });
    if (!res || res.ok === false) throw new Error((res && res.error) || '导入失败');
    toast(`规则已导入${res.backups && res.backups.length ? '；已备份：' + res.backups.join('、') : '；目标原文件不存在，无需备份'}`, 'ok', 5200);
    dlg.close();
    pvData = null;
    if (window.GearForge && typeof window.GearForge.refreshAll === 'function') window.GearForge.refreshAll(false);
  } catch (e) {
    const err = dlg.querySelector('#rul-error');
    err.textContent = '导入失败：' + (e.message || '未知错误');
    err.hidden = false;
    syncApplyState();
  }
}
