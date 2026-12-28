import { $, $$, STATUS_META, apiPost, countOnlinePlayers, formatUptime, getPrimaryAddressText, openConfirmDialog, rollText, showToast, store, svgIcon } from './01-core-state-ui.js';
import { fetchLogs, fetchPlayers, fetchState, updateTopbarHeading } from './02-theme-data.js';
import { renderInvitePage } from './04-invite.js';
import { renderBackupsPage, renderWorldBanner } from './05-backups.js';
import { syncConfigFromState } from './06-config.js';
import { renderPlayersPage } from './07-players.js';
import { getModDiffTotal } from './08-mods.js';

  /* =========================================================================
   * 9. State 渲染（四态驱动 + 总览 + 环境 + 配置同步）
   * ========================================================================= */
  export function renderState() {
    const st = store.state;
    if (!st) return;

    const status = STATUS_META[st.status] ? st.status : 'stopped';
    const meta = STATUS_META[status];
    const port = st.port || st.props?.['server-port'] || '25565';
    const motd = st.props?.motd || st.instance?.name || '未命名服务器';
    const addrText = getPrimaryAddressText();

    // 1. 根节点四态属性（同时挂 #app 与 html 方便全树样式联动）
    const appEl = $('app');
    if (appEl.getAttribute('data-server-status') !== status) {
      appEl.setAttribute('data-server-status', status);
      document.documentElement.setAttribute('data-server-status', status);
    }

    // 2. 顶栏 / 侧栏 / Hero 状态文本（滚动过渡）
    rollText($('topbar-status-text'), meta.label);
    rollText($('hero-status-text'), meta.label);
    $('sidebar-status-label').textContent = meta.label;
    $('sidebar-status-meta').textContent = `PID ${st.pid ?? '--'} · 端口 ${port}`;
    $('hero-status-desc').textContent = meta.desc;

    // 3. Hero 基础元数据（变化时更新防闪烁）
    const heroMetaSig = `${motd}|${st.pid}|${port}|${addrText}`;
    if (heroMetaSig !== store.sig.heroMeta) {
      store.sig.heroMeta = heroMetaSig;
      $('hero-motd').textContent = motd;
      $('hero-pid').textContent = st.pid ?? '--';
      $('hero-port').textContent = port;
      $('hero-addr').textContent = addrText;
    }

    // 4. 错误横幅
    const errText = (st.error || '').trim();
    const errStrip = $('overview-error');
    if (errText && errText !== store.dismissedError) {
      $('overview-error-msg').textContent = errText;
      errStrip.classList.remove('is-hidden');
    } else {
      errStrip.classList.add('is-hidden');
      if (!errText) store.dismissedError = '';
    }

    // 5. 四态按钮启用/切换 + 内存分段锁定 + 控制台禁用态
    syncServerActionControls(status);

    // 6. 指标卡片（内存 / 时长 / 备份 / 模组）
    if (status === 'running' || status === 'starting' || status === 'stopping') {
      if (st.mem_mb != null && Number.isFinite(Number(st.mem_mb))) {
        const gb = (Number(st.mem_mb) / 1024).toFixed(2);
        rollText($('stat-mem-val'), `${gb} GB`);
        $('stat-mem-sub').textContent = `已用 ${Math.round(Number(st.mem_mb))} MB / 上限 ${store.memGb} GB`;
      } else {
        rollText($('stat-mem-val'), '计算中…');
        $('stat-mem-sub').textContent = `已分配上限 ${store.memGb} GB`;
      }
      rollText($('stat-uptime-val'), formatUptime(st.uptime_s));
      $('stat-uptime-sub').textContent = status === 'running' ? `PID ${st.pid ?? '--'} 运行中` : `${meta.label}…`;
    } else {
      rollText($('stat-mem-val'), '0.00 GB');
      $('stat-mem-sub').textContent = `待启动 · 预设 ${store.memGb} GB`;
      rollText($('stat-uptime-val'), '--:--:--');
      $('stat-uptime-sub').textContent = '服务端已停止';
    }

    // 7. 环境路径区域
    const world = st.world || {};
    const worldLabel = world.exists ? `${world.name || 'world'} (${world.size || '--'})` : `${world.name || 'world'} (未生成)`;
    const envSig = `${worldLabel}|${port}|${st.server_dir}|${st.java_path}`;
    if (envSig !== store.sig.env) {
      store.sig.env = envSig;
      $('env-world-name').textContent = worldLabel;
      $('env-port').textContent = String(port);
      const dirEl = $('env-server-dir');
      dirEl.textContent = st.server_dir || '--';
      dirEl.title = st.server_dir || '';
      const javaEl = $('env-java-path');
      javaEl.textContent = st.java_path || '--';
      javaEl.title = st.java_path || '';
    }

    // 8. 同步关联页面状态
    updateBadgesAndOverviewCounters();
    renderWorldBanner();
    renderInvitePage(false);
    syncConfigFromState(st.props, port);

    // 服务端状态变化时重绘备份恢复按钮与玩家踢出/在线列
    if (store.sig.status !== status) {
      store.sig.status = status;
      renderBackupsPage(true);
      renderPlayersPage(true);
    }

    updateTopbarHeading();
  }

  export function syncServerActionControls(status) {
    const startBtn = $('btn-server-start');
    const stopBtn = $('btn-server-stop');
    const memBtns = $$('#mem-picker [data-mem]');
    const isStopped = status === 'stopped';
    const isRunning = status === 'running';
    const isBusy = store.busy.startStop;

    // 启动按钮在 stopped / starting 显示；停止按钮在 running / stopping 显示
    const showStop = status === 'running' || status === 'stopping';
    startBtn.classList.toggle('is-hidden', showStop);
    stopBtn.classList.toggle('is-hidden', !showStop);

    startBtn.disabled = !isStopped || isBusy;
    stopBtn.disabled = !isRunning || isBusy;

    // 动态更新按钮文案与加载态
    if (status === 'starting') {
      startBtn.classList.add('is-loading');
      startBtn.innerHTML = `${svgIcon('loader', 'gf-icon--md')}<span>启动中…</span>`;
    } else {
      startBtn.classList.remove('is-loading');
      startBtn.innerHTML = `${svgIcon('play', 'gf-icon--md')}<span>启动服务器</span>`;
    }

    if (status === 'stopping') {
      stopBtn.classList.add('is-loading');
      stopBtn.innerHTML = `${svgIcon('loader', 'gf-icon--md')}<span>停止中…</span>`;
    } else {
      stopBtn.classList.remove('is-loading');
      stopBtn.innerHTML = `${svgIcon('stop', 'gf-icon--md')}<span>停止服务器</span>`;
    }

    // 内存分段仅在 stopped 可修改
    memBtns.forEach((b) => {
      b.disabled = !isStopped || isBusy;
      b.classList.toggle('is-active', Number(b.dataset.mem) === store.memGb);
    });

    // 控制台输入与快捷指令仅在 running 可用
    const cmdDisabled = !isRunning;
    const ovInput = $('overview-cmd-input');
    const ovSend = $('btn-overview-cmd-send');
    const logInput = $('logs-cmd-input');
    const logSend = $('btn-logs-send');

    if (ovInput) {
      ovInput.disabled = cmdDisabled;
      ovInput.placeholder = cmdDisabled
        ? '服务器运行中才可发送控制台指令'
        : '输入服务端指令（如 list、save-all、say 准备重启）';
    }
    if (ovSend) ovSend.disabled = cmdDisabled;
    $$('[data-quick-cmd]').forEach((chip) => { chip.disabled = cmdDisabled; });

    if (logInput) {
      logInput.disabled = cmdDisabled;
      logInput.placeholder = cmdDisabled
        ? '服务器未运行，控制台指令输入已禁用'
        : '输入服务端指令并按 Enter 发送（支持上下键历史记录），如 list / save-all';
    }
    if (logSend) logSend.disabled = cmdDisabled;
  }

  export function updateBadgesAndOverviewCounters() {
    // 备份计数
    const backupCount = store.backups.length || store.state?.backup_count || 0;
    const worldSize = store.state?.world?.size || '--';
    $('nav-badge-backups').textContent = String(backupCount);
    rollText($('stat-backups-val'), `${backupCount} 份`);
    $('stat-backups-sub').textContent = `当前世界 ${worldSize}`;

    // 玩家计数（在线 / 总数）
    const online = countOnlinePlayers();
    $('nav-badge-players').textContent = store.state?.status === 'running'
      ? `${online}/${store.players.length}`
      : String(store.players.length);

    // 模组计数
    if (store.mods) {
      const serverCount = store.mods.server_count ?? 0;
      const common = store.mods.common ?? 0;
      const diff = getModDiffTotal(store.mods);
      const badge = $('nav-badge-mods');
      badge.textContent = diff > 0 ? `${diff} 差异` : String(serverCount);
      badge.classList.toggle('gf-nav-badge--warn', diff > 0);

      rollText($('stat-mods-val'), `${serverCount} 个`);
      $('stat-mods-sub').textContent = diff === 0
        ? `双端一致 (${common}/${serverCount})`
        : `存在 ${diff} 项差异，点击核对`;
    }
  }

  /* =========================================================================
   * 10. 服务端启停与控制台指令
   * ========================================================================= */
  export async function startServer() {
    if (store.busy.startStop || store.state?.status !== 'stopped') return;
    store.busy.startStop = true;
    syncServerActionControls(store.state?.status || 'stopped');
    try {
      const _inst = store.state?.instance || {};
      const _payload = (_inst.mem_mode === 'auto') ? {} : { mem_gb: store.memGb };
      await apiPost('/api/server/start', _payload);
      showToast(`正在以 ${store.memGb} GB 内存启动服务端…`, 'info');
      await fetchState();
      fetchLogs();
    } catch (err) {
      showToast(`启动失败：${err.message}`, 'error', 4200);
    } finally {
      store.busy.startStop = false;
      syncServerActionControls(store.state?.status || 'stopped');
    }
  }

  export async function stopServer() {
    if (store.busy.startStop || store.state?.status !== 'running') return;
    const online = countOnlinePlayers();
    const ok = await openConfirmDialog({
      title: '确认停止服务器',
      message: online > 0
        ? `当前仍有 ${online} 名玩家在线，停止将先保存世界再断开所有连接。确定要停止服务端吗？`
        : '将向服务端发送安全关闭指令并保存当前世界进度，确定要停止服务器吗？',
      target: `PID ${store.state?.pid ?? '--'} · ${store.state?.instance?.name || store.state?.props?.motd || '当前服务器'}`,
      confirmText: '确认停止',
      cancelText: '继续运行',
      tone: 'danger',
    });
    if (!ok) return;

    store.busy.startStop = true;
    syncServerActionControls(store.state?.status || 'running');
    try {
      await apiPost('/api/server/stop', {});
      showToast('已发送停止指令，正在保存世界…', 'warn');
      await fetchState();
    } catch (err) {
      showToast(`停止失败：${err.message}`, 'error', 4200);
    } finally {
      store.busy.startStop = false;
      syncServerActionControls(store.state?.status || 'running');
    }
  }

  export async function sendServerCommand(rawCmd, sourceInput = null) {
    const command = String(rawCmd || '').trim().replace(/^\/+/, '');
    if (!command) return;
    if (store.state?.status !== 'running') {
      showToast('服务端未运行，无法发送指令', 'warn');
      return;
    }

    try {
      await apiPost('/api/server/command', { command });
      if (store.cmdHistory[store.cmdHistory.length - 1] !== command) {
        store.cmdHistory.push(command);
        if (store.cmdHistory.length > 50) store.cmdHistory.shift();
      }
      store.cmdHistoryIdx = store.cmdHistory.length;

      if (sourceInput) sourceInput.value = '';
      showToast(`已发送指令：${command}`, 'ok', 2000);
      window.setTimeout(() => {
        fetchLogs();
        if (command === 'list' || command.startsWith('op ') || command.startsWith('deop ') || command.startsWith('whitelist ')) {
          fetchPlayers();
        }
      }, 450);
    } catch (err) {
      showToast(`指令发送失败：${err.message}`, 'error');
    }
  }

  export async function openLocalDirectory(what) {
    const labelMap = { server: '服务端目录', backups: '备份目录', config: '配置目录' };
    try {
      await apiPost('/api/open', { what });
      showToast(`已打开${labelMap[what] || '本地目录'}`, 'info', 2000);
    } catch (err) {
      showToast(`打开目录失败：${err.message}`, 'error');
    }
  }
