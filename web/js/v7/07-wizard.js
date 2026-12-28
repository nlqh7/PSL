import { $, S, apiPost, esc, icon, statusOf, toast } from './01-core-state.js';
import { loadSecondary, refreshCore, renderAll } from './12-boot.js';

  /* ---------------- 拖入 / 导入服务器包向导（只读识别 + 受支持包安全初始化） ---------------- */
  export const WIZ_KIND = {
    server_pack_supported: { label: '完整 Server Pack · 可安全初始化', cls: 'is-ok' },
    client_pack_mrpack: { label: 'Modrinth 客户端整合包 (.mrpack) · 可转换为服务端', cls: 'is-warn' },
    server_pack_needs_setup: { label: 'Server Pack · 需要额外组件', cls: 'is-warn' },
    server_pack_unsupported: { label: 'Server Pack · 暂不支持', cls: 'is-danger' },
    client_modpack: { label: '客户端整合包 / 索引 · 不能直接当服务端', cls: 'is-danger' },
    existing_server_dir: { label: '已有服务端目录 · 可注册实例', cls: 'is-ok' },
    directory_not_server: { label: '目录不像服务端', cls: 'is-warn' },
    unsafe_archive: { label: '压缩包不安全 · 已拒绝', cls: 'is-danger' },
    invalid_archive: { label: '无效压缩包', cls: 'is-danger' },
    empty: { label: '空压缩包', cls: 'is-warn' },
    unknown: { label: '无法识别', cls: 'is-warn' },
  };
  export function wizCaps() { return !!(S.caps && S.caps.pack_wizard); }
  export function wizCleanupStage() {
    const sid = S.wiz.stageId;
    if (sid && wizCaps()) {
      try { apiPost('/api/pack/stage/delete', { stage_id: sid }).catch(() => {}); } catch (e) {}
    }
    S.wiz.stageId = '';
  }
  export function wizReset() {
    S.wiz = { busy: false, result: null, stageId: '', sourcePath: '', error: '', form: null, success: null, lastMessage: '', loaderConsent: false, helperMods: [] };
    const res = $('#v7-wiz-result'); if (res) res.innerHTML = '';
    const inp = $('#v7-wiz-path'); if (inp) inp.value = '';
    const f = $('#v7-wiz-file'); if (f) f.value = '';
    const drop = $('#v7-wiz-drop'); if (drop) drop.classList.remove('is-over');
  }
  export function wizUpdateCapsUi() {
    const capsEl = $('#v7-wiz-caps');
    const hint = $('#v7-wiz-hint');
    const ok = wizCaps();
    if (capsEl) {
      capsEl.style.display = ok ? 'none' : '';
      capsEl.innerHTML = ok ? '' : '<b>向导接口未就绪</b>：请重启客户端后端后再用；也可以直接用下方“手动填写已有目录”。';
    }
    const drop = $('#v7-wiz-drop');
    const pathBtn = $('#v7-wiz-identify-btn');
    const pathInp = $('#v7-wiz-path');
    if (drop) { drop.classList.toggle('is-disabled', !ok); drop.setAttribute('aria-disabled', ok ? 'false' : 'true'); }
    if (pathBtn) pathBtn.disabled = !ok;
    if (pathInp) pathInp.disabled = !ok;
    if (hint) hint.textContent = ok ? '' : '向导接口未就绪';
  }
  export async function openWizard(opener, opts = {}) {
    const dlg = $('#v7-wiz-dialog');
    if (!dlg) return;
    S.wizOpener = opener || document.activeElement;
    wizReset();
    wizUpdateCapsUi();
    try { dlg.showModal(); } catch (e) { dlg.setAttribute('open', ''); }
    setTimeout(() => { const d = $('#v7-wiz-drop'); if (d) d.focus(); }, 40);
    if (opts.stageId) setTimeout(() => handleWizardStage(opts.stageId, opts.stageName || '已下载整合包'), 80);
    else if (opts.file) setTimeout(() => handleWizardFile(opts.file), 80);
    else if (opts.path) { const inp = $('#v7-wiz-path'); if (inp) inp.value = opts.path; setTimeout(() => doWizIdentifyPath(), 80); }
    else if (opts.message) wizShowMessage(opts.message, 'warn');
  }
  export function closeWizard() {
    const dlg = $('#v7-wiz-dialog');
    wizCleanupStage();
    if (dlg && dlg.open) dlg.close();
  }
  export function wizBusy(msg) {
    S.wiz.busy = true;
    const res = $('#v7-wiz-result');
    if (res) res.innerHTML = `<div class="v7-wiz-loading" role="status"><span class="v7-spinner" aria-hidden="true"></span><span>${esc(msg)}</span></div>`;
  }
  export function wizShowMessage(msg) {
    S.wiz.busy = false;
    const res = $('#v7-wiz-result');
    if (res) res.innerHTML = `<div class="v7-warn-strip" role="alert">${icon('alert', 'gf-icon gf-icon--sm')}<span>${esc(msg)}</span></div>`;
  }
  // 已下载到暂存区的整合包（如在线下载页拉取的直链 .mrpack）：跳过上传直接识别
  export async function handleWizardStage(stageId, nameHint = '已下载整合包') {
    if (!wizCaps()) { wizShowMessage('当前运行中的后端未加载向导接口，请重启客户端后端后再试。'); return; }
    if (!stageId) { wizShowMessage('缺少整合包暂存编号。'); return; }
    wizBusy('正在识别已下载的整合包（只读检查，不运行包内脚本）…');
    try {
      const res = await apiPost('/api/pack/identify', { stage_id: stageId });
      if (!res || !res.ok) throw new Error((res && res.error) || '识别失败');
      S.wiz.stageId = stageId; S.wiz.sourcePath = ''; S.wiz.result = res; S.wiz.form = null; S.wiz.error = ''; S.wiz.busy = false; S.wiz.loaderConsent = false; S.wiz.helperMods = [];
      renderWizardResult();
    } catch (e) {
      S.wiz.busy = false; S.wiz.stageId = '';
      wizShowMessage('整合包识别失败：' + (e.message || '未知错误'));
    }
  }

  export async function handleWizardFile(file) {
    if (!wizCaps()) { wizShowMessage('当前运行中的后端未加载向导接口，无法上传识别；请先重启客户端后端（不会自动重启）。'); return; }
    if (!file) return;
    const nm = file.name || '';
    const low = nm.toLowerCase();
    const ext = low.endsWith('.mrpack') ? 'mrpack' : low.endsWith('.zip') ? 'zip' : '';
    if (!ext) { wizShowMessage('只支持 .zip / .mrpack 文件。若拖入的是文件夹：浏览器不会暴露其真实磁盘路径，请压缩为 ZIP 拖入，或在上方输入目录路径后点击“只读识别路径”。'); return; }
    if (file.size > 2 * 1024 ** 3) { wizShowMessage('文件超过 2 GB 上限，未上传。'); return; }
    if (!S.wiz.busy) wizCleanupStage();
    wizBusy(`正在上传「${nm}」到本机暂存区并做只读识别（${(file.size / 1048576).toFixed(1)} MB）…`);
    try {
      const r = await fetch('/api/pack/upload?filename=' + encodeURIComponent(nm), { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file });
      let j = null; try { j = await r.json(); } catch (e) {}
      if (!r.ok || !j || !j.ok) throw new Error((j && j.error) || ('HTTP ' + r.status));
      S.wiz.stageId = j.stage_id;
      S.wiz.sourcePath = '';
      const res = await apiPost('/api/pack/identify', { stage_id: j.stage_id });
      if (!res || !res.ok) throw new Error((res && res.error) || '识别失败');
      S.wiz.result = res; S.wiz.form = null; S.wiz.error = ''; S.wiz.busy = false; S.wiz.loaderConsent = false; S.wiz.helperMods = [];
      renderWizardResult();
    } catch (e) {
      S.wiz.busy = false;
      wizShowMessage('上传/识别失败：' + (e.message || '未知错误'));
    }
  }
  export async function doWizIdentifyPath() {
    if (!wizCaps()) { wizShowMessage('当前运行中的后端未加载向导接口，无法识别路径；请先重启客户端后端（不会自动重启）。'); return; }
    const inp = $('#v7-wiz-path');
    const p = inp ? inp.value.trim() : '';
    if (!p) { wizShowMessage('请输入本机已有服务端目录或 ZIP 路径。'); if (inp) inp.focus(); return; }
    if (!S.wiz.busy) wizCleanupStage();
    wizBusy('正在只读识别路径（不修改文件、不运行包内脚本）…');
    try {
      const res = await apiPost('/api/pack/identify', { path: p });
      if (!res || !res.ok) throw new Error((res && res.error) || '识别失败');
      S.wiz.stageId = ''; S.wiz.sourcePath = p; S.wiz.result = res; S.wiz.form = null; S.wiz.error = ''; S.wiz.busy = false; S.wiz.loaderConsent = false; S.wiz.helperMods = [];
      renderWizardResult();
    } catch (e) {
      S.wiz.busy = false;
      wizShowMessage('识别失败：' + (e.message || '未知错误'));
    }
  }
  function defaultWizardTarget(suffix) {
    const curDir = String(((S.st && S.st.server_dir) || (S.settings && S.settings.server_dir) || '')).replace(/[\\/]+$/, '');
    const parent = curDir ? curDir.replace(/[\\/][^\\/]+$/, '') : '';
    const base = parent && parent !== curDir ? parent : 'C:/Servers';
    return `${base}/${suffix}Server`;
  }

  export function wizActionHtml(r) {
    const det = r.detected || {};
    const busy = S.wiz.busy;
    if (r.kind === 'client_pack_mrpack' && r.init_supported) {
      if (!(S.caps && (S.caps.mrpack_convert || S.caps.pack_init))) return `<div class="v7-note">当前运行中的后端尚未加载 .mrpack 服务端转换接口（重启后端后生效）。</div>`;
      const f = S.wiz.form || {};
      const rawName = det.mrpack_name || det.pack_name || '新整合包服务器';
      const safeName = String(rawName).replace(/[\\/:*?"<>|]/g, '').trim() || 'NewPackServer';
      const nameVal = f.name != null ? f.name : safeName;
      const targetVal = f.target != null ? f.target : defaultWizardTarget(safeName);
      const hsel = S.wiz.helperMods || [];
      return `<div class="v7-wiz-action">
        <h4>把客户端 .mrpack 转换为官方服务端实例</h4>
        <div class="v7-form-grid">
          <div class="v7-field"><label for="v7-wiz-name">新实例名称</label><input id="v7-wiz-name" type="text" maxlength="80" value="${esc(nameVal)}" ${busy ? 'disabled' : ''}></div>
          <div class="v7-field"><label for="v7-wiz-target">全新目标目录（必须不存在或为空）</label><input id="v7-wiz-target" type="text" spellcheck="false" placeholder="例如 D:/Servers/MyPackServer" value="${esc(targetVal)}" ${busy ? 'disabled' : ''}></div>
        </div>
        <div class="v7-wiz-brief">官方 ${esc(det.loader || '')} ${esc(det.loader_version || '')} · 服务端模组 ${esc(det.mrpack_server_mods || 0)} 个（跳过纯客户端 ${esc(det.mrpack_client_only_skipped || 0)} 个）· 不运行包内脚本 <button type="button" class="v7-rlink" data-v7-act="open-guide" data-topic="packs">说明</button></div>
        <div class="v7-card" style="background:var(--gf-bg-surface-2);padding:10px 12px;margin:8px 0">
          <label style="display:flex;gap:8px;align-items:flex-start;cursor:pointer;font-size:13px;font-weight:600">
            <input type="checkbox" id="v7-wiz-loader-consent" ${S.wiz.loaderConsent ? 'checked' : ''} ${busy ? 'disabled' : ''} style="margin-top:3px" />
            <span>我确认允许下载并运行官方 ${esc(det.loader || '加载器')} 安装器（必需勾选）</span>
          </label>
          <div class="v7-wiz-opt-label">可选优化模组（按当前版本匹配，不强制）</div>
          <div style="display:flex;flex-wrap:wrap;gap:14px;margin-top:6px;font-size:12.5px">
            ${[['lithium', 'Lithium（服务端性能优化）'], ['ferrite-core', 'FerriteCore（内存占用优化）'], ['chunky', 'Chunky（区块预生成）']].map(([k, label]) =>
              `<label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer"><input type="checkbox" name="v7-wiz-helper" value="${k}" ${hsel.includes(k) ? 'checked' : ''} ${busy ? 'disabled' : ''} />${esc(label)}</label>`).join('')}
          </div>
        </div>
        <div class="v7-action-row"><button type="button" class="gf-btn gf-btn--primary" data-v7-act="wiz-init" ${busy || !S.wiz.loaderConsent ? 'disabled' : ''}><span>${busy ? '正在下载并初始化服务端…' : '下载并初始化服务端'}</span></button></div>
        ${busy ? `<div class="v7-note" id="v7-wiz-prog" style="margin-top:10px" role="status">正在准备…<div id="v7-wiz-prog-detail" class="v7-hint" style="margin-top:4px">这一步可能需要几分钟，请保持窗口打开。</div></div>` : ''}
      </div>`;
    }
      if (r.kind === 'server_pack_supported' && r.init_supported) {
      if (!(S.caps && S.caps.pack_init)) return `<div class="v7-note">当前后端未开启“安全初始化”接口，无法创建新实例。</div>`;
      const f = S.wiz.form || {};
      const nameVal = f.name != null ? f.name : (det.pack_name || '新服务器');
      const rawTargetName = String(nameVal).replace(/[\\/:*?"<>|]/g, '').trim() || 'NewServer';
      const targetVal = f.target != null ? f.target : defaultWizardTarget(rawTargetName);
      return `<div class="v7-wiz-action">
        <h4>安全初始化到新的独立实例</h4>
        <div class="v7-form-grid">
          <div class="v7-field"><label for="v7-wiz-name">新实例名称</label><input id="v7-wiz-name" type="text" maxlength="80" value="${esc(nameVal)}"></div>
          <div class="v7-field"><label for="v7-wiz-target">全新目标目录（必须不存在或为空）</label><input id="v7-wiz-target" type="text" spellcheck="false" placeholder="例如 D:/Servers/MyNewServer" value="${esc(targetVal)}"></div>
        </div>
        <div class="v7-wiz-brief">解压到全新空目录并注册实例 · 不覆盖已有文件 · 不运行脚本 · 不自动开服 <button type="button" class="v7-rlink" data-v7-act="open-guide" data-topic="packs">说明</button></div>
        <div class="v7-action-row"><button type="button" class="gf-btn gf-btn--primary" data-v7-act="wiz-init" ${busy ? 'disabled' : ''}><span>${busy ? '正在初始化…' : '安全初始化到新目录'}</span></button></div>
      </div>`;
    }
    if (r.kind === 'existing_server_dir') {
      const f = S.wiz.form || {};
      const nameVal = f.name != null ? f.name : (r.source && r.source.name) || '已有服务器';
      return `<div class="v7-wiz-action">
        <h4>注册已有服务端目录为实例</h4>
        <p class="v7-note">只把目录路径登记为实例：<b>不会移动、解压或改写目录内任何文件</b>，也不会启动服务器或运行脚本。</p>
        <div class="v7-form-grid"><div class="v7-field"><label for="v7-wiz-reg-name">实例名称</label><input id="v7-wiz-reg-name" type="text" maxlength="80" value="${esc(nameVal)}"></div></div>
        <div class="v7-action-row"><button type="button" class="gf-btn gf-btn--primary" data-v7-act="wiz-register-dir" ${busy ? 'disabled' : ''}><span>${busy ? '注册中…' : '注册为已有实例'}</span></button></div>
      </div>`;
    }
    const km = WIZ_KIND[r.kind] || WIZ_KIND.unknown;
    const miss = (r.missing || []).length ? ` 缺少/需要：${r.missing.join('、')}` : '';
    return `<div class="v7-wiz-action"><p class="v7-note"><b>未提供自动初始化入口：</b>${esc(r.init_reason || r.summary || '当前包不支持自动初始化')}${esc(miss)}</p>
      <p class="v7-hint" style="margin:6px 0 0">本向导不会执行包内脚本、安装器或下载缺失组件；可关闭后使用“手动填写实例”或替换为完整的 NeoForge/Forge Server Pack。</p></div>`;
  }
  export function wizSuccessHtml(su) {
    const inst = su.instance || {};
    const selNote = su.selected
      ? '已切换为当前实例。'
      : (su.wasStopped ? '未自动切换当前实例，可在“全部实例”中设为当前。' : '当前有实例正在运行/切换或状态未知，未切换当前实例（切换查看不会停止后台进程）。');
    const ex = su.extracted ? `${su.mrpack ? '写入' : '解压'} ${su.extracted.files} 个文件（${(su.extracted.bytes / 1048576).toFixed(1)} MB）。` : '';
    const pm = su.pack_mods;
    const hm = Array.isArray(su.helper_mods) && su.helper_mods.length
      ? su.helper_mods.map((h) => `<li>${esc(h.name || h.slug || '')}：${h.ok ? '已安装' : '未安装（不影响基础服务端）'}</li>`).join('') : '';
    return `<div class="v7-wiz-success">
      <div class="v7-wiz-head"><span class="v7-tag is-ok">已完成</span><b>${su.type === 'init' ? (su.mrpack ? '整合包已转换为服务端实例' : '安全初始化完成，已创建独立实例') : '已注册已有实例'}</b></div>
      <dl class="v7-kv">
        <div class="v7-kv-row"><dt>实例名称</dt><dd>${esc(inst.name || '')}</dd></div>
        <div class="v7-kv-row"><dt>目录</dt><dd style="word-break:break-all">${esc(su.target_dir || inst.dir || '')}</dd></div>
        ${su.extracted ? `<div class="v7-kv-row"><dt>${su.mrpack ? '服务端生成' : '解压结果'}</dt><dd>${esc(ex)}</dd></div>` : ''}
        ${pm ? `<div class="v7-kv-row"><dt>整合包模组</dt><dd>已下载校验 ${esc(pm.installed)} 个，跳过纯客户端 ${esc(pm.skipped_client_only)} 个</dd></div>` : ''}
      </dl>
      ${hm ? `<ul class="v7-wiz-next">${hm}</ul>` : ''}
      <p class="v7-note"><b>没有做的事：</b>未启动服务器；未运行整合包内任何脚本${su.mrpack ? '（仅运行了经你同意的官方加载器安装器）' : '或安装器'}；未代写 eula.txt；原 ZIP/原目录未修改。${esc(selNote)}</p>
      ${(su.warnings || []).length ? `<ul class="v7-wiz-next">${su.warnings.map((x) => `<li>注意：${esc(x)}</li>`).join('')}</ul>` : ''}
      <ul class="v7-wiz-next">${(su.next_steps || []).map((x) => `<li>${esc(x)}</li>`).join('')}</ul>
      <div class="v7-action-row">
        <button type="button" class="gf-btn gf-btn--primary" data-v7-act="wiz-open-overview">打开概览</button>
        ${su.type === 'init' ? '<button type="button" class="gf-btn gf-btn--secondary" data-v7-act="wiz-go-skin">去设置离线皮肤 / 联机</button>' : ''}
        <button type="button" class="gf-btn gf-btn--secondary" data-v7-act="close-wizard">关闭</button>
      </div>
    </div>`;
  }
  export function renderWizardResult() {
    const host = $('#v7-wiz-result');
    if (!host) return;
    if (S.wiz.success) { host.innerHTML = wizSuccessHtml(S.wiz.success); return; }
    const r = S.wiz.result;
    if (!r) {
      host.innerHTML = S.wiz.error ? `<div class="v7-warn-strip" role="alert">${icon('alert', 'gf-icon gf-icon--sm')}<span>${esc(S.wiz.error)}</span></div>` : '';
      return;
    }
    const det = r.detected || {};
    const km = WIZ_KIND[r.kind] || WIZ_KIND.unknown;
    const checks = r.checks || [];
    const pri = checks.filter((c) => c.status !== 'ok');
    const oks = checks.filter((c) => c.status === 'ok');
    const chip = (label, val) => `<span class="v7-wiz-chip"><em>${esc(label)}</em>${esc(val)}</span>`;
    const onlineTxt = det.online_mode === true ? 'true（正版验证）' : det.online_mode === false ? 'false（离线可进，风险见下）' : '未知';
    const checkHtml = (c) => `<div class="v7-wiz-check" data-status="${esc(c.status)}"><span class="v7-wiz-check-ic" aria-hidden="true">${c.status === 'ok' ? '✓' : c.status === 'warn' ? '!' : '?'}</span><div><b>${esc(c.label)}</b><span>${esc(c.detail)}</span></div></div>`;
    host.innerHTML = `<div class="v7-wiz-summary">
      <div class="v7-wiz-head"><span class="v7-tag ${km.cls}">${esc(km.label)}</span><span class="v7-wiz-src" title="${esc(r.source && r.source.path || '')}">${esc((r.source && r.source.name) || '')}</span></div>
      <p class="v7-wiz-text">${esc(r.summary || '')}</p>
      <div class="v7-wiz-chips">
        ${chip('格式', r.format === 'zip' ? 'ZIP' : (r.format === 'directory' ? '本机目录' : String(r.format || '未知')))}
        ${chip('加载器', det.loader ? `${det.loader} ${det.loader_version || ''}`.trim() : '未检测到')}
        ${chip('MC 版本', det.mc_version ? `${det.mc_version}（推断）` : '未知')}
        ${r.kind === 'client_pack_mrpack' ? chip('服务端模组', `${det.mrpack_server_mods ?? 0} 个（转换后下载）`) : chip('mods', `${det.mods_count ?? '—'} 个 jar`)}
        ${chip('server.properties', det.has_server_properties ? '有' : '无')}
        ${chip('online-mode', onlineTxt)}
        ${chip('包内脚本', `${det.scripts_count ?? 0} 个（不执行）`)}
      </div>
      ${S.wiz.error ? `<div class="v7-warn-strip" role="alert">${icon('alert', 'gf-icon gf-icon--sm')}<span>${esc(S.wiz.error)}</span></div>` : ''}
      <div class="v7-wiz-checks">
        ${pri.map(checkHtml).join('')}
        ${oks.length ? `<details class="v7-checks-done"><summary>${oks.length} 项检查通过（点击展开）</summary><div class="v7-wiz-checks">${oks.map(checkHtml).join('')}</div></details>` : ''}
      </div>
      ${(r.missing || []).length ? `<p class="v7-wiz-missing"><b>缺少/需要：</b>${esc(r.missing.join('、'))}</p>` : ''}
      ${(r.notes || []).length ? `<p class="v7-hint" style="margin:0">${esc(r.notes.join('；'))}</p>` : ''}
      <div class="v7-note"><b>身份认证与皮肤（本向导不自动改动）：</b>当前 online-mode=${esc(String(det.online_mode ?? '未知'))}。关闭正版验证会有<b>冒名加入</b>风险，且离线/正版切换可能改变玩家 UUID，导致背包、进度、OP/白名单与玩家数据不匹配；修改前请备份世界并在「服务器规则」中显式保存。离线用户可见且有皮肤需要按实际加载器/版本另装皮肤恢复类 mod（例如 SkinsRestorer 对应 NeoForge/版本）或客户端附加组件；本向导不下载、不安装任何软件，可用性需另行核验。</div>
      ${wizActionHtml(r)}
    </div>`;
    const cb = $('#v7-wiz-loader-consent');
    if (cb) cb.addEventListener('change', () => { S.wiz.loaderConsent = cb.checked; renderWizardResult(); });
    host.querySelectorAll('input[name="v7-wiz-helper"]').forEach((el) => {
      el.addEventListener('change', () => {
        const arr = Array.from(host.querySelectorAll('input[name="v7-wiz-helper"]:checked')).map((x) => x.value);
        S.wiz.helperMods = arr;
      });
    });
  }
  export async function finishWizardInstanceCreated(instance, kind) {
    const wasStopped = statusOf() === 'stopped' && !S.apiError;
    let selected = false;
    if (instance && instance.id && wasStopped) {
      try {
        const r = await apiPost('/api/instances/select', { id: instance.id });
        selected = !!(r && r.ok !== false);
      } catch (e) {}
    }
    if (S.wiz.success) { S.wiz.success.selected = selected; S.wiz.success.wasStopped = wasStopped; }
    S.selMem = {}; S.homeSig = ''; S.instSig = '';
    await refreshCore();
    await loadSecondary(true);
    renderAll(true);
    renderWizardResult();
    toast(kind === 'init' ? '已安全初始化并创建实例（未启动，未运行包内脚本）' : '已注册已有实例（未移动/改写文件）', 'ok', 4400);
    if (window.GearForge && typeof window.GearForge.refreshAll === 'function') window.GearForge.refreshAll(false);
  }
  export async function wizInit() {
    if (S.wiz.busy) return;
    const r = S.wiz.result;
    if (!r || !r.init_supported) return;
    const nameEl = $('#v7-wiz-name');
    const targetEl = $('#v7-wiz-target');
    const name = (nameEl ? nameEl.value.trim() : '');
    const target = (targetEl ? targetEl.value.trim() : '');
    S.wiz.form = { name, target };
    if (!target) {
      S.wiz.error = '请填写用于初始化的全新目标目录路径（绝对路径，且不存在或为空）。';
      renderWizardResult();
      const t2 = $('#v7-wiz-target'); if (t2) t2.focus();
      return;
    }
    S.wiz.error = ''; S.wiz.busy = true; renderWizardResult();
    const isMrpack = r.kind === 'client_pack_mrpack';
    const payload = { name, target_dir: target };
    if (S.wiz.stageId) payload.stage_id = S.wiz.stageId; else payload.path = S.wiz.sourcePath;
    if (isMrpack) {
      payload.allow_loader_install = !!S.wiz.loaderConsent;
      payload.helper_mods = S.wiz.helperMods || [];
    }
    let progTimer = null;
    if (isMrpack) {
      progTimer = setInterval(async () => {
        try {
          const pr = await (await fetch('/api/pack/init-progress', { cache: 'no-store' })).json();
          const el = document.getElementById('v7-wiz-prog-detail');
          if (el && pr) {
            const cnt = pr.total > 1 ? `（${pr.done}/${pr.total}）` : '';
            el.textContent = `${pr.phase || ''} ${cnt}：${pr.message || '处理中'} — 可能需要几分钟，请不要关闭页面`;
          }
        } catch (e) {}
      }, 1500);
    }
    try {
      const res = await apiPost('/api/pack/init', payload);
      if (!res || !res.ok) {
        const err = new Error((res && res.error) || '初始化失败');
        err.rolledBack = !!(res && res.rolled_back);
        throw err;
      }
      S.wiz.stageId = ''; S.wiz.busy = false;
      S.wiz.success = { type: 'init', instance: res.instance, extracted: res.extracted, target_dir: res.target_dir, warnings: res.warnings || [], next_steps: res.next_steps || [], mrpack: isMrpack, pack_mods: res.pack_mods || null, helper_mods: res.helper_mods || null };
      await finishWizardInstanceCreated(res.instance, 'init');
    } catch (e) {
      S.wiz.busy = false;
      S.wiz.error = (e.message || '未知错误') + (e.rolledBack ? '（已确认回滚本次写入）' : '');
      renderWizardResult();
      toast(S.wiz.error, 'error', 5200);
    } finally {
      if (progTimer) clearInterval(progTimer);
    }
  }
  export async function wizRegisterDir() {
    if (S.wiz.busy) return;
    const r = S.wiz.result;
    if (!r) return;
    const nameEl = $('#v7-wiz-reg-name');
    const name = (nameEl ? nameEl.value.trim() : '') || (r.source && r.source.name) || '已有服务器';
    S.wiz.form = { name };
    S.wiz.error = ''; S.wiz.busy = true; renderWizardResult();
    const det = r.detected || {};
    try {
      const res = await apiPost('/api/instances/add', {
        name, dir: (r.source && r.source.path) || '',
        mc: det.mc_version || '',
        loader: det.loader ? `${det.loader} ${det.loader_version || ''}`.trim() : '',
        launch_arg_file: det.win_args_path || '',
        mem_mode: 'manual', mem_gb: 8,
      });
      if (!res || res.ok === false) throw new Error((res && res.error) || '注册失败');
      S.wiz.busy = false;
      S.wiz.success = { type: 'register', instance: res.instance, target_dir: (r.source && r.source.path) || '', extracted: null, warnings: [], next_steps: ['已注册已有目录为实例，未移动/改写目录内任何文件。', '到概览确认启动前检查后再手动启动；首次启动仍由后端校验 Java 与启动参数。'] };
      await finishWizardInstanceCreated(res.instance, 'register');
    } catch (e) {
      S.wiz.busy = false;
      S.wiz.error = '注册失败：' + (e.message || '未知错误');
      renderWizardResult();
      toast(S.wiz.error, 'error', 4600);
    }
  }
