import { $, S, apiPost, curInst, instList, selectedMem, startBlockReason, statusOf, toast, usableInfo } from './01-core-state.js';
import { renderHome } from './03-overview.js';
import { clientModRisks } from './02-checks.js';
import { renderInstances } from './04-instances.js';
import { closeMenu, navTo, renderChrome } from './05-chrome-nav.js';
import { closeInstanceModal, formError } from './06-instance-dialog.js';
import { askConfirm } from './08-dialogs.js';
import { loadLogsTail, loadSecondary, pollOnce, refreshCore, renderAll } from './12-boot.js';

  /* ---------------- 动作 ---------------- */
  export async function doAcceptEula() {
    const inst = curInst();
    if (!inst) { toast('当前没有有效实例', 'warn'); return; }
    const ok = await askConfirm({
      title: '同意 Minecraft EULA',
      message: `将向当前实例（${inst.name || inst.id}）的 eula.txt 写入 eula=true。请确认你已阅读并同意 https://aka.ms/MinecraftEULA 。此操作只改 eula 行，不会改动其它配置。`,
      okText: '同意并写入 eula.txt',
      cancelText: '暂不同意',
      tone: 'primary',
    });
    if (!ok) return;
    if (S.busy.eula) return;
    S.busy.eula = true;
    try {
      const res = await apiPost('/api/eula/accept', {});
      if (res && res.ok === false) throw new Error(res.error || '写入失败');
      toast(res && res.already ? 'eula.txt 已经是 eula=true，无需重复写入' : '已写入 eula=true，现在可以启动服务器', 'ok');
    } catch (e) {
      toast('写入 EULA 失败：' + (e.message || '未知错误'), 'error', 4600);
    } finally {
      S.busy.eula = false;
      await refreshCore();
      renderAll(true);
    }
  }

  export async function doMoveClientMods(onlyNames) {
    if (S.busy.mods) return;
    if (S.apiError) { toast('后端失联，无法移动模组', 'error'); return; }
    const allRisks = clientModRisks();
    const risks = Array.isArray(onlyNames) && onlyNames.length
      ? allRisks.filter((n) => onlyNames.includes(n))
      : allRisks;
    if (!risks.length) { toast('所选文件已不在服务端 mods 中，请刷新查看', 'info'); return; }
    const single = risks.length === 1;
    const ok = await askConfirm({
      title: single ? '移入禁用目录（可恢复）？' : '移动疑似客户端模组？',
      message: `将把以下文件从 mods 移到 mods_disabled（只移动、不删除，可在模组管理「已禁用」里随时恢复）：\n${risks.join('\n')}\n\n判断仅按文件名启发式，请确认它确实不在服务端使用；服务器运行中会被后端拒绝。`,
      okText: single ? '移入禁用目录' : `移入 ${risks.length} 个文件`,
      cancelText: '取消',
      tone: 'primary',
    });
    if (!ok) return;
    S.busy.mods = true;
    try {
      const res = await apiPost('/api/mods/move-disabled', { names: risks });
      if (res && res.ok === false) throw new Error(res.error || '移动失败');
      toast(`已移入 mods_disabled：${(res.moved || []).join('、')}`, 'ok', 4600);
      S.homeSig = '';
    } catch (e) {
      toast('移动失败：' + (e.message || '未知错误'), 'error', 4800);
    } finally {
      S.busy.mods = false;
      await refreshCore();
      await loadSecondary(true);
      renderAll(true);
    }
  }

  export async function doStart() {
    if (S.busy.start) return;
    if (S.apiError) { toast('后端失联，状态未知，无法启动', 'error'); return; }
    const ui = usableInfo();
    if (!ui.ok || !ui.inst) { toast('当前没有可启动的实例', 'warn'); return; }
    const inst = ui.inst;
    const status = statusOf();
    if (status === 'unknown') { toast('当前状态未知，不能启动（避免重复启动）', 'warn'); return; }
    if (status !== 'stopped') { toast('当前状态不是已停止，不能重复启动', 'warn'); return; }
    const block = startBlockReason(inst);
    if (block) { toast(block, 'error', 4600); return; }
    S.busy.start = true;
    S.actionError = '';
    renderHome(true); renderChrome(); renderInstances();
    try {
      const payload = inst.mem_mode === 'auto' ? {} : { mem_gb: selectedMem(inst) };
      const res = await apiPost('/api/server/start', payload);
      if (res && res.ok === false) throw new Error(res.error || '启动失败');
      toast(inst.mem_mode === 'auto' ? '已发送启动请求（自动分配内存）' : `已发送启动请求（${selectedMem(inst)} GB）`, 'ok');
    } catch (e) {
      S.actionError = '启动失败：' + (e.message || '未知错误');
      toast(S.actionError, 'error', 4800);
    } finally {
      S.busy.start = false;
      await refreshCore();
      const stNow = S.st && S.st.status;
      if (stNow === 'starting' || stNow === 'stopping' || (stNow === 'stopped' && S.st && S.st.error)) {
        await loadLogsTail();
      }
      renderAll(true);
      setTimeout(() => pollOnce(true), 500);
    }
  }

  export async function doStop() {
    if (S.busy.stop) return;
    if (S.apiError) { toast('后端失联，状态未知，无法发送停止请求', 'error'); return; }
    if (statusOf() !== 'running') { toast('只有运行中的服务器可以停止', 'warn'); return; }
    const inst = curInst() || {};
    const online = S.players ? S.players.filter((p) => p && p.online).length : null;
    const ok = await askConfirm({
      title: '停止服务器？',
      message: `将向「${inst.name || '当前实例'}」发送安全关闭请求并保存世界进度${online ? `，当前 ${online} 名在线玩家会被断开` : ''}。`,
      okText: '停止服务器',
      cancelText: '继续运行',
      tone: 'danger',
    });
    if (!ok) return;
    S.busy.stop = true;
    S.actionError = '';
    renderHome(true); renderChrome(); renderInstances();
    try {
      const res = await apiPost('/api/server/stop', {});
      if (res && res.ok === false) throw new Error(res.error || '停止失败');
      toast('停止请求已完成', 'ok');
    } catch (e) {
      S.actionError = '停止失败：' + (e.message || '未知错误');
      toast(S.actionError, 'error', 4600);
    } finally {
      S.busy.stop = false;
      await refreshCore();
      await loadSecondary();
      renderAll(true);
    }
  }

  export async function doBackup() {
    if (S.busy.backup) return;
    if (S.apiError) { toast('后端失联，无法备份世界', 'error'); return; }
    S.busy.backup = true;
    renderHome(true); renderChrome();
    try {
      const res = await apiPost('/api/backup/create', {});
      if (res && res.ok === false) throw new Error(res.error || '备份失败');
      toast(`世界备份已创建：${res.name || ''}${res.size ? '（' + res.size + '）' : ''}`, 'ok', 3600);
      await loadSecondary(true);
    } catch (e) {
      toast('备份失败：' + e.message, 'error', 4600);
    } finally {
      S.busy.backup = false;
      renderHome(true); renderChrome();
    }
  }

  export async function doCleanMemory() {
    if (S.busy.clean) return;
    if (S.apiError) { toast('后端失联，无法执行内存清理', 'error'); return; }
    S.busy.clean = true;
    renderChrome(true);
    try {
      const res = await apiPost('/api/memory/clean', {});
      if (res && res.ok === false) throw new Error(res.error || '清理失败');
      toast(`内存清理完成：释放 ${res.freed_mb ?? '未知'} MB（处理 ${res.processes ?? '未知'} 个进程，负载 ${res.load_pct ?? '未知'}%）`, 'ok', 4200);
      await refreshCore();
    } catch (e) {
      toast('清理内存失败：' + e.message, 'error', 4200);
    } finally {
      S.busy.clean = false;
      renderAll(true);
    }
  }

  export async function doCopy(text, okMsg) {
    if (!text) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(text);
      else {
        const ta = document.createElement('textarea');
        ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
      }
      toast(okMsg || `已复制：${text}`, 'ok', 2000);
    } catch (e) {
      toast('复制失败，请手动选择文本复制', 'warn');
    }
  }

  export async function doSelectInstance(id) {
    if (S.apiError) { toast('后端失联，状态未知，暂不能切换实例', 'error'); return; }
    if (['starting', 'running', 'stopping'].includes(statusOf())) { toast('当前实例运行/切换中，请先停止后再切换查看实例', 'warn'); return; }
    try {
      const res = await apiPost('/api/instances/select', { id });
      if (res && res.ok === false) { toast(res.error || '切换实例失败', 'error', 4000); return; }
      closeMenu();
      S.selMem = {};
      S.actionError = '';
      S.homeSig = '';
      S.instSig = '';
      toast('已切换当前实例', 'ok');
      await refreshCore();
      await loadSecondary(true);
      const ui2 = usableInfo();
      if (!ui2.ok && S.view !== 'overview' && S.view !== 'instances') {
        navTo('overview');
      } else {
        renderAll(true);
      }
      if (window.GearForge && typeof window.GearForge.refreshAll === 'function') window.GearForge.refreshAll(false);
    } catch (e) {
      toast('切换实例失败：' + e.message, 'error', 4200);
    }
  }

  export async function doSwitchStart(id) {
    if (S.apiError) { toast('后端失联，状态未知，暂不能切换实例', 'error'); return; }
    if (S.busy.start || S.busy.switch) return;
    const target = instList().find((x) => x.id === id);
    if (!target) { toast('实例不存在', 'warn'); return; }
    const cur = curInst() || {};
    const curStatus = statusOf();
    if (cur && target.id === cur.id) { toast('已经是当前实例，请直接点击启动', 'info'); return; }
    if (['starting', 'stopping', 'unknown'].includes(curStatus)) {
      toast('当前实例正在启动/停止或状态未知，请稍候再切换', 'warn', 3600);
      return;
    }
    const running = curStatus === 'running';
    const online = S.players ? S.players.filter((p) => p && p.online).length : null;
    const ok = await askConfirm({
      title: '切换并启动？',
      message: running
        ? `将先向当前实例「${cur.name || cur.id}」发送安全关闭请求并等待退出${online ? `（当前 ${online} 名在线玩家会被断开）` : ''}，随后切换并启动「${target.name || target.id}」。`
        : `将切换当前实例到「${target.name || target.id}」并启动服务器。`,
      okText: running ? '停止当前并启动' : '切换并启动',
      cancelText: '取消',
      tone: running ? 'danger' : 'primary',
    });
    if (!ok) return;
    S.busy.switch = true;
    S.actionError = '';
    renderHome(true); renderChrome(); renderInstances();
    try {
      const payload = { id };
      if (target.mem_mode !== 'auto' && Number(target.mem_gb) > 0) payload.mem_gb = Number(target.mem_gb);
      const res = await apiPost('/api/instances/switch-start', payload);
      if (res && res.ok === false) throw new Error(res.error || '切换启动失败');
      S.selMem = {};
      S.homeSig = '';
      S.instSig = '';
      toast(`已切换到「${target.name || target.id}」并发送启动请求`, 'ok', 3600);
      await refreshCore();
      await loadSecondary(true);
      navTo('overview');
      renderAll(true);
      setTimeout(() => pollOnce(true), 500);
    } catch (e) {
      S.actionError = '切换启动失败：' + (e.message || '未知错误');
      toast(S.actionError, 'error', 4800);
      await refreshCore();
      renderAll(true);
    } finally {
      S.busy.switch = false;
      renderHome(true); renderChrome(); renderInstances();
    }
  }

  export async function doRemoveInstance(id) {
    const inst = instList().find((x) => x.id === id);
    const ok = await askConfirm({
      title: '删除实例配置？',
      message: `将删除实例「${inst ? inst.name || inst.id : id}」的配置记录；不会删除磁盘上的服务端目录、世界或备份文件。`,
      okText: '删除实例配置',
      cancelText: '取消',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      const res = await apiPost('/api/instances/remove', { id });
      if (res && res.ok === false) { toast(res.error || '删除失败', 'error', 4000); return; }
      toast('已删除实例配置', 'ok');
      await refreshCore();
      renderAll(true);
    } catch (e) { toast('删除失败：' + e.message, 'error', 4200); }
  }

  export async function submitInstanceForm(e) {
    e.preventDefault();
    const dlg = $('#v7-inst-dialog');
    if (!dlg) return;
    const mode = dlg.dataset.mode || 'add';
    const editId = dlg.dataset.editId || '';
    const val = (id) => ($(id) ? $(id).value.trim() : '');
    const dir = val('#v7-f-dir');
    if (!dir) { formError('请填写服务端目录路径。', $('#v7-f-dir')); return; }
    const payload = {
      name: val('#v7-f-name') || '新服务器',
      dir,
      client_mods_dir: val('#v7-f-cmods'),
      pack: val('#v7-f-pack'),
      mc: val('#v7-f-mc'),
      loader: val('#v7-f-loader'),
      mem_mode: $('#v7-f-memmode').value === 'auto' ? 'auto' : 'manual',
      mem_gb: Math.max(1, Math.min(64, Number($('#v7-f-memgb').value) || 8)),
      backup_interval_min: Math.max(0, Math.min(1440, Math.floor(Number($('#v7-f-biv').value) || 0))),
      backup_keep: Math.max(1, Math.min(100, Math.floor(Number($('#v7-f-bkeep').value) || 10))),
      pre_start: val('#v7-f-pre'),
      post_stop: val('#v7-f-post'),
    };
    const saveBtn = $('#v7-form-save');
    if (saveBtn) saveBtn.disabled = true;
    try {
      if (mode === 'edit') {
        const res = await apiPost('/api/instances/update', { id: editId, ...payload });
        if (res && res.ok === false) throw new Error(res.error || '保存失败');
        toast('实例设置已保存', 'ok');
        closeInstanceModal();
        S.homeSig = ''; S.instSig = '';
        await refreshCore();
        renderAll(true);
      } else {
        const res = await apiPost('/api/instances/add', payload);
        if (res && res.ok === false) throw new Error(res.error || '添加失败');
        const newId = res.instance && res.instance.id;
        let selected = false;
        if (newId && statusOf() === 'stopped') {
          try {
            const r2 = await apiPost('/api/instances/select', { id: newId });
            selected = !!(r2 && r2.ok !== false);
          } catch (e2) {}
        }
        closeInstanceModal();
        S.selMem = {}; S.homeSig = ''; S.instSig = '';
        toast(selected ? '已添加并切换为新实例' : '已添加实例配置（未切换当前实例）', 'ok', 3600);
        await refreshCore();
        await loadSecondary(true);
        renderAll(true);
        if (selected && window.GearForge && typeof window.GearForge.refreshAll === 'function') window.GearForge.refreshAll(false);
      }
    } catch (err) {
      formError(err.message || '操作失败');
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  }
