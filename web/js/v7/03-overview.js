import { OVERVIEW_GEAR_SVG } from '../icons/icons.js';
import { $, $$, MEM_PRESETS, S, STATUS_LABEL, curInst, esc, fmtUptime, icon, instList, isFailed, memStatus, metaLine, primaryAddr, selectedMem, serverDirMismatch, startBlockReason, statusOf, usableInfo } from './01-core-state.js';
import { computeChecks, logTailHtml } from './02-checks.js';

  /* ---------------- 概览渲染 ---------------- */
  export function renderHome(force = false) {
    const host = $('#v7-home');
    if (!host) return;

    if (S.apiError) {
      const sig0 = 'offline|' + S.apiError + '|' + (curInst() && curInst().id) + '|' + (S.st && S.st.status);
      if (!force && sig0 === S.homeSig) return;
      S.homeSig = sig0;
      host.innerHTML = `<div class="v7-stack">${renderOffline()}</div>`;
      return;
    }
    if (!S.st) return;

    const list = instList();
    const ui = usableInfo();
    let html = '';
    let sig = '';

    if (!list.length || !ui.inst) {
      sig = 'onboard|' + list.length;
      html = renderOnboard();
    } else if (!ui.ok && ui.reason === 'missing') {
      const inst = ui.inst;
      sig = ['missing', inst.id, inst.name, inst.dir, S.st.server_dir].join('|');
      html = `
        <div class="v7-hero" data-st="failed">
          <div class="v7-hero-main">
            <div class="v7-hero-top"><span class="v7-badge"><span class="v7-dot"></span>目录缺失</span><span class="v7-scope-tag">当前实例</span></div>
            <h2 class="v7-hero-name">${esc(inst.name || '未命名实例')}</h2>
            <p class="v7-hero-meta">${esc(metaLine(inst))}</p>
            <p class="v7-hero-desc"><b>服务端目录不存在：</b>${esc(inst.dir || S.st.server_dir || '路径未返回')}</p>
            <p class="v7-hero-meta">目录可能被移动、重命名或删除。请修改实例目录，或导入一个新的服务端目录；在没有有效目录前，其它页面不可用。</p>
          </div>
          <div class="v7-hero-actions">
            <div class="v7-action-row">
              <button type="button" class="gf-btn gf-btn--primary v7-primary-btn" data-v7-act="edit-instance" data-inst="${esc(inst.id || '')}">修改实例设置</button>
              <button type="button" class="gf-btn gf-btn--secondary" data-v7-act="open-add">新建 / 导入实例</button>
              <button type="button" class="gf-btn gf-btn--ghost" data-v7-act="nav" data-view="instances">全部实例</button>
            </div>
            <div class="v7-action-hint">修改只影响实例配置路径，不会改动磁盘上的服务器文件。</div>
          </div>
        </div>`;
    } else {
      const inst = ui.inst;
      const status = statusOf();
      const failed = isFailed();
      const checks = computeChecks(inst, status);
      sig = JSON.stringify([
        status, failed, S.st.error || '', S.st.diagnosis || null, S.st.pid, inst.id, inst.name, inst.pack, inst.mc, inst.loader, inst.dir, inst.port,
        inst.mem_mode, inst.mem_gb, inst.mem_recommended_gb, inst.mods_count, inst.backup_interval_min, inst.backup_keep,
        selectedMem(inst), S.st.world, S.st.addresses, S.st.port, S.st.server_dir, S.st.java_path,
        S.st.props && S.st.props['online-mode'], S.st.props && S.st.props['server-port'], Object.keys(S.st.props || {}).length,
        S.backups.length, S.backups[0] && S.backups[0].name,
        S.mods ? [S.mods.server_count, S.mods.client_count, S.mods.common, S.mods.only_client && S.mods.only_client.length, S.mods.only_server && S.mods.only_server.length, S.mods.size_diff && S.mods.size_diff.length, S.mods.client_exists, S.mods.server_dir] : null,
        S.players ? S.players.map((p) => [p.name, !!p.online]) : null,
        (memStatus() && memStatus().avail_gb != null) ? Math.round(Number(memStatus().avail_gb)) : null,
        instList().map((x) => [x.id, x.name, x.port]),
        S.st.java ? [S.st.java.status, S.st.java.major] : null,
        S.settings && S.settings.server_dir,
        !!(S.caps && S.caps.instance_isolation),
        S.busy.start, S.busy.stop, S.busy.backup, S.actionError, S.logs ? S.logs.length : null, S.logs ? S.logs[S.logs.length - 1] : '', S.logsErr,
      ]);

      if (status === 'unknown') html = renderUnknown(inst);
      else if (failed) html = renderFailed(inst, checks);
      else if (status === 'starting' || status === 'stopping') html = renderTransition(inst, status);
      else if (status === 'running') html = renderRunning(inst, checks);
      else html = renderStopped(inst, checks);
    }

    if (!force && sig === S.homeSig) { updateLive(); return; }
    S.homeSig = sig;

    const active = document.activeElement;
    let restoreKey = null;
    if (active && host.contains(active)) {
      restoreKey = active.id || active.getAttribute('data-v7-act');
      if (restoreKey === 'nav' || restoreKey === 'start' || restoreKey === 'stop' || restoreKey === 'backup-now' || restoreKey === 'open-add' || restoreKey === 'edit-instance') {
        restoreKey += '|' + (active.getAttribute('data-view') || '') + '|' + (active.getAttribute('data-inst') || '');
      }
    }
    host.innerHTML = `<div class="v7-stack">${html}</div>`;
    if (restoreKey) {
      const cand = $$('[data-v7-act]', host).find((b) => {
        let k = b.id || b.getAttribute('data-v7-act');
        if (['nav', 'start', 'stop', 'backup-now', 'open-add', 'edit-instance'].includes(k)) k += '|' + (b.getAttribute('data-view') || '') + '|' + (b.getAttribute('data-inst') || '');
        return k === restoreKey;
      });
      if (cand && !cand.disabled) cand.focus({ preventScroll: true });
    }
    updateLive();
  }

  export function renderOffline() {
    const inst = curInst();
    let last = '无可用记录';
    if (S.st) {
      if (isFailed()) last = '启动失败 / 异常退出（已过期）';
      else last = (STATUS_LABEL[S.st.status] || '未知状态') + '（已过期）';
    }
    return `<div class="v7-hero" data-st="offline">
      <div class="v7-hero-main">
        <div class="v7-hero-top"><span class="v7-badge" role="alert"><span class="v7-dot"></span>后端失联</span><span class="v7-scope-tag">状态未知</span></div>
        <h2 class="v7-hero-name">无法连接本地后端服务</h2>
        <p class="v7-hero-meta">${inst ? esc(`当前实例：${inst.name || '未命名实例'}`) : '尚未读取到实例信息'}</p>
        <p class="v7-hero-desc"><b>错误：</b>${esc(S.apiError || '请求失败')}</p>
        <p class="v7-hero-meta">连接恢复前无法确认服务端是否仍在运行，因此已停用启动、停止、备份与切换操作，界面不会把当前状态当作“已停止”。上次成功读取：${esc(last)}。</p>
      </div>
      <div class="v7-hero-actions">
        <div class="v7-action-row">
          <button type="button" class="gf-btn gf-btn--primary v7-primary-btn" data-v7-act="retry-fetch">${icon('refresh')}<span>重新连接</span></button>
          <button type="button" class="gf-btn gf-btn--secondary" data-v7-act="nav" data-view="logs">查看本地日志页</button>
        </div>
        <div class="v7-action-hint">请确认本地后端进程仍在运行（默认仅监听 127.0.0.1）；恢复前不要重复启动服务器。</div>
      </div>
    </div>`;
  }
  export function renderUnknown(inst) {
    return `<div class="v7-hero" data-st="unknown">
      <div class="v7-hero-main">
        <div class="v7-hero-top"><span class="v7-badge" role="alert"><span class="v7-dot"></span>状态未知</span><span class="v7-scope-tag">当前实例</span>${heroSwitchBtn()}</div>
        <h2 class="v7-hero-name">${esc(inst.name || '未命名实例')}</h2>
        <p class="v7-hero-meta">${esc(metaLine(inst))}</p>
        <p class="v7-hero-desc"><b>后端返回了无法识别的状态：</b>${esc(String((S.st && S.st.status) || '空'))}</p>
        <p class="v7-hero-meta">为避免误操作，当前不把未知状态当作“已停止”，已停用启动/停止/备份操作；请刷新状态或重启本地客户端后端后再试。</p>
      </div>
      <div class="v7-hero-actions">
        <div class="v7-action-row">
          <button type="button" class="gf-btn gf-btn--primary v7-primary-btn" data-v7-act="retry-fetch">${icon('refresh')}<span>重新检测状态</span></button>
          <button type="button" class="gf-btn gf-btn--secondary" data-v7-act="nav" data-view="logs">查看日志</button>
          <button type="button" class="gf-btn gf-btn--ghost" data-v7-act="edit-instance" data-inst="${esc(inst.id || '')}">实例设置</button>
        </div>
        <div class="v7-action-hint">状态未知期间不会提供启动按钮，避免重复启动或误操作正在运行的服务器。</div>
      </div>
    </div>`;
  }

  export function renderOnboard() {
    return `
      <div class="v7-onboard">
        <div class="v7-hero" data-st="global">
          <div class="v7-hero-main">
            <div class="v7-hero-top"><span class="v7-badge"><span class="v7-dot"></span>尚无实例</span><span class="v7-scope-tag">全局</span></div>
            <h2 class="v7-hero-name">还没有可用的服务器实例</h2>
            <p class="v7-hero-desc">PSL（个人服务器启动器）用于管理本机的多个 Minecraft 服务端。先导入一个已有的服务端目录，就可以在这里启动、备份世界并邀请朋友联机。</p>
          </div>
          <div class="v7-hero-actions">
            <div class="v7-action-row">
              <button type="button" class="gf-btn gf-btn--primary v7-primary-btn" data-v7-act="open-wizard">${icon('plus')}<span>拖入 / 选择服务器包</span></button>
              <button type="button" class="gf-btn gf-btn--secondary" data-v7-act="open-add">手动填写已有目录</button>
              <button type="button" class="gf-btn gf-btn--ghost" data-v7-act="retry-fetch">刷新列表</button>
            </div>
            <div class="v7-action-hint">拖入服务器包 ZIP 或已有服务端目录做只读识别；自动下载整合包与远程联机穿透尚未实现。</div>
          </div>
        </div>
        <div class="v7-onboard-steps">
          <div class="v7-step"><b><i>1</i>准备服务端目录</b><p>目录里应包含服务端 mods、server.properties 等文件，与整合包服务端结构一致。</p></div>
          <div class="v7-step"><b><i>2</i>导入并命名</b><p>填写本机服务端目录、整合包、MC 版本、加载器与内存策略，保存为实例。</p></div>
          <div class="v7-step"><b><i>3</i>启动并邀请</b><p>在概览确认启动前检查后启动；运行后从联机页复制局域网地址发给朋友。</p></div>
        </div>
        <div class="v7-note"><b>说明：</b>当前是本地单机运行模式：同一时间只运行一个实例，切换实例前需先停止当前服务器；远程联机穿透、整合包自动分发均未实现。</div>
      </div>`;
  }

  export function memRiskState(inst) {
    const ms = memStatus();
    if (!ms) return null;
    const avail = Number(ms.avail_gb);
    const total = Number(ms.total_gb);
    if (!Number.isFinite(avail)) return null;
    const val = inst.mem_mode === 'auto' ? Number(inst.mem_recommended_gb) : selectedMem(inst);
    if (!Number.isFinite(val) || val <= 0) return null;
    // 只有分配量超过整机物理内存、或比当前可用多出 2GB 以上才标警示；少量差额交给 Windows 缓存释放
    if (val > total + 0.5 || val > avail + 2) {
      return inst.mem_mode === 'auto' ? { mode: 'auto', rec: val, avail } : { mode: 'manual', sel: val, avail };
    }
    return null;
  }
  export function memAlertHtml(inst) {
    const risk = memRiskState(inst);
    if (!risk) return '';
    if (risk.mode === 'auto') {
      return `<div class="v7-mem-alert" role="alert">
        <span class="v7-mem-alert-text">自动估算约 ${esc(risk.rec)} GB，本机当前可用仅 ${esc(risk.avail)} GB：可能启动失败或被系统终止。</span>
        <span class="v7-mem-alert-acts"><button type="button" class="v7-linkbtn" data-v7-act="edit-instance" data-inst="${esc(inst.id)}">改为手动内存</button></span>
      </div>`;
    }
    const cands = MEM_PRESETS.filter((g) => g <= risk.avail).sort((a, b) => b - a);
    const suggestion = cands[0];
    return `<div class="v7-mem-alert" role="alert">
      <span class="v7-mem-alert-text">已选 ${esc(risk.sel)} GB，但本机当前可用仅 ${esc(risk.avail)} GB：选择高于可用量，启动可能失败或被系统终止。</span>
      <span class="v7-mem-alert-acts">
        ${suggestion ? `<button type="button" class="v7-linkbtn" data-v7-act="set-mem-explicit" data-mem="${suggestion}">改用 ${suggestion} GB</button>` : ''}
        <button type="button" class="v7-linkbtn" data-v7-act="focus-mem">调整内存</button>
      </span>
    </div>`;
  }
  export function memBoxHtml(inst) {
    const risk = memRiskState(inst);
    const warnCls = risk ? ' is-warn' : '';
    if (inst.mem_mode === 'auto') {
      const rec = Number(inst.mem_recommended_gb);
      return `<div class="v7-mem-box${warnCls}">
        <span class="v7-mem-box-label">启动内存（JVM）</span>
        <div class="v7-mem-auto"><b>自动分配${Number.isFinite(rec) && rec > 0 ? ' · 建议 ' + rec + ' GB' : ''}</b><small>PCL 同款算法，按模组数与可用内存估算</small></div>
      </div>`;
    }
    const sel = selectedMem(inst);
    const presets = Array.from(new Set([...MEM_PRESETS, sel])).sort((a, b) => a - b);
    const dis = S.busy.start || statusOf() !== 'stopped';
    return `<div class="v7-mem-box${warnCls}">
      <span class="v7-mem-box-label" id="v7-mem-label">启动内存（JVM · 手动）</span>
      <div class="v7-mem-seg" role="group" aria-labelledby="v7-mem-label">
        ${presets.map((g) => `<button type="button" data-v7-act="set-mem" data-mem="${g}" class="${g === sel ? 'is-active' : ''}" aria-pressed="${g === sel}" ${dis ? 'disabled' : ''}>${g} GB</button>`).join('')}
      </div>
    </div>`;
  }

  export function heroSwitchBtn() {
    if (!instList().length) return '';
    return `<button type="button" class="v7-switch-inline" data-v7-act="toggle-menu" title="切换查看其它实例；不会停止后台运行中的服务器（运行/启动/停止中需先停止当前实例才能切换）">${icon('overview', 'gf-icon gf-icon--sm')}<span>切换实例 ▾</span></button>`;
  }
  export function heroEmblemHtml() {
    return '';
  }

  export function heroMetaChipsHtml(inst) {
    const parts = [];
    if (inst.mc) parts.push(`MC ${esc(inst.mc)}`);
    if (inst.loader) parts.push(esc(inst.loader));
    if (inst.port) parts.push(`端口 ${esc(inst.port)}`);
    if (inst.pack) parts.push(`包 ${esc(inst.pack)}`);
    return parts.length ? `<div class="v7-hero-meta-text">${parts.join('<span class="v7-meta-dot">·</span>')}</div>` : '';
  }

  export function javaKpiHtml() {
    const ji = (S.st && S.st.java) || null;
    if (!ji) return `<div class="v7-kpi"><span>Java 运行时</span><b class="is-muted">未探测</b></div>`;
    if (ji.status === 'ok') {
      const cls = ji.match === false ? 'is-warn' : ji.match === true ? 'is-ok' : '';
      const tail = ji.match === true ? ' ✓' : ji.match === false ? ' !' : '';
      return `<div class="v7-kpi"><span>Java 运行时</span><b class="${cls}">Java ${esc(ji.major ?? ji.version)}${tail}</b></div>`;
    }
    const cls = (ji.status === 'missing' || ji.status === 'unconfigured') ? 'is-warn' : 'is-muted';
    const txt = ji.status === 'missing' ? '文件缺失' : ji.status === 'unconfigured' ? '未配置' : '未验证';
    return `<div class="v7-kpi"><span>Java 运行时</span><b class="${cls}">${txt}</b></div>`;
  }
  export function actionErrorHtml() {
    if (!S.actionError) return '';
    return `<div class="v7-warn-strip" role="alert">${icon('alert', 'gf-icon gf-icon--sm')}<span>${esc(S.actionError)}</span><button type="button" class="gf-btn gf-btn--ghost gf-btn--sm" data-v7-act="dismiss-action-error">关闭</button></div>`;
  }

  function riskModIconHtml(r) {
    const letter = (r.zh || r.display || '?').trim().slice(0, 1);
    return `<span class="v7-risk-icwrap"><span class="v7-risk-ic-fb" aria-hidden="true">${esc(letter)}</span>${r.icon ? `<img class="v7-risk-ic" src="${esc(r.icon)}" alt="" loading="lazy" onerror="this.remove()" />` : ''}</span>`;
  }
  function riskModListHtml(list, showBulk) {
    const rows = list.map((r) => {
      const main = r.zh && r.display && r.zh !== r.display
        ? `<b>${esc(r.zh)}</b><span class="v7-risk-pipe">|</span><span class="v7-risk-en">${esc(r.display)}</span>`
        : `<b>${esc(r.zh || r.display)}</b>`;
      return `<div class="v7-risk-row">
        ${riskModIconHtml(r)}
        <div class="v7-risk-info">
          <div class="v7-risk-title">${main}${r.version ? `<span class="v7-risk-ver">${esc(r.version)}</span>` : ''}</div>
          <div class="v7-risk-meta"><span class="v7-risk-why">${esc(r.why)}</span><code class="v7-risk-file" title="${esc(r.file)}">${esc(r.file)}</code></div>
        </div>
        <div class="v7-risk-acts">
          <button type="button" class="gf-btn gf-btn--ghost gf-btn--sm" data-v7-act="find-risk-mod" data-q="${esc(r.query)}" title="在模组管理里筛选出这个模组（可查看详情或禁用）">去模组页查看</button>
          <button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" data-v7-act="move-client-mod-one" data-file="${esc(r.file)}" title="只移动这一个文件到 mods_disabled，可恢复不删除">移入禁用目录</button>
        </div>
      </div>`;
    }).join('');
    const foot = showBulk ? `<div class="v7-risk-footer"><button type="button" class="gf-btn gf-btn--ghost gf-btn--sm" data-v7-act="move-client-mods">全部移入 mods_disabled</button><span>只移动不删除，可在「模组管理 → 已禁用」恢复</span></div>` : '';
    return `<div class="v7-risk-list">${rows}</div>${foot}`;
  }
  export function checkItemHtml(it) {
    const isRisk = Array.isArray(it.riskItems) && it.riskItems.length > 0;
    const isHintFold = isRisk && !!it.hintOnly;
    const ic = it.status === 'ok' ? '✓' : it.status === 'warn' ? '!' : 'i';
    let riskHtml = '';
    if (isRisk) {
      riskHtml = isHintFold
        ? `<details class="v7-risk-fold"><summary>展开看这 ${it.riskItems.length} 个文件的图标、名称和单独处理按钮</summary>${riskModListHtml(it.riskItems, true)}</details>`
        : riskModListHtml(it.riskItems, false);
    } else if (it.chips && it.chips.length) {
      riskHtml = `<div class="v7-check-chips">${it.chips.map((c) => `<code class="v7-code-chip">${esc(c)}</code>`).join('')}</div>`;
    }
    const actionBtn = it.action && !isHintFold
      ? (isRisk ? '' : `<button type="button" class="v7-check-link" data-v7-act="${esc(it.action.act)}" ${it.action.view ? `data-view="${esc(it.action.view)}"` : ''} ${it.action.inst ? `data-inst="${esc(it.action.inst)}"` : ''}>${esc(it.action.label)}</button>`)
      : '';
    const bulkBtn = isRisk && !isHintFold && it.action
      ? `<div class="v7-risk-footer"><button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" data-v7-act="move-client-mods">${esc(it.action.label)}</button><span>只移动到禁用目录，不删除</span></div>`
      : '';
    return `<div class="v7-check" data-status="${esc(it.status)}">
      <span class="v7-check-ic" aria-hidden="true">${ic}</span>
      <div class="v7-check-body">
        <div class="v7-check-top">
          <span class="v7-check-label">${esc(it.label)}</span>
          <span class="v7-check-state">${esc(it.chip)}</span>
        </div>
        <p class="v7-check-text">${esc(it.text)}</p>
        ${riskHtml}
        ${actionBtn}
        ${bulkBtn}
      </div>
    </div>`;
  }
  export function checksHtml(items) {
    // 只有确认会影响启动/正在发生的问题才标橙色（warn）；文件名猜测等参考提示不进警告
    const hard = items.filter((i) => i.status === 'warn');
    const hints = items.filter((i) => i.hintOnly);
    const rest = items.filter((i) => i.status !== 'warn' && !i.hintOnly);
    if (hard.length) {
      const otherCount = items.length - hard.length;
      return `<div class="v7-card v7-issues-card">
        <div class="v7-card-head">
          <div><h3 class="v7-card-title">${icon('alert', 'gf-icon gf-icon--sm')}<span>启动前需要处理的问题</span></h3></div>
          <span class="v7-tag is-warn">${hard.length} 项实际问题</span>
        </div>
        <div class="v7-checks-grid">${hard.map(checkItemHtml).join('')}</div>
        <details class="v7-checks-done"><summary>其余 ${otherCount} 项正常或参考提示（点击展开）</summary><div class="v7-checks-grid">${hints.map(checkItemHtml).join('')}${rest.map(checkItemHtml).join('')}</div></details>
      </div>`;
    }
    const hintNote = hints.length ? ` · 另有 ${hints.reduce((n, h) => n + (h.riskItems ? h.riskItems.length : 1), 0)} 个文件名猜测提示已收起（不是报错）` : '';
    return `<div class="v7-ready-card">
      <div class="v7-ready-main">
        <span class="v7-ready-ic" aria-hidden="true">✓</span>
        <div class="v7-ready-text"><b>环境正常，可以直接启动</b><span>没有检测到会影响启动的实际错误${hintNote}</span></div>
      </div>
      <details class="v7-ready-more"><summary>查看检查明细与参考提示</summary><div class="v7-checks-grid">${hints.map(checkItemHtml).join('')}${rest.map(checkItemHtml).join('')}</div></details>
    </div>`;
  }

  /* PCL 风启动舞台：一张干净风景大图 + 左下服务器名/必要信息 + 右下一个超大操作按钮；其余设置收进实例设置弹窗 */
  function stageAlertHtml(inst, checks, block, failed) {
    if (failed) {
      const st = S.st || {};
      const diag = st.diagnosis;
      const rawMsg = String(st.error || '').trim().split('\n')[0].slice(0, 140);
      const title = diag ? `上次未能正常启动：${diag.title}` : '上次未能正常启动或意外退出';
      const acts = diag && Array.isArray(diag.actions) ? diag.actions.slice(0, 2) : [];
      const actBtns = acts.map((a) => `<button type="button" class="v7-pbtn" data-v7-act="diag-action" data-diag-act="${esc(a.id)}">${esc(a.label)}</button>`).join('');
      return `<div class="v7-launch-alert" data-tone="danger">
        <div class="v7-launch-alert-main"><b>${esc(title)}</b>${rawMsg && (!diag || !String(diag.summary || '').includes(rawMsg.slice(0, 30))) ? `<span>${esc(rawMsg)}</span>` : (diag && diag.summary ? `<span>${esc(diag.summary)}</span>` : '')}</div>
        <div class="v7-launch-alert-acts">
          ${actBtns}
          <button type="button" class="v7-pbtn v7-pbtn--blue" data-v7-act="open-logs-mode" data-mode="plain">看中文报错原因</button>
        </div>
      </div>`;
    }
    const hard = (checks || []).filter((c) => c.status === 'warn');
    if (!hard.length && !block) {
      if (S.actionError) {
        return `<div class="v7-launch-alert" data-tone="warn"><div class="v7-launch-alert-main"><b>${esc(S.actionError)}</b></div><div class="v7-launch-alert-acts"><button type="button" class="v7-pbtn" data-v7-act="dismiss-action-error">关闭</button></div></div>`;
      }
      return '';
    }
    const items = hard.length ? hard : [{ label: '暂时无法启动', chip: '', text: block, action: { label: '环境设置', act: 'open-env' } }];
    return `<div class="v7-launch-alert" data-tone="warn">
      ${items.slice(0, 2).map((h) => `<div class="v7-launch-alert-row">
        <div class="v7-launch-alert-main"><b>${esc(h.label)}${h.chip && h.chip !== '需注意' ? ` · ${esc(h.chip)}` : ''}</b><span>${esc(h.text.length > 90 ? h.text.slice(0, 90) + '…' : h.text)}</span></div>
        ${h.action ? `<button type="button" class="v7-pbtn" data-v7-act="${esc(h.action.act)}" ${h.action.view ? `data-view="${esc(h.action.view)}"` : ''} ${h.action.inst ? `data-inst="${esc(h.action.inst)}"` : ''}>${esc(h.action.label)}</button>` : ''}
      </div>`).join('')}
      ${hard.length > 2 ? `<div class="v7-launch-alert-more">另有 ${hard.length - 2} 项提示，可在「实例设置」中查看处理。</div>` : ''}
    </div>`;
  }

  function launchStageHtml(inst, mode, checks = []) {
    const failed = mode === 'failed';
    const running = mode === 'running';
    const busyState = mode === 'starting' || mode === 'stopping';
    const st = S.st || {};
    const statusLabel = failed ? '启动异常' : running ? '运行中' : mode === 'starting' ? '正在启动' : mode === 'stopping' ? '正在关闭' : '已停止';
    const statusTone = running ? 'ok' : failed ? 'danger' : busyState ? 'info' : 'muted';
    const port = (inst.port || st.port || (st.props && st.props['server-port']) || '').toString();
    const meta = [inst.pack, inst.mc ? `MC ${inst.mc}` : '', inst.loader, port ? `端口 ${port}` : ''].filter(Boolean).join(' · ');
    const versionSub = [inst.mc ? `MC ${inst.mc}` : '', inst.loader].filter(Boolean).join(' · ') || '未选择版本';
    const addr = primaryAddr();
    const addrText = addr ? `${addr.ip}:${addr.port}` : '';
    const block = startBlockReason(inst);

    let leftExtra = '';
    if (running) {
      const online = S.players ? S.players.filter((p) => p && p.online) : null;
      leftExtra = `
        <div class="v7-launch-addr">
          <span class="v7-launch-addr-label">朋友连接地址</span>
          <code>${esc(addrText || '未检测到局域网 IP')}</code>
          <button type="button" class="v7-pbtn v7-pbtn--blue" data-v7-act="copy" data-v7-text="${esc(addrText)}" ${!addr ? 'disabled' : ''}>复制地址</button>
          <button type="button" class="v7-pbtn" data-v7-act="nav" data-view="invite">发给朋友</button>
        </div>
        <div class="v7-launch-live">已运行 <b data-v7-live="uptime">${esc(fmtUptime(st.uptime_s))}</b><span>·</span>在线 <b data-v7-live="online">${online ? online.length : '—'}</b> 人<span>·</span>内存占用 <b data-v7-live="mem">${st.mem_mb != null ? esc((Number(st.mem_mb) / 1024).toFixed(1) + ' GB') : '—'}</b></div>`;
    } else if (busyState) {
      leftExtra = `<div class="v7-launch-progress" role="progressbar" aria-label="${statusLabel}"><i></i></div>
        <div class="v7-launch-live">${mode === 'starting' ? `正在加载模组与世界存档（已等待 <b data-v7-live="elapsed">0</b> 秒）` : '正在保存世界数据并安全退出，请稍候…'}</div>`;
    }

    const alertHtml = (mode === 'stopped' || failed) ? stageAlertHtml(inst, checks, block, failed) : '';

    let mainBtn = '';
    if (running) {
      mainBtn = `<button type="button" class="v7-big-start v7-big-start--stop" data-v7-act="stop" ${S.busy.stop ? 'disabled' : ''}>
        <span class="v7-big-start-label">${S.busy.stop ? '正在停止…' : '停止服务器'}</span>
        <span class="v7-big-start-sub">安全关闭并保存世界</span>
      </button>`;
    } else if (busyState) {
      mainBtn = `<button type="button" class="v7-big-start" disabled>
        <span class="v7-big-start-label">${mode === 'starting' ? '正在启动…' : '正在停止…'}</span>
        <span class="v7-big-start-sub">${esc(versionSub)}</span>
      </button>`;
    } else {
      mainBtn = `<button type="button" class="v7-big-start" data-v7-act="start" ${block || S.busy.start ? 'disabled' : ''}>
        <span class="v7-big-start-label">${S.busy.start ? '正在启动…' : failed ? '重新启动' : '启动服务器'}</span>
        <span class="v7-big-start-sub">${esc(versionSub)}</span>
      </button>`;
    }

    const rightHtml = `<div class="v7-launch-btnline">${mainBtn}
      <button type="button" class="v7-launch-gear" data-v7-act="edit-instance" data-inst="${esc(inst.id)}" ${busyState ? 'disabled' : ''} aria-label="实例设置" title="实例设置">
        ${OVERVIEW_GEAR_SVG}
      </button></div>`;

    const infoInner = `${leftExtra}${alertHtml}`;
    return `
      <div class="v7-launch-stage" data-st="${esc(mode)}">
        <div class="v7-launch-bottom">
          ${infoInner ? `<div class="v7-launch-info">${infoInner}</div>` : ''}
          <div class="v7-launch-action">${rightHtml}</div>
        </div>
      </div>`;
  }

  export function renderStopped(inst, checks) {
    return launchStageHtml(inst, 'stopped', checks);
  }


  export function buildDiagnosisSummary() {
    const st = S.st || {};
    const inst = st.instance || {};
    const diag = st.diagnosis || null;
    const clean = (x) => String(x == null ? '' : x)
      .replace(/[A-Za-z]:[\\/][^\s"'<>|]+/g, '[本机路径]')
      .replace(/\b(?:\d{1,3}\.){3}\d{1,3}\b/g, '[IP]')
      .replace(/token\s*[:=]\s*\S+/gi, 'token=[已隐去]');
    const lines = [
      '【PSL 排障摘要】（已脱敏：本机路径/IP/token）',
      `实例：${inst.name || '未命名'} | 整合包：${inst.pack || '未填写'} | MC ${inst.mc || '未知'} | 加载器：${inst.loader || '未知'}`,
      `状态：${st.status || '未知'} | 后端错误：${clean(st.error || '无')}`,
      `Java：${clean(st.java_path || '未配置')}`,
      `模组数：${inst.mods_count != null ? inst.mods_count : '未知'}`,
      diag ? `本地诊断：${diag.code} / ${diag.title} — ${diag.summary}` : '本地诊断：未命中已知规则',
    ];
    if (diag && Array.isArray(diag.evidence) && diag.evidence.length) {
      lines.push('诊断证据：', ...diag.evidence.map((x) => '  ' + clean(x)));
    }
    const tail = (Array.isArray(S.logs) ? S.logs : []).slice(-15).map(clean);
    if (tail.length) lines.push('最近日志（最多15行）：', ...tail);
    return lines.join('\n');
  }

  export function renderFailed(inst, checks) {
    return launchStageHtml(inst, 'failed', checks);
  }

  export function renderTransition(inst, status) {
    return launchStageHtml(inst, status === 'stopping' ? 'stopping' : 'starting', []);
  }

  /* 运行中换成干净的运行面板（停止态保留风景启动页） */
  function runningPanelHtml(inst) {
    const st = S.st || {};
    const addr = primaryAddr();
    const addrText = addr ? `${addr.ip}:${addr.port}` : '';
    const port = (inst.port || st.port || (st.props && st.props['server-port']) || '').toString();
    const meta = [inst.pack, inst.mc ? `MC ${inst.mc}` : '', inst.loader, port ? `端口 ${port}` : ''].filter(Boolean).join(' · ');
    const maxPlayers = (st.props && st.props['max-players']) || '—';
    const online = S.players ? S.players.filter((p) => p && p.online) : null;
    const onlineCount = online ? online.length : 0;
    const backupsCount = (S.backups && S.backups.length) || st.backup_count || 0;
    const worldSize = st.world && st.world.size ? st.world.size : '未知';
    const otherAddrs = (st.addresses || []).filter((a) => a && a.ip && (!addr || `${a.ip}:${a.port}` !== addrText));

    return `
      <div class="v7-rpanel">
        <section class="v7-rcard v7-rhead">
          <div class="v7-rhead-id">
            <div class="v7-rhead-titlerow">
              <h2>${esc(inst.name || '未命名服务器')}</h2>
              <span class="v7-inline-st" data-tone="ok" role="status"><i></i>运行中</span>
            </div>
            <div class="v7-rmeta">${esc(meta)}</div>
          </div>
          <div class="v7-rhead-acts">
            <button type="button" class="v7-pbtn v7-rbtn-lg" data-v7-act="edit-instance" data-inst="${esc(inst.id)}">实例设置</button>
            <button type="button" class="v7-pbtn v7-pbtn--red v7-rbtn-lg" data-v7-act="stop" ${S.busy.stop ? 'disabled' : ''}>${S.busy.stop ? '正在停止…' : '停止服务器'}</button>
          </div>
        </section>

        <section class="v7-rmetrics">
          <div class="v7-rmetric"><small>在线玩家</small><b><span data-v7-live="online">${onlineCount}</span><em> / ${esc(maxPlayers)}</em></b></div>
          <div class="v7-rmetric"><small>运行时长</small><b data-v7-live="uptime">${esc(fmtUptime(st.uptime_s))}</b></div>
          <div class="v7-rmetric"><small>内存占用</small><b data-v7-live="mem">${st.mem_mb != null ? esc((Number(st.mem_mb) / 1024).toFixed(2) + ' GB') : '—'}</b></div>
          <div class="v7-rmetric"><small>世界数据 · 历史备份</small><b class="v7-rm-sm">${esc(worldSize)} · ${esc(String(backupsCount))} 份</b></div>
        </section>

        <div class="v7-rgrid">
          <section class="v7-rcard v7-rjoin">
            <div class="v7-rcard-head">
              <h3>联机与玩家</h3>
              <button type="button" class="v7-rlink" data-v7-act="nav" data-view="invite">生成邀请卡</button>
            </div>
            <div class="v7-raddr-box">
              <div class="v7-raddr-label">朋友连接地址（局域网）</div>
              <div class="v7-raddr-row">
                <code>${esc(addrText || '未检测到局域网 IP')}</code>
                <button type="button" class="v7-pbtn v7-pbtn--blue" data-v7-act="copy" data-v7-text="${esc(addrText)}" ${!addr ? 'disabled' : ''}>复制地址</button>
              </div>
            </div>
            <p class="v7-rhint">把地址发给朋友，对方在游戏里点「多人游戏 → 直接连接」粘贴即可加入。</p>
            ${otherAddrs.length ? `<div class="v7-ralt"><span>其它网卡</span>${otherAddrs.map((a) => `<button type="button" class="v7-ralt-btn" data-v7-act="copy" data-v7-text="${esc(`${a.ip}:${a.port || port}`)}" title="点击复制">${esc(`${a.ip}:${a.port || port}`)}</button>`).join('')}</div>` : ''}
            <div class="v7-rsep"></div>
            <div class="v7-rsubhead">在线玩家 <span>${onlineCount} 人</span></div>
            ${online && online.length
              ? `<div class="v7-rchips">${online.map((p) => `<span class="v7-rpchip"><i></i>${esc(p.name || '未知')}</span>`).join('')}</div>`
              : '<div class="v7-remp">暂无玩家在线</div>'}
            <div class="v7-rquick">
              <button type="button" class="v7-pbtn" data-v7-act="backup-now" ${S.busy.backup ? 'disabled' : ''}>${S.busy.backup ? '备份中…' : '立即备份'}</button>
              <button type="button" class="v7-pbtn" data-v7-act="nav" data-view="backups">世界与备份</button>
              <button type="button" class="v7-pbtn" data-v7-act="nav" data-view="mods">模组管理</button>
            </div>
          </section>

          <section class="v7-rcard v7-rlogcard">
            <div class="v7-rcard-head">
              <h3>实时运行日志</h3>
              <div class="v7-rhead-links">
                <button type="button" class="v7-rlink" data-v7-act="refresh-logs">刷新</button>
                <button type="button" class="v7-rlink" data-v7-act="open-logs-mode" data-mode="raw">完整日志</button>
              </div>
            </div>
            <div class="v7-rlogwrap">${logTailHtml(8)}</div>
          </section>
        </div>
      </div>`;
  }

  export function renderRunning(inst, checks) {
    return runningPanelHtml(inst);
  }

  export function updateLive() {
    const st = S.st;
    if (!st) return;
    const up = fmtUptime(st.uptime_s);
    $$('[data-v7-live="uptime"]').forEach((el) => { if (el.textContent !== up) el.textContent = up; });
    const memTxt = st.mem_mb != null && Number.isFinite(Number(st.mem_mb)) ? (Number(st.mem_mb) / 1024).toFixed(2) + ' GB' : '未知';
    $$('[data-v7-live="mem"]').forEach((el) => { if (el.textContent !== memTxt) el.textContent = memTxt; });
    const elEl = $('[data-v7-live="elapsed"]');
    if (elEl) {
      const sec = st.uptime_s != null && Number.isFinite(Number(st.uptime_s)) ? Math.max(0, Math.floor(Number(st.uptime_s))) : null;
      const txt = sec == null ? '未知' : String(sec);
      if (elEl.textContent !== txt) elEl.textContent = txt;
    }
    const onlineEl = $('[data-v7-live="online"]');
    if (onlineEl && S.players) onlineEl.textContent = String(S.players.filter((p) => p && p.online).length);
    const lb = $('.v7-rlogwrap .v7-logbox');
    if (lb && !lb.matches(':hover')) lb.scrollTop = lb.scrollHeight;
  }
