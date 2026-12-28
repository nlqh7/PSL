import { $, S, STATUS_LABEL, curInst, esc, icon, instList, isFailed, memStatus, startBlockReason, statusOf } from './01-core-state.js';

  /* ---------------- 全部实例页 ---------------- */
  export function renderInstances(force = false) {
    const host = $('#view-instances');
    if (!host) return;
    const list = instList();
    const cur = curInst();
    const stStatus = statusOf();
    const failed = isFailed();
    const ms = memStatus();
    const portCount = {};
    list.forEach((x) => { const p = String(x.port || ''); if (p) portCount[p] = (portCount[p] || 0) + 1; });
    const sig = JSON.stringify([
      S.view === 'instances', list.map((x) => [x.id, x.name, x.pack, x.mc, x.loader, x.dir, x.port, x.mem_mode, x.mem_gb, x.backup_interval_min, x.backup_keep, x.pre_start, x.post_stop]),
      cur && cur.id, cur && cur.mem_recommended_gb, stStatus, failed, S.busy.start, S.busy.stop, S.busy.switch, S.settings && S.settings.server_dir,
      (S.st && S.st.instances || []).map((x) => [x.id, x.exists]), ms && [ms.avail_gb, ms.total_gb, ms.load_pct],
    ]);
    if (!force && sig === S.instSig) return;
    S.instSig = sig;

    const rows = list.map((x) => {
      const isCur = !!(cur && x.id === cur.id);
      const meta = (S.st && S.st.instances || []).find((m) => m.id === x.id);
      const missing = meta && meta.exists === false;
      const port = String(x.port || '');
      const conflict = port && (portCount[port] || 0) > 1;
      const others = conflict ? list.filter((o) => o.id !== x.id && String(o.port || '') === port).map((o) => o.name || o.id) : [];
      const memTxt = x.mem_mode === 'auto'
        ? `内存：自动${isCur && cur.mem_recommended_gb ? `（当前估算 ${cur.mem_recommended_gb} GB）` : '（切换后计算建议值）'}`
        : `内存：手动 ${x.mem_gb || 0} GB`;
      const schedTxt = Number(x.backup_interval_min) > 0 ? `定时备份每 ${x.backup_interval_min} 分钟（保留 ${x.backup_keep || 10} 份）` : '定时备份未开启';
      const statusDot = isCur ? (failed ? 'failed' : stStatus === 'unknown' ? 'unknown' : stStatus) : 'unknown';
      const isBusyNow = ['starting', 'running', 'stopping'].includes(stStatus);
      return `<div class="v7-inst-row ${isCur ? 'is-cur' : ''}">
        <div class="v7-inst-row-main">
          <div class="v7-inst-row-title">
            <span class="v7-dot" data-st="${esc(statusDot)}" aria-hidden="true"></span>
            <span>${esc(x.name || x.id)}</span>
            ${isCur ? '<span class="v7-tag is-accent">当前实例</span>' : ''}
            ${isCur ? `<span class="v7-tag ${failed ? 'is-danger' : ''}">${esc(failed ? '启动失败' : STATUS_LABEL[stStatus] || '未知状态')}</span>` : ''}
            ${missing ? '<span class="v7-tag is-danger">目录不存在</span>' : ''}
            ${conflict ? `<span class="v7-tag is-warn">端口冲突</span>` : ''}
          </div>
          <div class="v7-inst-row-meta">${esc([x.pack, x.mc ? 'MC ' + x.mc : '', x.loader, x.dir].filter(Boolean).join(' · ') || '未填写版本与目录信息')}</div>
          <div class="v7-inst-row-facts">
            <span class="${conflict ? 'is-warn' : ''}">端口 ${esc(port || '未知')}${conflict ? `（与 ${esc(others.join('、'))} 冲突）` : ''}</span>
            <span>${esc(memTxt)}</span>
            <span>${esc(schedTxt)}</span>
          </div>
        </div>
        <div class="v7-inst-row-acts">
          ${isCur ? `
            <button type="button" class="gf-btn gf-btn--ghost gf-btn--sm" data-v7-act="nav" data-view="overview">启动页</button>
            ${stStatus === 'running' ? `<button type="button" class="gf-btn gf-btn--ghost gf-btn--sm" data-v7-act="stop" ${S.busy.stop ? 'disabled' : ''}>停止</button>` : ''}
            ${stStatus === 'stopped' && !missing ? `<button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-v7-act="start" ${S.busy.start || startBlockReason(x) ? 'disabled' : ''} title="${esc(startBlockReason(x) || '启动当前实例')}">启动</button>` : ''}
          ` : `
            <button type="button" class="gf-btn gf-btn--secondary gf-btn--sm" data-v7-act="select-instance" data-inst="${esc(x.id)}" ${isBusyNow ? `disabled title="请先停止当前实例再切换"` : ''}>设为当前</button>
            ${!missing && (stStatus === 'stopped' || stStatus === 'running') ? `<button type="button" class="gf-btn gf-btn--primary gf-btn--sm" data-v7-act="switch-start" data-inst="${esc(x.id)}" ${S.busy.start || S.busy.switch ? 'disabled' : ''} title="${stStatus === 'running' ? '先优雅停止当前实例，再切换并启动此实例' : '切换当前实例并启动'}">${stStatus === 'running' ? '停止当前并启动' : '切换并启动'}</button>` : ''}
          `}
          <button type="button" class="gf-btn gf-btn--ghost gf-btn--sm" data-v7-act="edit-instance" data-inst="${esc(x.id)}">编辑</button>
          ${isCur ? '' : `<button type="button" class="gf-btn gf-btn--ghost gf-btn--sm" data-v7-act="remove-instance" data-inst="${esc(x.id)}" ${isBusyNow ? 'disabled title="请先停止当前实例再删除"' : ''}>删除</button>`}
        </div>
      </div>`;
    }).join('');

    host.innerHTML = `<div class="v7-stack">
      <div class="v7-pagebar">
        <div class="v7-pagebar-t"><h2>全部实例</h2><span>${list.length} 个实例 · 同一时间运行一个</span></div>
        <div class="v7-action-row">
          <button type="button" class="gf-btn gf-btn--primary" data-v7-act="open-wizard">${icon('plus')}<span>导入服务器包</span></button>
          <button type="button" class="gf-btn gf-btn--secondary" data-v7-act="open-add">手动添加</button>
          <button type="button" class="gf-btn gf-btn--ghost gf-btn--icon" data-v7-act="retry-fetch" title="刷新列表">${icon('refresh')}</button>
        </div>
      </div>
      <div class="v7-card">
        <div class="v7-card-head">
          <h3 class="v7-card-title">实例列表</h3>
        </div>
        <div class="v7-inst-list">
          ${rows || '<div class="v7-logbox-empty">还没有实例，点击右上角「导入服务器包」添加。</div>'}
        </div>
      </div>
      ${!(S.caps && S.caps.instance_isolation)
        ? '<div class="v7-warn-strip">后端实例隔离未启用：目录与全局设置不一致的实例已停用启动，重启客户端后端后解锁。</div>'
        : ''}
    </div>`;
  }
