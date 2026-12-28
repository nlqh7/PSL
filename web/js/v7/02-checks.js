import { $, S, esc, instList, isFailed, memStatus, parseBool, samePath, selectedMem, serverDirMismatch } from './01-core-state.js';

  /* ---------------- 疑似纯客户端模组（优先用后端扫描结果，旧后端回退本地文件名启发式） ---------------- */
  const CLIENT_MOD_HINTS = ['iris', 'sodium', 'oculus', 'rubidium', 'embeddium', 'optifine', 'xaero', 'journeymap', 'dynamicfps', 'entityculling'];
  export function clientModRisks() {
    if (S.mods && Array.isArray(S.mods.client_mod_risks)) return S.mods.client_mod_risks.map(String);
    const names = ((S.mods && S.mods.server_list) || []).map((x) => String((x && x.name) || ''));
    return names.filter((n) => CLIENT_MOD_HINTS.some((h) => n.toLowerCase().includes(h)));
  }

  /* 已知识别规则：把 jar 文件名关联到可读中文/英文名与触发原因（即使 jar 内无图标也能一眼认出） */
  const CLIENT_MOD_KNOWN = [
    { re: /xaero.*worldmap|xaerosworldmap|xaeroworldmap/i, zh: 'Xaero 的世界地图', display: "Xaero's World Map", query: 'xaeroworldmap', why: '地图渲染模组，客户端使用' },
    { re: /xaero.*minimap|xaeros_minimap|xaerominimap/i, zh: 'Xaero 的小地图', display: "Xaero's Minimap", query: 'xaerominimap', why: '小地图模组，一般装在玩家客户端' },
    { re: /iris/i, zh: 'Iris 光影加载器', display: 'Iris Shaders', query: 'iris', why: '光影渲染模组，仅支持玩家客户端' },
    { re: /sodium/i, zh: '钠（Sodium）', display: 'Sodium', query: 'sodium', why: '渲染优化模组，仅支持玩家客户端' },
    { re: /oculus/i, zh: 'Oculus 光影加载器', display: 'Oculus', query: 'oculus', why: 'Forge 光影模组，仅支持玩家客户端' },
    { re: /embeddium|rubidium/i, zh: '渲染优化（Embeddium/Rubidium）', display: 'Embeddium / Rubidium', query: 'embeddium', why: '客户端渲染优化模组' },
    { re: /optifine/i, zh: 'OptiFine 高清修复', display: 'OptiFine', query: 'optifine', why: '高清修复/光影客户端模组' },
    { re: /journeymap/i, zh: '旅行地图（JourneyMap）', display: 'JourneyMap', query: 'journeymap', why: '地图模组，按文件名命中提示' },
    { re: /entityculling/i, zh: '实体渲染剔除（Entity Culling）', display: 'Entity Culling', query: 'entityculling', why: '客户端渲染剔除优化' },
    { re: /dynamicfps/i, zh: 'Dynamic FPS 动态帧率', display: 'Dynamic FPS', query: 'dynamicfps', why: '客户端帧率优化模组' },
  ];
  export function clientModRiskDetails() {
    const entries = (S.mods && Array.isArray(S.mods.entries)) ? S.mods.entries : [];
    return clientModRisks().map((file) => {
      const low = file.toLowerCase();
      const hit = CLIENT_MOD_KNOWN.find((k) => k.re.test(file)) || null;
      const ent = entries.find((e) => String(e.server_name || '') === file || String(e.name || '') === file) || null;
      const zh = (ent && ent.zh) || (hit && hit.zh) || '';
      const display = (ent && ent.display) || (hit && hit.display) || file.replace(/\.jar$/i, '');
      const qOverride = hit ? ({ 'Xaero 的世界地图': 'worldmap', 'Xaero 的小地图': 'minimap' }[hit.zh] || '') : '';
      const query = qOverride || (hit && hit.query) || (ent && ent.mod_id) || file.split('-')[0].split('_')[0] || display;
      const why = (hit && hit.why) || '文件名命中客户端模组关键字，建议核对';
      return {
        file,
        zh,
        display,
        version: (ent && ent.version) || '',
        icon: (ent && ent.icon) || '',
        query: String(query || '').trim() || low.replace(/\.jar$/, ''),
        why,
      };
    });
  }

  /* ---------------- 准备检查（真实数据推导，不虚构验证） ---------------- */
  export function computeChecks(inst, status) {
    const items = [];
    const st = S.st || {};
    const props = st.props || {};
    const propKeys = Object.keys(props).filter((k) => props[k] != null && props[k] !== '');
    const java = st.java_path || '';

    items.push({
      label: '服务端目录',
      status: 'ok',
      chip: '已配置',
      text: inst.dir || st.server_dir || '已配置（路径未返回）',
      action: { label: '实例设置', act: 'edit-instance', inst: inst.id },
    });

    const ji = st.java || null;
    if (ji && ji.status === 'ok') {
      const ver = ji.version || ('主版本 ' + (ji.major ?? '未知'));
      if (ji.required_major && ji.match === false) {
        items.push({
          label: 'Java 运行时',
          status: 'warn',
          chip: '版本不匹配',
          text: `当前 Java ${ver}（主版本 ${ji.major ?? '未知'}）低于实例推断的 MC ${inst.mc || '未知'} 所需 Java ${ji.required_major}；请到环境设置切换匹配的 Java 21/17/8。`,
          action: { label: '配置 Java 路径（全局）', act: 'open-env' },
        });
      } else if (ji.required_major && ji.match === true) {
        items.push({
          label: 'Java 运行时',
          status: 'ok',
          chip: '版本匹配',
          text: `Java ${ver}（主版本 ${ji.major}）匹配实例推断的 MC ${inst.mc} 所需 Java ${ji.required_major}；可执行性仍由后端启动时校验。`,
          action: { label: '配置 Java 路径（全局）', act: 'open-env' },
        });
      } else {
        items.push({
          label: 'Java 运行时',
          status: 'info',
          chip: '已探测',
          text: `${ji.detail || ('Java ' + ver)}（无法推断实例 MC 版本所需的 Java 主版本）`,
          action: { label: '配置 Java 路径（全局）', act: 'open-env' },
        });
      }
    } else if (ji && (ji.status === 'missing' || ji.status === 'unconfigured')) {
      items.push({
        label: 'Java 运行时',
        status: 'warn',
        chip: ji.status === 'missing' ? '文件不存在' : '未配置',
        text: `${java || '未设置 Java 路径'}：${ji.detail || '后端启动时会拒绝'}。请到环境设置修改 Java 路径。`,
        action: { label: '配置 Java 路径（全局）', act: 'open-env' },
      });
    } else {
      items.push({
        label: 'Java 运行时',
        status: java ? 'info' : 'warn',
        chip: java ? '未验证' : '缺失',
        text: java ? `${java}（未探测到版本；${(ji && ji.detail) || '仅确认已配置路径，可执行性由后端在启动时校验'}）` : '未设置 Java 路径，启动会被后端拒绝。',
        action: { label: '配置 Java 路径（全局）', act: 'open-env' },
      });
    }

    if (propKeys.length) {
      const online = parseBool(props['online-mode']);
      const portTxt = props['server-port'] || st.port || '未知';
      items.push({
        label: '服务器配置',
        status: 'ok',
        chip: '已读取',
        text: `server.properties：端口 ${portTxt} · 正版验证 ${online === true ? '开启' : online === false ? '关闭' : '未知'}`,
        action: { label: '打开服务器设置', act: 'nav', view: 'config' },
      });
    } else {
      items.push({
        label: '服务器配置',
        status: 'info',
        chip: '未读取',
        text: '未读取到 server.properties 内容，可能目录为空或尚未生成；启动前请确认配置文件存在。',
        action: { label: '打开服务器设置', act: 'nav', view: 'config' },
      });
    }

    const world = st.world || {};
    if (world.exists) {
      items.push({
        label: '世界数据',
        status: 'ok',
        chip: '已存在',
        text: `${world.name || 'world'} · ${world.size || '大小未知'}${world.mtime ? ' · 更新于 ' + world.mtime : ''}`,
        action: { label: '世界与备份', act: 'nav', view: 'backups' },
      });
    } else {
      items.push({
        label: '世界数据',
        status: 'info',
        chip: '未知',
        text: `尚未检测到世界「${world.name || 'world'}」；首次启动时由服务端生成，或确认 level-name 配置。`,
        action: { label: '打开服务器设置', act: 'nav', view: 'config' },
      });
    }

    const mc = Number(inst.mods_count);
    const modCountTxt = Number.isFinite(mc) ? `${mc} 个 .jar` : '未知';
    if (S.mods) {
      const m = S.mods;
      const expectedDir = inst.dir || st.server_dir;
      if (m.server_dir && expectedDir && !samePath(m.server_dir, (expectedDir.replace(/[\\/]+$/, '') + '/mods'))) {
        items.push({
          label: '模组与客户端比对',
          status: 'info',
          chip: '无法确认',
          text: `后端返回的模组目录（${m.server_dir}）与当前实例目录不一致，比对结果可能不属于此实例；请以「模组与整合包」页展示的目录为准。`,
          action: { label: '查看模组与整合包', act: 'nav', view: 'mods' },
        });
      } else if (!m.client_exists) {
        items.push({
          label: '模组与客户端比对',
          status: 'info',
          chip: '无法比对',
          text: `服务端检测到 ${modCountTxt}；未找到客户端 mods 目录${m.client_dir ? '：' + m.client_dir : ''}。`,
          action: { label: '模组与整合包', act: 'nav', view: 'mods' },
        });
      } else {
        const diff = (m.only_client || []).length + (m.only_server || []).length + (m.size_diff || []).length;
        items.push({
          label: '模组与客户端比对',
          status: 'ok',
          chip: diff === 0 ? '一致' : `${diff} 项差异`,
          text: `服务端 ${m.server_count ?? 0} 个 · 客户端 ${m.client_count ?? 0} 个 · 一致 ${m.common ?? 0} 个${diff ? '（差异多数是一边多装的地图/服务端工具，不影响开服，详情见模组页）' : ''}`,
          action: { label: '查看明细', act: 'nav', view: 'mods' },
        });
      }
    } else {
      items.push({
        label: '模组与客户端比对',
        status: 'info',
        chip: '未知',
        text: `服务端检测到 ${modCountTxt}；模组比对接口暂不可用或尚未返回。`,
        action: { label: '模组与整合包', act: 'nav', view: 'mods' },
      });
    }

    const riskItems = clientModRiskDetails();
    if (riskItems.length) {
      const stErr = `${st.error || ''} ${st.diagnosis ? `${st.diagnosis.code || ''} ${st.diagnosis.title || ''} ${st.diagnosis.summary || ''}` : ''}`;
      const confirmedClientModErr = isFailed() && /Invalid dist DEDICATED_SERVER|Attempted to load class .*client|Only supported on client|client_mod/i.test(stErr);
      if (confirmedClientModErr) {
        items.push({
          label: '客户端模组相关报错',
          status: 'warn',
          chip: '报错相关',
          text: `刚才的启动/运行报错命中了客户端模组加载失败，下面这些文件名匹配客户端模组，建议优先核对并移出服务端：`,
          riskItems,
          action: { label: '全部移入 mods_disabled', act: 'move-client-mods' },
        });
      } else {
        items.push({
          label: '模组文件名参考提示',
          status: 'info',
          hintOnly: true,
          chip: '非报错 · 可忽略',
          text: `有 ${riskItems.length} 个文件名里带小地图/渲染优化等字眼（按文件名猜的，不代表服务端会出错）。没报错时不用管；想核对图标、版本或单独移出再展开。`,
          riskItems,
        });
      }
    }

    const ms = memStatus();
    const totalGb = ms ? Number(ms.total_gb) : NaN;
    if (inst.mem_mode === 'auto') {
      const rec = Number(inst.mem_recommended_gb);
      if (ms && Number.isFinite(rec) && rec > 0) {
        const veryLow = Number.isFinite(totalGb) && rec > totalGb;
        const avail = Number(ms.avail_gb);
        const tight = Number.isFinite(avail) && rec > avail + 2;
        items.push({
          label: '内存分配',
          status: veryLow ? 'warn' : 'ok',
          chip: veryLow ? '超物理内存' : tight ? '可用偏紧' : `约 ${rec} GB`,
          text: `自动模式按模组数估算约 ${rec} GB；本机当前可用 ${ms.avail_gb ?? '—'} / 总计 ${ms.total_gb ?? '—'} GB。Windows 缓存内存会自动让出，开服时按实际占用分配，不需要提前凑够空内存。`,
          action: { label: '实例设置', act: 'edit-instance', inst: inst.id },
        });
      } else {
        items.push({
          label: '内存分配',
          status: 'info',
          chip: '未知',
          text: '自动内存模式；本机可用内存或建议值暂未返回。',
          action: { label: '实例设置', act: 'edit-instance', inst: inst.id },
        });
      }
    } else {
      const sel = selectedMem(inst);
      const avail = ms ? Number(ms.avail_gb) : null;
      const veryHigh = Number.isFinite(totalGb) && sel > totalGb;
      items.push({
        label: '内存分配',
        status: veryHigh ? 'warn' : 'ok',
        chip: veryHigh ? '超物理内存' : `手动 ${sel} GB`,
        text: `手动选择 ${sel} GB；本机当前可用 ${ms ? ms.avail_gb : '—'} / 总计 ${ms ? ms.total_gb : '—'} GB。Windows 会把空闲内存用于缓存并在开服时释放，只有明显超过物理内存才需要调低。`,
        action: { label: '实例设置', act: 'edit-instance', inst: inst.id },
      });
    }

    const list = instList();
    const port = String(inst.port || (st.port) || '');
    const conflicts = list.filter((x) => x && x.id !== inst.id && String(x.port || '') === port && port);
    const portListening = (st.port_info && 'listening' in st.port_info) ? st.port_info.listening : st.port_listening;
    const pinfo = st.port_info || null;
    const ownerTxt = pinfo && pinfo.pid ? `PID ${pinfo.pid}${pinfo.process ? ' · ' + pinfo.process : ''}` : '';
    if (conflicts.length) {
      items.push({
        label: '实例端口冲突',
        status: 'warn',
        chip: '需注意',
        text: `端口 ${port} 同时被实例「${conflicts.map((c) => c.name || c.id).join('、')}」使用，不能同时启动；一键切换会先停掉占用实例。`,
        action: { label: '全部实例', act: 'nav', view: 'instances' },
      });
    } else if (status === 'running' || status === 'starting') {
      if (portListening === true && pinfo && pinfo.is_self) {
        items.push({
          label: '端口占用',
          status: 'ok',
          chip: '本实例监听中',
          text: `本机 127.0.0.1:${port || '未知'} 正由当前实例监听${pinfo.pid ? `（PID ${pinfo.pid}）` : ''}。`,
        });
      } else if (portListening === true) {
        items.push({
          label: '端口占用',
          status: 'warn',
          chip: '被其它进程监听',
          text: `实例状态为运行/启动中，但端口 ${port || '未知'} 的监听者${ownerTxt ? `是 ${ownerTxt}` : '不是当前实例的进程'}；可能本实例尚未完成绑定，或端口已被其它程序占用。请查看日志与服务器规则。`,
          action: { label: '查看日志', act: 'nav', view: 'logs' },
        });
      } else if (portListening === false) {
        items.push({
          label: '端口占用',
          status: 'info',
          chip: status === 'starting' ? '尚未监听' : '未检测到监听',
          text: status === 'starting'
            ? `实例正在启动，端口 ${port || '未知'} 尚未开始监听（仅探测本机回环地址）。`
            : `实例状态为运行中，但未探测到本机 127.0.0.1:${port || '未知'} 监听；可能仍在校验启动，或服务端绑定了其它地址/端口。`,
        });
      } else {
        items.push({
          label: '端口占用',
          status: 'info',
          chip: '未知',
          text: `端口 ${port || '未知'} 的监听探测不可用。`,
        });
      }
    } else if (portListening === true) {
      const who = ownerTxt ? `：${ownerTxt}` : '';
      items.push({
        label: '端口占用',
        status: 'warn',
        chip: pinfo && pinfo.is_java ? '疑似残留 Java' : '被其它进程占用',
        text: pinfo && pinfo.is_java
          ? `实例未运行，但本机 127.0.0.1:${port || '未知'} 仍被 Java 进程监听${who}；疑似上次未退出的服务端残留。请确认后在任务管理器结束该进程，或等待其退出后重试。`
          : `实例未运行，但本机 127.0.0.1:${port || '未知'} 已有其它进程监听${who}；若启动报端口占用，请先结束占用程序或更换端口。`,
        action: { label: '去工具箱查占用进程', act: 'open-tools' },
      });
    } else if (portListening === false) {
      items.push({
        label: '端口占用',
        status: 'ok',
        chip: '空闲',
        text: `端口 ${port || '未知'} 未被其它已配置实例占用，本机同端口当前也无监听（仅检查配置与本机回环端口）。`,
      });
    } else {
      items.push({
        label: '端口占用',
        status: 'info',
        chip: '未知',
        text: `端口 ${port || '未知'} 未被其它已配置实例占用；本机监听探测不可用。`,
      });
    }

    const jvm = st.jvm || null;
    if (jvm && jvm.exists && jvm.mismatch) {
      items.push({
        label: 'JVM 内存参数',
        status: 'ok',
        chip: '启动时自动同步',
        text: `mcsc_jvm_args.txt 里的 -Xmx 会在每次点启动时按上方所选内存重新生成，无需手动修改。`,
        action: { label: '实例设置', act: 'edit-instance', inst: inst.id },
      });
    }
    const disk = st.disk || null;
    if (disk && Number.isFinite(Number(disk.free_gb))) {
      const wb = Number(world && world.exists ? world.size_bytes : 0);
      const need = Math.max(2, Math.round(((wb / 1073741824) * 2 + 2) * 10) / 10);
      const lowDisk = Number(disk.free_gb) < need;
      items.push({
        label: '磁盘空间',
        status: lowDisk ? 'warn' : 'ok',
        chip: lowDisk ? '偏低' : '充足',
        text: `实例所在磁盘可用 ${disk.free_gb} / ${disk.total_gb} GB；安全阈值 ${need} GB（2× 世界大小${wb ? ' ' + (wb / 1073741824).toFixed(2) + ' GB' : ''} + 2 GB 备份余量）。${lowDisk ? '低于阈值：启动/备份可能失败或损坏存档，请先清理磁盘。' : ''}`,
      });
    }
    const eula = st.eula || null;
    if (eula) {
      if (eula.accepted) {
        items.push({ label: 'EULA', status: 'ok', chip: '已同意', text: 'eula.txt 中已写明 eula=true。' });
      } else if (eula.exists) {
        items.push({
          label: 'EULA', status: 'warn', chip: '未同意',
          text: 'eula.txt 存在但未写 eula=true；后端会拒绝启动且不会自动代签。请阅读 Mojang EULA 后点击按钮显式写入（会就地改写 eula.txt 的 eula 行）。',
          action: { label: '同意 EULA 并写入', act: 'accept-eula' },
        });
      } else {
        items.push({
          label: 'EULA', status: 'warn', chip: '未同意',
          text: '未找到 eula.txt；后端会拒绝启动且不会自动代签。请阅读 Mojang EULA（https://aka.ms/MinecraftEULA）后点击按钮显式创建 eula.txt。',
          action: { label: '同意 EULA 并写入', act: 'accept-eula' },
        });
      }
    }

    if (st.auto_save_issue) {
      items.unshift({
        label: '自动保存可能已关闭',
        status: 'warn',
        chip: '需立即处理',
        text: `${st.auto_save_issue}`,
        action: { label: '查看日志 / 控制台', act: 'nav', view: 'logs' },
      });
    }
    if (st.restore_issue) {
      items.unshift({
        label: '恢复事务待人工处理',
        status: 'warn',
        chip: '已阻止危险操作',
        text: `${st.restore_issue.reason || '检测到未处理的恢复日志'}（日志：${st.restore_issue.journal || 'restore_journal.json'}）。在人工核对并处理后，启动/恢复/备份/删除等操作会被后端拒绝。`,
      });
    }
    if (Array.isArray(st.config_issues) && st.config_issues.length) {
      items.unshift({
        label: '配置文件损坏已隔离',
        status: 'warn',
        chip: `${st.config_issues.length} 项`,
        text: st.config_issues.map((x) => `${x.file || '配置'}${x.quarantined ? ' → ' + x.quarantined : '（隔离失败）'}（${x.error || '解析失败'}）`).join('；') +
          '。后端未用默认值覆盖损坏文件，请检查隔离文件内容后再决定如何恢复。',
      });
    }
    if (Number(inst.backup_interval_min) > 0 && st.auto_backup_error) {
      items.unshift({
        label: '自动备份失败',
        status: 'warn',
        chip: '需处理',
        text: `${st.auto_backup_error}。定时备份未成功，请检查磁盘空间/备份目录权限；详细记录见 logs/backup_scheduler.log。`,
      });
    }

    const pre = String(inst.pre_start || '').trim();
    if (pre) {
      items.push({
        label: '启动前脚本',
        status: 'info',
        chip: '未验证',
        text: `已配置 ${pre}；后端仅在文件存在时执行，界面不校验脚本内容。`,
        action: { label: '实例设置', act: 'edit-instance', inst: inst.id },
      });
    }

    const mismatch = (S.caps && S.caps.instance_isolation) ? null : serverDirMismatch(inst);
    if (mismatch) {
      items.unshift({
        label: '后端启动目录',
        status: 'warn',
        chip: '需修复',
        text: `后端启动仍使用「${mismatch.settingsDir}」，与当前实例目录「${mismatch.instanceDir}」不一致；当前版本不会按实例目录启动。`,
        action: { label: '实例设置', act: 'edit-instance', inst: inst.id },
      });
    }
    return items;
  }

  /* ---------------- 日志尾部（仅 starting/stopping/failed 请求） ---------------- */
  export function logTailHtml(n = 6) {
    if (S.logsErr) return `<div class="v7-logbox-empty">无法读取日志：${esc(S.logsErr)}</div>`;
    if (!S.logs) return `<div class="v7-logbox-empty">正在读取日志…</div>`;
    const lines = S.logs.filter((l) => String(l).trim()).slice(-n);
    if (!lines.length) return `<div class="v7-logbox-empty">日志文件暂无内容。</div>`;
    return `<pre class="v7-logbox" tabindex="0" aria-label="最近日志尾部">${lines.map((l) => {
      const t = esc(l);
      if (/Exception|Error|ERROR|FATAL|Caused by|Failed/i.test(l)) return `<span class="is-err">${t}</span>`;
      if (/WARN/i.test(l)) return `<span class="is-warn">${t}</span>`;
      return t;
    }).join('\n')}</pre>`;
  }
