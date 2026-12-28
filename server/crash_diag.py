# -*- coding: utf-8 -*-
"""PSL 客户端游戏崩溃/启动失败诊断（高信噪比规则 + 中文可执行建议）。

规则来源与致谢：
- 崩溃规则体系、三级优先级（精准匹配 Crit1 → Mixin/Fabric 次优先 Crit2 → 堆栈 Mod 关键字反查 → 低优先 Crit3）、
  日志头尾去重截取（GetHeadTailLines）、包前缀过滤与噪音词表、具体报错签名与中英文结论文案思路，
  均参考自 PCL（`Modules/Minecraft/ModCrash.vb`，PCL 实现与规则整理致谢：龙腾猫跃）。
- 以下为独立 Python 实现，并针对 PSL 的安全与准确边界做了四处收敛：
  1. **防旧报告误判**：崩溃报告 `crash-*.txt` 与虚拟机错误日志 `hs_err_pid*.log` 默认只采信本次启动之后
     （`mtime >= since_ts - 60`）新生成的文件，或 `latest` 日志中明确打印出路径的本次报告；绝不拿几天前的旧崩溃说事。
  2. **防隐私与令牌回显**：绝不向结果里回显整行原始日志或含用户名/盘符的绝对路径；模组名/jar 文件名走严格白名单，
     配置文件只保留纯文件名 basename；所有片段清洗控制字符并用正则掩码屏蔽 24 位以上的连续字母数字串（防 token 泄漏）。
  3. **去鸡汤与噪声**：去掉调侃文案和控制符，只输出具体原因与可立即执行的建议；告警只在游戏非零退出时出现。
  4. **兼容 Python `re`**：所有 .NET 变长 lookbehind 正则改写为普通捕获组，不使用 Python 不支持的后行断言。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

# ---------------------------------------------------------------------------
# 文本与标识符安全清洗
# ---------------------------------------------------------------------------

_SAFE_JAR_RE = re.compile(r"^[A-Za-z0-9_.+\-\[\] ()]{1,110}\.jar$", re.I)
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
_SAFE_TOKEN_HINT_RE = re.compile(r"^[A-Za-z0-9_]{4,32}$")


def _redact_blobs(s: str, max_len: int = 160) -> str:
    """去控制字符、掩码 24+ 连续字母数字/下划线串（疑似令牌），并截断到安全长度。"""
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(s or ""))
    s = re.sub(r"[A-Za-z0-9_\-]{24,}", "[已隐藏长串]", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s[:max_len]


def _clean_jar_name(raw: str) -> str:
    """只接受纯 .jar 文件名（不含路径分隔符/盘符/双点），否则返回空串。"""
    s = str(raw or "").strip().strip("'\"`[]() \t")
    if "/" in s or "\\" in s or ":" in s or ".." in s:
        s = s.replace("\\", "/").split("/")[-1]
        if ":" in s or ".." in s:
            return ""
    if _SAFE_JAR_RE.match(s) and not re.search(r"(?i)(token|secret|password|bearer)", s):
        return s
    return ""


def _clean_modid(raw: str) -> str:
    s = str(raw or "").strip().strip("'\"`[](),; ")
    if not s:
        return ""
    if _SAFE_ID_RE.match(s) and len(s.split(":")[-1]) <= 40 and not re.search(r"(?i)(token|secret|password)", s):
        # 去掉 minecraft:xxx 这类纯原版注册名当作可疑 modid 的噪音
        if s.lower().startswith("minecraft:"):
            return ""
        return s[:64]
    return ""


def _clean_cfg_name(raw: str) -> str:
    s = str(raw or "").replace("\\", "/").split("/")[-1].strip()
    if re.fullmatch(r"[A-Za-z0-9_.\-]{1,80}\.(?:toml|json|cfg|conf|properties|ini|yaml|yml)", s, re.I):
        if not re.search(r"(?i)(server\.properties|token|password|secret|rcon)", s):
            return s
    return ""


def _uniq(seq, cap: int = 8) -> list[str]:
    out, seen = [], set()
    for x in seq or ():
        s = str(x or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
            if len(out) >= cap:
                break
    return out


def _head_tail_lines(text: str, head_n: int, tail_n: int) -> str:
    """PCL GetHeadTailLines 等价实现：从头取 head_n 个不重复行，再从尾取 tail_n 个不重复行，合并去重。"""
    raw = str(text or "").splitlines()
    head, tail = [], []
    seen = set()
    vi = 0
    for vi, line in enumerate(raw):
        s = line.rstrip()
        if not s or s in seen:
            continue
        seen.add(s)
        head.append(s)
        if len(head) >= head_n:
            break
    vi = min(vi, len(raw) - 1)
    i = len(raw) - 1
    while i > vi and len(tail) < tail_n:
        s = raw[i].rstrip()
        i -= 1
        if not s or s in seen:
            continue
        seen.add(s)
        tail.append(s)
    tail.reverse()
    return "\n".join(head + tail)


def _read_text_cap(path: Path, max_bytes: int = 2 * 1024 * 1024) -> str:
    try:
        p = Path(path)
        if not p.is_file():
            return ""
        size = p.stat().st_size
        with open(p, "rb") as f:
            if size <= max_bytes:
                buf = f.read(max_bytes)
            else:
                half = max_bytes // 2
                a = f.read(half)
                f.seek(max(0, size - half))
                b = f.read(half)
                buf = a + b"\n" + b
        txt = buf.decode("utf-8", errors="replace")
        if txt.count("�") > max(8, len(txt) // 60):
            try:
                txt = buf.decode("gbk", errors="replace")
            except Exception:
                pass
        return txt
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 日志采集
# ---------------------------------------------------------------------------

def _collect_logs(instance_dir: Path, extra_log: str, since_ts: float) -> dict:
    inst = Path(instance_dir)
    logs_dir = inst / "logs"
    psl_log = _read_text_cap(logs_dir / "psl-latest.log", 2 * 1024 * 1024)
    latest_log = ""
    lp = logs_dir / "latest.log"
    try:
        if lp.is_file() and (since_ts <= 0 or lp.stat().st_mtime >= since_ts - 120):
            latest_log = _read_text_cap(lp, 2 * 1024 * 1024)
    except Exception:
        pass
    if len(psl_log.strip()) < 200 and latest_log:
        mc_raw = psl_log + "\n" + latest_log
    elif latest_log:
        # 两份日志尾部合并：psl-latest.log 捕获完整控制台输出，latest.log 含 MC 日志格式化时间戳
        mc_raw = psl_log + "\n" + latest_log[-60000:]
    else:
        mc_raw = psl_log
    mc_log = _head_tail_lines(mc_raw, 1500, 700)

    debug_log = ""
    dp = logs_dir / "debug.log"
    try:
        if dp.is_file() and (since_ts <= 0 or dp.stat().st_mtime >= since_ts - 600):
            debug_log = _read_text_cap(dp, 3 * 1024 * 1024)
    except Exception:
        pass

    crash_txt, crash_name = "", ""
    cr_dir = inst / "crash-reports"
    # 优先匹配游戏日志明确写出的本次报告文件名（最精确）
    explicit_names = re.findall(r"crash-reports[/\\](crash-[^\s\]'\"<>]+\.txt)", mc_raw, re.I)
    chosen_cr: Path | None = None
    for nm in reversed(explicit_names[-4:]):
        cand = cr_dir / Path(nm).name
        try:
            if cand.is_file() and (since_ts <= 0 or cand.stat().st_mtime >= since_ts - 300):
                chosen_cr = cand
                break
        except Exception:
            pass
    if chosen_cr is None and cr_dir.is_dir():
        candidates = []
        for p in cr_dir.glob("crash-*.txt"):
            try:
                mt = p.stat().st_mtime
                if since_ts > 0 and mt < since_ts - 60:
                    continue  # 非本次启动产生的旧报告，拒绝采信
                candidates.append((mt, p))
            except Exception:
                continue
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            chosen_cr = candidates[0][1]
    if chosen_cr is not None:
        crash_txt = _head_tail_lines(_read_text_cap(chosen_cr, 2 * 1024 * 1024), 300, 700)
        crash_name = chosen_cr.name

    hs_log = ""
    try:
        hss = []
        for p in inst.glob("hs_err_pid*.log"):
            mt = p.stat().st_mtime
            if since_ts > 0 and mt < since_ts - 60:
                continue
            hss.append((mt, p))
        if hss:
            hss.sort(key=lambda x: x[0], reverse=True)
            hs_log = _head_tail_lines(_read_text_cap(hss[0][1], 1024 * 1024), 200, 100)
    except Exception:
        pass

    local_jars = []
    try:
        md = inst / "mods"
        if md.is_dir():
            local_jars = [p.name for p in md.glob("*.jar") if p.is_file()]
    except Exception:
        pass

    return {
        "mc": mc_log, "debug": debug_log, "crash": crash_txt, "hs": hs_log,
        "extra": str(extra_log or "")[-12000:], "crash_name": crash_name, "local_jars": local_jars,
    }


# ---------------------------------------------------------------------------
# 模组名/文件名解析（参考 PCL AnalyzeStackKeyword / AnalyzeModName，独立 Python 实现）
# ---------------------------------------------------------------------------

_IGNORE_STACK_PREFIXES = (
    "java", "sun", "javax", "jdk", "oolloo",
    "org.lwjgl", "com.sun", "net.minecraftforge", "paulscode.sound", "com.mojang", "net.minecraft",
    "cpw.mods", "com.google", "org.apache", "org.spongepowered", "net.fabricmc", "com.mumfrey",
    "com.electronwill.nightconfig", "it.unimi.dsi",
    "MojangTricksIntelDriversForPerformance_javaw",
)

_STACK_WORD_STOP = frozenset({
    "com", "org", "net", "asm", "fml", "mod", "jar", "sun", "lib", "map", "gui", "dev", "nio", "api", "dsi", "top", "mcp",
    "core", "init", "mods", "main", "file", "game", "load", "read", "done", "util", "tile", "item", "base", "fake", "oshi", "impl", "data", "pool", "task",
    "forge", "setup", "block", "model", "mixin", "event", "unimi", "netty", "world", "lwjgl", "fakes",
    "fabric", "gitlab", "common", "server", "config", "mixins", "compat", "loader", "launch", "script", "entity", "assist", "client", "plugin", "modapi", "mojang", "shader", "events", "github", "recipe", "render", "packet",
    "preinit", "preload", "machine", "reflect", "channel", "general", "handler", "content", "systems", "modules", "service", "scripts", "network",
    "fastutil", "optifine", "internal", "platform", "override", "fabricmc", "neoforge", "external",
    "injection", "listeners", "scheduler", "minecraft", "universal", "multipart", "neoforged", "microsoft",
    "transformer", "transformers", "minecraftforge", "blockentity", "spongepowered", "electronwill", "concurrent",
})


def _analyze_stack_keywords(stack_text: str) -> list[str]:
    if not stack_text:
        return []
    s = "\n" + stack_text + "\n"
    # 1) 常规类路径片段（改写自 PCL 变长 lookbehind 正则：捕获 2 段以上的限定名）
    found = re.findall(r"\n[^{\n]*?((?:[a-zA-Z_]\w*\.){2,}[a-zA-Z_$][\w$]*)\.[A-Za-z_$][\w$]*\(", s)
    # 2) Mixin 双层 $ 内部类堆栈：xxx.xxx.xxxx$xxxx$xxx
    found.extend(re.findall(r"([a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)+)\$[\w$]+\$[\w$]+", s))
    stacks, seen = [], set()
    for st0 in found:
        st = st0.replace("$", ".").strip()
        if st in seen:
            continue
        seen.add(st)
        if any(st.startswith(p) for p in _IGNORE_STACK_PREFIXES):
            continue
        stacks.append(st)
    words, wseen = [], set()
    for st in stacks:
        for seg in st.split(".")[:4]:
            w = seg.strip()
            if len(w) <= 2 or w.lower().startswith("func_"):
                continue
            if w.lower() in _STACK_WORD_STOP:
                continue
            if w not in wseen and _SAFE_TOKEN_HINT_RE.match(w):
                wseen.add(w)
                words.append(w)
    if len(words) > 10:
        return []  # 与 PCL 一致：关键词超过 10 个说明误匹配过多，宁可不报也不乱点名
    return words


def _try_mod_names(keywords, logs: dict) -> list[str]:
    if isinstance(keywords, str):
        kw_list = [keywords] if keywords else []
    else:
        kw_list = list(keywords or [])
    real_kws = []
    for k in kw_list:
        for sub in str(k or "").split("("):
            s = sub.strip(" )\t\r\n")
            if s:
                real_kws.append(s)
    if not real_kws:
        return []

    crash_txt = logs.get("crash") or ""
    debug_txt = logs.get("debug") or ""
    found = []

    # 1) 崩溃报告详细段落中的 Mod 列表（Forge .jar 行 或 Fabric Mod 行）
    if "A detailed walkthrough of the error" in crash_txt:
        details = crash_txt.replace("A detailed walkthrough of the error", "¨")
        is_fabric = "Fabric Mods" in details
        if is_fabric:
            details = details.replace("Fabric Mods", "¨")
        tail_sec = details.rsplit("¨", 1)[-1]
        lines = []
        for line in tail_sec.splitlines():
            has_one_jar = (".jar" in line.lower() and line.lower().count(".jar") == 1)
            is_fab_line = is_fabric and line.startswith("\t\t") and not re.search(r"\t\tfabric[\w-]*:\s*Fabric", line, re.I)
            if has_one_jar or is_fab_line:
                lines.append(line)
        for kw in real_kws:
            k_norm = kw.lower().replace("_", "")
            if len(k_norm) < 3:
                continue
            for ln in lines:
                low_ln = ln.lower().replace("_", "")
                if k_norm not in low_ln:
                    continue
                if "minecraft.jar" in low_ln or " forge-" in low_ln or " mixin-" in low_ln:
                    continue
                jar_cands = re.findall(r"[A-Za-z0-9_.+\-\[\] ()]+\.jar", ln, re.I)
                got_jar = ""
                for jc in jar_cands:
                    cj = _clean_jar_name(jc)
                    if cj:
                        got_jar = cj
                        break
                if got_jar:
                    found.append(got_jar)
                else:
                    m_id = re.search(r"\b([a-z][a-z0-9_]{2,40})\b", ln.lower())
                    cm = _clean_modid(m_id.group(1)) if m_id else ""
                    if cm:
                        found.append(cm)
                break

    # 2) debug.log 中 Forge 的 `valid mod file X.jar with {modid}` 精确映射
    if debug_txt and "{modid}" not in debug_txt:  # 占位快速路径无意义，但保持通用性直接匹配下方
        pass
    if debug_txt:
        vlines = re.findall(r"valid mod file ([^\r\n]+?)\s+with\s+\{([A-Za-z0-9_,.\-\s]+)\}", debug_txt, re.I)
        for kw in real_kws:
            for jar_part, ids_part in vlines:
                if f"{{{kw}}}" in ids_part or any(mid.strip().lower() == kw.lower() for mid in ids_part.split(",")):
                    cj = _clean_jar_name(jar_part)
                    if cj:
                        found.append(cj)

    # 3) 本地实例 mods/*.jar 文件名匹配（对现代 Fabric/NeoForge 尤其有效，无需依赖特定崩溃报告格式）
    local_jars = logs.get("local_jars") or []
    for kw in real_kws:
        k_norm = kw.lower().replace("_", "").replace("-", "")
        if len(k_norm) < 4 or k_norm in ("mixin", "fabric", "neoforge", "forge", "loader", "client", "server"):
            continue
        for jf in local_jars:
            stem = Path(jf).stem.lower().replace("_", "").replace("-", "")
            if k_norm in stem:
                cj = _clean_jar_name(jf)
                if cj:
                    found.append(cj)
                    break

    return _uniq(found, cap=8)


def _names_or_raw(raw_names) -> list[str]:
    out = []
    for nm in raw_names or ():
        s = str(nm or "").strip().strip("'\"`[]() ")
        if not s:
            continue
        cj = _clean_jar_name(s)
        if cj:
            out.append(cj)
            continue
        # 从 "modid (Mod Name)" 或 "name.jar (path)" 提取
        m_j = re.search(r"([A-Za-z0-9_.+\-\[\] ()]{1,100}\.jar)", s, re.I)
        if m_j:
            cj2 = _clean_jar_name(m_j.group(1))
            if cj2:
                out.append(cj2)
                continue
        cm = _clean_modid(s)
        if cm:
            out.append(cm)
    return _uniq(out, cap=8)


# ---------------------------------------------------------------------------
# 堆栈提取片段
# ---------------------------------------------------------------------------

def _stack_segments(logs: dict) -> str:
    parts = []
    cr = logs.get("crash") or ""
    if cr:
        parts.append(cr.split("System Details", 1)[0][:120000])
    mc = logs.get("mc") or ""
    # 兼容 `[Render thread/FATAL]:`（带冒号）与 `/FATAL] ` 两种日志分隔
    fatals = re.findall(r"FATAL\]\s*:?\s*.+?(?=\n\[|\Z)", mc, re.S)
    if "Unreported exception thrown!" in mc:
        seg = mc.split("Unreported exception thrown!", 1)[1]
        fatals.append(seg.split("at oolloo.jlw.Wrapper", 1)[0][:30000])
    # 很多模组报错走 [ERROR] 而非 FATAL：补充带 >=3 个连续 at 调用帧的异常栈段
    for m_exc in re.finditer(r"(?:Exception|Error)(?::[^\r\n]*)?\r?\n(?:\s+at [^\r\n]+(?:\r?\n|$)){3,}", mc):
        fatals.append(m_exc.group(0))
    parts.extend(fatals[-8:])
    hs = logs.get("hs") or ""
    if "T H R E A D" in hs:
        seg = hs.split("T H R E A D", 1)[1].split("Registers:", 1)[0]
        parts.append(seg[:60000])
    return "\n".join(parts)[:240000]


# ---------------------------------------------------------------------------
# 主分析入口
# ---------------------------------------------------------------------------

def analyze_instance(instance_dir, exit_code: int | None = None, extra_log: str = "",
                     since_ts: float = 0.0, max_items: int = 4) -> dict:
    """分析一次游戏退出/崩溃，返回可安全 JSON 序列化并展示给用户的结构化诊断。

    返回字段：headline（一句话结论）、items（可执行建议列表）、mods（点名或可疑模组文件名/modid）、
    deps（加载器给出的依赖详情摘要）、confidence（high/medium/low）、report_name（本次崩溃报告文件名，不含目录）。
    """
    if exit_code is not None and int(exit_code) == 0 and not extra_log:
        return {}

    logs = _collect_logs(Path(str(instance_dir or "")), extra_log, float(since_ts or 0.0))
    mc = logs["mc"]
    hs = logs["hs"]
    cr = logs["crash"]
    all_txt = (mc or "") + "\n" + (cr or "") + "\n" + (hs or "") + "\n" + (logs["extra"] or "")

    if not all_txt.strip():
        return {
            "headline": "游戏进程提前退出，未留下可分析的日志",
            "items": [
                "游戏可能尚未真正启动就被系统或安全软件拦截（例如缺少运行库或被 360/管家拦截 java）。",
                "点「再次启动」重试一次；若仍秒退，可把下方日志或崩溃报告文件发给房主协助查看。",
            ],
            "mods": [], "deps": [], "confidence": "low", "report_name": "",
        }

    results = []  # 每项: (headline, [items], [mods], [deps], confidence)

    def add(headline: str, items, mods=None, deps=None, conf="high"):
        h = _redact_blobs(headline, 80)
        its = [_redact_blobs(x, 200) for x in (items or []) if str(x or "").strip()]
        ms = [m for m in _uniq(mods or [], cap=8) if _SAFE_JAR_RE.match(m) or _SAFE_ID_RE.match(m) or _SAFE_TOKEN_HINT_RE.match(m)]
        ds = [_redact_blobs(d, 130) for d in _uniq(deps or [], cap=4)]
        if h:
            results.append((h, its[:max_items], ms, ds, conf))

    # =======================================================================
    # 第一优先级 Crit1：精准特征匹配（命中后不再叠加猜测性的堆栈/Mixin 结论）
    # =======================================================================

    # 显卡 / OpenGL（整合渲染层多条签名）
    if any(k in all_txt for k in (
        "The driver does not appear to support OpenGL", "Couldn't set pixel format",
        "Pixel format not accelerated",
    )):
        ig_intel = "hd graphics" in all_txt.lower()
        tips = [
            "升级显卡驱动到官网最新版（或回退到稳定出厂版）后重试。",
            "笔记本请在 Windows「设置 → 系统 → 显示 → 图形」中把 javaw.exe 设为「高性能」（使用独立显卡而非核显）。",
        ]
        if ig_intel:
            tips.insert(0, "检测到游戏当前可能跑在 Intel 核显上，有独显时请优先切换到独立显卡运行。")
        add("显卡驱动 / OpenGL 环境不支持", tips)
    if hs and "EXCEPTION_ACCESS_VIOLATION" in hs:
        vendor = "显卡"
        if "# C  [ig" in hs:
            vendor = "Intel 核显驱动"
        elif "# C  [atio" in hs:
            vendor = "AMD 显卡驱动"
        elif "# C  [nvoglv" in hs:
            vendor = "NVIDIA 显卡驱动"
        add(f"显卡驱动导致崩溃（{vendor}，EXCEPTION_ACCESS_VIOLATION）", [
            "更新显卡驱动到官方最新版，或回退到上一稳定版本后重试。",
            "若最近开启了光影或材质包，先关闭光影再启动观察是否恢复。",
        ])

    # 内存相关（区分 32 位 Java 堆上限、Metaspace、普通堆不足）
    if "Invalid maximum heap size" in mc or ("Could not reserve enough space" in mc and "for 1048576KB object heap" in mc):
        add("使用了 32 位 Java，无法分配足够内存", [
            "32 位 Java 单进程最多只能用约 1GB 内存，大型整合包会因此崩溃。",
            "请换用 64 位 Java；本工具在「一键补齐/启动」时会自动选择或下载 64 位官方 Java 运行时。",
        ])
    elif any(k in all_txt for k in ("java.lang.OutOfMemoryError", "an out of memory error", "Out of Memory Error", "The system is out of physical RAM or swap space")) or ("Could not reserve enough space" in mc):
        if "Metaspace" in all_txt:
            add("内存不足：Metaspace（模组元空间）耗尽", [
                "模组较多时默认 Metaspace 上限可能不够，通常增加游戏内存分配即可一并缓解。",
                "先关闭其他占内存软件后重试；若仍复现，可让房主在整合包启动参数中加入 -XX:MaxMetaspaceSize=512M。",
            ])
        else:
            add("游戏内存不足（OutOfMemoryError）", [
                "先关闭浏览器、下载器等大型软件释放物理内存后重试。",
                "大型整合包建议分配 6–8 GB 内存；如果服务器本身内存过小导致服务端卡死或朋友频繁掉线，请房主检查服务端内存配置。",
                "若安装了高清材质或大量光影，先关闭后重试。",
            ])

    # Java 版本过高 / 过低 / 不兼容
    if any(k in mc for k in (
        "java.lang.NoSuchFieldException: ucp",
        "because module java.base does not export",
        "java.lang.ClassNotFoundException: jdk.nashorn.api.scripting.NashornScriptEngineFactory",
        "java.lang.ClassNotFoundException: java.lang.invoke.LambdaMetafactory",
        "sun.security.util.ManifestEntryVerifier",
    )):
        if "ManifestEntryVerifier" in mc:
            add("低版本 Forge 与高版本 Java 不兼容", [
                "老版本 Forge 使用了被新版 Java 移除的签名校验类（常见于 1.16.5 Forge 低于 36.2.26 配高版本 Java）。",
                "让房主/服主将 Forge 升级到 36.2.26 或更高，或使用 8u320 及以下的 Java 8。",
            ])
        else:
            add("Java 版本过高，当前游戏无法在该版本运行", [
                "日志显示游戏调用了新版 Java 已封禁或移除的内部接口（常见于旧版 MC/Forge 跑在高版本 Java 上）。",
                "在「一键补齐」重新同步时，工具会按 MC 与加载器版本自动匹配合适的旧版 Java；也可手动换用 Java 8 或 Java 17。",
            ])
    elif "Unable to make protected final java.lang.Class java.lang.ClassLoader.defineClass" in cr:
        add("Java 版本过高（模块反射访问受限）", [
            "当前 Java 版本高于游戏/加载器可接受范围，建议换用与该 MC 版本对应的 Java（重新同步环境会自动匹配）。",
        ])

    if any(k in mc for k in (
        "Open J9 is not supported", "OpenJ9 is incompatible", ".J9VMInternals.",
    )):
        add("使用了不兼容的 OpenJ9 Java 运行时", [
            "Minecraft Forge/模组环境通常不兼容 OpenJ9，请换用标准 HotSpot（OpenJDK）运行时。",
            "工具自动下载的 Mojang 官方 Java 即为标准运行时，重新同步环境即可自动切换。",
        ])

    if any(k in mc for k in ("java.lang.ClassCastException: java.base/jdk", "java.lang.ClassCastException: class jdk.")):
        add("Java 版本不兼容（类强转异常）", [
            "常见于模组较老而使用了过高的 Java 版本（例如该用 Java 8 的实例用了 Java 17+）。",
            "重新执行一次同步让工具按 MC 与加载器版本重新选择 Java，或手动指定对应版本的 64 位 Java。",
        ])

    # class file 版本错误：精确换算 class major -> Java 版本
    m_newer = re.search(r"has been compiled by a more recent version of the Java Runtime \(class file version (\d+)(?:\.\d+)?\), this version of the Java Runtime only recognizes class file versions up to (\d+)(?:\.\d+)?", mc)
    if m_newer:
        need_j = max(1, int(m_newer.group(1)) - 44)
        cur_j = max(1, int(m_newer.group(2)) - 44)
        add(f"当前 Java 版本过低：模组需要 Java {need_j}，当前仅支持到 Java {cur_j}", [
            f"请换用 Java {need_j}（或更高且在模组支持范围内的版本）启动。",
            "本工具按 MC+加载器区间自动选 Java 的，可点「再次启动」前重新执行一次同步以自动修正 Java。",
        ])
    elif any(k in mc for k in (
        "sun.misc.Unsafe.defineAnonymousClass",
        "compatibility level JAVA_11 could not be set",
    )):
        add("部分模组需要 Java 11 或更高版本运行", [
            "当前 Java 版本过低（如 Java 8）无法加载这些模组，请换用 Java 11 或该 MC 版本对应的标准 Java。",
        ])
    m_asm = re.search(r"Unsupported class file major version (\d+)", mc)
    if m_asm or "Unsupported major.minor version" in mc or "Level is not supported by the active JRE or ASM version" in mc:
        if m_asm:
            j_from_asm = max(1, int(m_asm.group(1)) - 44)
            head = f"当前 Java 版本过高：加载器 ASM 解析器不支持 Java {j_from_asm} 的类文件（major {m_asm.group(1)}）"
        else:
            j_from_asm = 0
            head = "当前 Java 与模组加载器不兼容（字节码版本不受支持）"
        tips = [
            "这通常是低版本 Forge/Fabric/ASM 跑在了过高的 Java 上（或反过来）。",
            "重新执行「一键补齐/启动」让工具按 MC 与加载器版本自动选择适配 Java；若是 Fabric 老版本，可升级 Fabric Loader 至 0.17.0+。",
        ]
        add(head, tips)

    # OptiFine 冲突（特征与 PCL CE `CrashRuleCatalog.cs` CrashCause.OptiFineForgeIncompatible 对齐）
    optifine_forge_needles = (
        "TRANSFORMER/net.optifine/net.optifine.reflect.Reflector.<clinit>(Reflector.java",
        "java.lang.NoSuchMethodError: 'void net.minecraft.client.renderer.texture.SpriteContents.<init>",
        "java.lang.NoSuchMethodError: 'java.lang.String com.mojang.blaze3d.systems.RenderSystem.getBackendDescription",
        "java.lang.NoSuchMethodError: 'void net.minecraft.client.renderer.block.model.BakedQuad.<init>",
        "java.lang.NoSuchMethodError: 'void net.minecraftforge.client.gui.overlay.ForgeGui.renderSelectedItemName",
        "java.lang.NoSuchMethodError: 'void net.minecraft.server.level.DistanceManager",
        "java.lang.NoSuchMethodError: 'net.minecraft.network.chat.FormattedText net.minecraft.client.gui.Font.ellipsize",
    )
    if any(k in mc for k in optifine_forge_needles) or ("has mods that were not found" in cr and re.search(r"The Mod File [^\n]+optifine\\OptiFine[^\n]+ has mods that were not found", cr)):
        add("OptiFine 与当前 Forge 版本不兼容", [
            "OptiFine 必须严格匹配特定 Forge 小版本，差一个小版本就可能报 NoSuchMethodError。",
            "请核对 OptiFine 下载页标注的兼容 Forge 精确版本，或暂时移除 OptiFine 后重试。",
        ])
    if "java.lang.RuntimeException: Shaders Mod detected. Please remove it" in mc:
        add("同时安装了 OptiFine 和 ShadersMod", [
            "OptiFine 已内置光影功能，请从 mods 文件夹移除独立的 ShadersMod 模组后重试。",
        ])
    if "ChunkManager$ProxyTicketManager.shouldForceTicks" in mc and "OptiFine" in mc:
        add("OptiFine 导致无法加载世界", [
            "该问题见于特定版本的 OptiFine，更换 OptiFine 版本或暂时移除 OptiFine 即可恢复。",
        ])

    # Forge / JSON / 安装完整性 / 启动参数
    if "Found multiple arguments for option fml.forgeVersion, but you asked for only one" in mc:
        add("版本文件中存在多个 Forge 启动参数", [
            "可能由多个启动器混写同一版本目录导致 Forge 参数重复。",
            "请在本工具中重新执行一次同步（会重新安装干净的客户端加载器环境），不要与其他启动器共用同一版本目录。",
        ])
    if "Cannot find launch target fmlclient, unable to launch" in mc or ("Invalid paths argument, contained no existing paths" in mc and ("libraries\\net\\minecraftforge\\fmlcore" in mc or "libraries/net/minecraftforge/fmlcore" in mc)):
        add("Forge 客户端运行库安装不完整", [
            "Forge 核心运行库文件缺失（打包时漏带 libraries 或下载被中断可能导致）。",
            "重新点击「一键补齐并进服」重新安装客户端运行环境（不要直接连游戏一起用「再次启动」跳过重装），并确认磁盘剩余空间充足。",
        ])
    if "Unrecognized option:" in mc:
        add("Java 虚拟机参数有误", [
            "启动参数中含有当前 Java 版本不识别的 JVM 参数（常见于把 Java 8 参数套到 Java 21 或反之）。",
            "重新同步环境让工具生成与该 Java 版本匹配的参数，或检查启动参数设置。",
        ])

    # Mod 文件被解压 / 文件名特殊字符 / MixinBootstrap 缺失
    if "The directories below appear to be extracted jar files" in mc or "Extracted mod jars found, loading will NOT continue" in mc:
        add("mods 文件夹中有模组被解压成了目录", [
            "模组必须保持完整的 .jar 文件直接放在 mods 目录中，不要把 jar 解压成同名文件夹。",
            "删除已解压的模组目录（只留 .jar 文件）后重新启动。",
        ])
    if "Invalid module name: '' is not a Java identifier" in mc:
        add("模组文件名包含非法特殊字符", [
            "模组文件名含特殊符号导致 JPMS 模块名解析失败。",
            "将 mods 中文件名不规范的 jar 重命名为只含英文字母、数字、-、_ 和 . 的名字后重试。",
        ])
    if "java.lang.ClassNotFoundException: org.spongepowered.asm.launch.MixinTweaker" in mc:
        add("缺少 Mixin 引导组件（MixinBootstrap）", [
            "部分低版本 Forge 整合包需要额外的 MixinBootstrap 前置模组。",
            "请在模组列表确认是否缺少 MixinBootstrap；若房主端正常而本机缺失，可让房主把该模组一并纳入分享。",
        ])

    # 配置文件损坏
    m_cfg = re.search(r"Failed loading config file ([^\r\n]+?)\s+(?:of\s+type\s+\S+\s+)?for\s+modid\s+([^\s\r\n]+)", cr)
    m_cfg_type = re.search(r"Failed loading config file ([^\r\n]+?)\s+of\s+type\b", cr)
    if m_cfg or m_cfg_type:
        raw_cfg = m_cfg.group(1) if m_cfg else m_cfg_type.group(1)
        cfg_name = _clean_cfg_name(raw_cfg)
        modid = _clean_modid(m_cfg.group(2)) if m_cfg else ""
        ms = _uniq(([modid] if modid else []) + _try_mod_names([modid] if modid else [], logs), cap=3)
        head = f"模组配置文件读取失败（{cfg_name}）" if cfg_name else "模组配置文件损坏或格式错误"
        tips = []
        if cfg_name:
            tips.append(f"可备份后在实例的 config 目录中重置该文件（{cfg_name}），游戏重启时会重新生成默认配置。")
        else:
            tips.append("可备份后重置 config 目录下最近报错的模组配置文件，游戏重启时会自动生成默认配置。")
        tips.append("注意：若点「一键补齐」重新同步且房主配置包里也带这份坏配置，会被再次覆盖，请先让房主修正配置。")
        add(head, tips, mods=ms)

    # 重复模组（提取具体 jar 或 modid）
    dup_names = []
    dup_hit = False
    if "DuplicateModsFoundException" in mc:
        dup_hit = True
        dup_names = re.findall(r"\n\t[\w]+ : [A-Za-z]:[^\r\n]*[/\\]([^/\\\r\n]+?\.jar)", mc)
        if not dup_names:
            seg = mc.split("DuplicateModsFoundException", 1)[1][:6000]
            dup_names = re.findall(r"[A-Za-z0-9_.+\-\[\] ()]{2,100}\.jar", seg)
    m_dup2 = re.search(r"Found a duplicate mod[^\r\n]+", mc, re.I)
    if m_dup2:
        dup_hit = True
        dup_names += re.findall(r"[A-Za-z0-9_.+\-\[\] ()]{2,100}\.jar", m_dup2.group(0), re.I)
    dup_ids = re.findall(r"Mod ID: '([A-Za-z0-9_.\-]+)' from mod files:", mc)
    if dup_ids:
        dup_hit = True
    m_dup4 = re.search(r"ModResolutionException: Duplicate[^\r\n]+", mc)
    if m_dup4:
        dup_hit = True
        dup_names += re.findall(r"[A-Za-z0-9_.+\-\[\] ()]{2,100}\.jar", m_dup4.group(0), re.I)
    if dup_hit:
        jars = _uniq([_clean_jar_name(x) for x in dup_names if _clean_jar_name(x)], cap=8)
        mids = _uniq([_clean_modid(x) for x in dup_ids if _clean_modid(x)], cap=8)
        shown = jars or mids
        add("检测到重复安装的模组（同一模组存在多个 jar）", [
            "每个模组在 mods 目录里只能保留一个文件；重复通常发生在手动又拖入了一个同名模组。",
            "将下面列出的多余模组移到 mods 目录外（不要直接删除，可先放进 mods_disabled 备份）后重试。",
        ], mods=shown, conf="high")

    # 模组不兼容 / 前置缺失（加载器自带精确说明）
    if "Incompatible mods found!" in mc:
        deps_txt = []
        for mm in re.finditer(r"Mod '([^'\n]{1,64})'[^\r\n]*?requires ([^\r\n]{1,100})", mc):
            deps_txt.append(f"{mm.group(1)} 需要 {mm.group(2)}")
        if not deps_txt:
            tail_after = mc.split("Incompatible mods found!", 1)[1][:3000]
            block = tail_after.split("\n\tat ", 1)[0]
            for ln in block.splitlines():
                s = ln.strip().lstrip("-•").strip()
                if s and "Some of your mods are incompatible" not in s and len(s) >= 8:
                    deps_txt.append(s[:110])
                if len(deps_txt) >= 3:
                    break
        pos_inc = mc.find("Incompatible mods found!")
        mods_m = re.findall(r"Mod '([^'\n]{1,64})'", mc[max(0, pos_inc - 1500):pos_inc + 4000])
        mods_clean = [_clean_modid(x) for x in mods_m if _clean_modid(x)]
        add("模组之间版本或依赖不兼容", [
            "加载器已明确指出部分模组与游戏版本或其他模组互不兼容，请查看下方详情。",
            "若冲突模组是自己额外添加的，先移出后重试；若为整合包自带，请截图下方详情反馈给房主对齐版本。",
        ], mods=mods_clean[:4], deps=deps_txt, conf="high")
    m_dep_miss = re.search(r"Missing or unsupported mandatory dependencies:([\s\S]{1,2500}?)(?:\n[^\t\r\n]|\Z)", mc)
    if m_dep_miss:
        dep_lines = []
        for ln in m_dep_miss.group(1).splitlines():
            s = ln.strip()
            if not s:
                continue
            if s.startswith(("at ", "Caused by:", "Exception", "java.")) and not re.match(r"^[a-z0-9_.\-]+\s*\(", s, re.I):
                continue
            dep_lines.append(s)
            if len(dep_lines) >= 4:
                break
        add("缺少必需的前置模组，或前置/MC/加载器版本不匹配", [
            "下方列出了加载器要求的缺失或不兼容依赖项：请让房主核对分享包是否漏传前置模组，或核对你额外装的模组版本。",
            "在整合包环境未与房主一致前反复重启不会解决该问题，先补齐缺失前置后再启动。",
        ], deps=dep_lines, conf="high")

    # 签名 / 材质过大 / 光影 OpenGL 1282 / NightConfig / Mod ID 超限 / 玩家手动 F3+C
    if "signer information does not match signer information of other classes in the same package" in mc:
        add("模组 jar 签名校验冲突", [
            "部分模组 jar 被二次打包或损坏导致类签名不一致。",
            "删除对应的同名模组后重新执行同步下载完整原版 jar。",
        ])
    if "Maybe try a lower resolution resourcepack?" in mc:
        add("材质包分辨率过高导致显存或内存不足", [
            "请暂时移除高清材质包或换用低分辨率版本后再进服。",
        ])
    if "1282: Invalid operation" in mc:
        add("光影或材质包引发 OpenGL 1282 错误", [
            "先关闭正在使用的光影，或移除最近添加的材质/资源包后重试。",
        ])
    if "com.electronwill.nightconfig.core.io.ParsingException: Not enough data available" in mc and not m_cfg and not m_cfg_type:
        add("配置文件内容不完整导致读取崩溃（NightConfig）", [
            "某个 .toml 配置文件被截断或为空（下载中断/强制关机写入未完成时常见）。",
            "可备份后清理 config 下体积为 0 或最近异常的 .toml 文件再重试，或安装 NightConfig Fixes 模组缓解。",
        ])
    if "maximum id range exceeded" in cr:
        add("模组方块/物品 ID 超出上限", [
            "常见于 1.12.2 及以下版本加装过多大型模组导致 ID 耗尽，需移除部分大型模组或减少 ID 占用。",
        ])
    if "Manually triggered debug crash" in cr:
        add("这是手动触发的调试崩溃（F3 + C）", [
            "游戏本身并没有故障，是按下了 F3+C 调试组合键导致的测试崩溃，直接重新进服即可。",
        ])

    # 明确点名的出错 Mod（日志与崩溃报告的高置信来源）
    det_mods = []
    m_caught = re.findall(r"Caught exception from ([^\r\n]+)", mc)
    if m_caught:
        names_raw = [x.strip().rstrip(",") for x in m_caught[-4:]]
        det_mods += _try_mod_names(names_raw, logs) or _names_or_raw(names_raw)
    m_lmc = re.search(r"LoaderExceptionModCrash: Caught exception from ([^\r\n]+)", cr)
    if m_lmc:
        nm_raw = m_lmc.group(1).strip()
        det_mods += _try_mod_names([nm_raw], logs) or _names_or_raw([nm_raw])
    m_mekey = re.search(r"Multiple entries with same key: ([^=\r\n]{1,80})", cr)
    if m_mekey:
        k0 = m_mekey.group(1).strip()
        det_mods += _try_mod_names([k0], logs) or _names_or_raw([k0])[:2]
    if cr and "-- MOD " in cr:
        # Forge 崩溃报告的异常 Mod 段以 `\n-- MOD <modid>` 开头，块内同时含 Mod File: 与 Failure message:
        chunks = re.split(r"\n-- MOD\s+", "\n" + cr)
        for ch in chunks[1:][-3:]:
            seg = ch[:3000]
            header_m = re.match(r"([^\s\r\n\-]+)", seg)
            m_mfile = re.search(r"Mod File:\s*([^\r\n]+)", seg)
            has_fail = "Failure message:" in seg or "Exception message:" in seg
            if not has_fail and not m_mfile:
                continue
            got_jar = False
            if m_mfile and ".jar" in m_mfile.group(1).lower():
                cj = _clean_jar_name(m_mfile.group(1))
                if cj:
                    det_mods.append(cj)
                    got_jar = True
            if not got_jar:
                c_id = _clean_modid(header_m.group(1)) if header_m else ""
                if c_id:
                    det_mods += _try_mod_names([c_id], logs) or [c_id]
    if det_mods:
        ms = _uniq(det_mods, cap=6)
        add(f"确认出错模组：{ms[0]}" if len(ms) == 1 else f"以下模组导致游戏出错（共 {len(ms)} 项线索）", [
            "可以先临时把下列模组移到 mods 目录外（备份不删除）再启动，观察是否恢复正常。",
            "若该模组是房主整合包自带的，请把这个结论截图发给房主一起核对版本或配置。",
        ], mods=ms, conf="high")

    # 非空文本但极短（程序几乎没输出就退出，通常是 JVM 参数错误或无法启动）
    if not results and mc and ("at net." not in mc and "INFO]" not in mc) and len(mc.strip()) < 120 and not hs and not cr:
        add("游戏启动后几乎立即退出（无有效 Minecraft 日志输出）", [
            "通常是 Java 路径无效、启动参数错误或运行库缺失，导致 Java 进程刚启动就退出。",
            "点「再次启动」前建议先重新执行一次「一键补齐/同步」以校验运行库与 Java 环境完整性。",
        ], conf="medium")

    if results:
        return _pack_results(results, logs, default_conf="high")

    # =======================================================================
    # 第二优先级 Crit2：Mixin 注入失败、Fabric 方案、Suspected Mods、Forge 错误屏
    # =======================================================================
    c2_results = []

    def add2(headline, items, mods=None, deps=None, conf="medium"):
        h = _redact_blobs(headline, 80)
        its = [_redact_blobs(x, 200) for x in (items or []) if str(x or "").strip()]
        ms = [m for m in _uniq(mods or [], cap=8) if _SAFE_JAR_RE.match(m) or _SAFE_ID_RE.match(m)]
        ds = [_redact_blobs(d, 130) for d in _uniq(deps or [], cap=4)]
        if h:
            c2_results.append((h, its[:max_items], ms, ds, conf))

    mixin_srcs = [s for s in (mc, cr) if s]
    mixin_handled = False
    for txt in mixin_srcs:
        is_mix = any(k in txt for k in (
            "Mixin prepare failed ", "Mixin apply failed ", "MixinApplyError", "MixinTransformerError",
            "mixin.injection.throwables.", ".json] FAILED during ",
        ))
        if not is_mix:
            continue
        mixin_handled = True
        mod_m = re.search(r"from mod ([^./\s\]]+)\] from", txt) or re.search(r"for mod ([^./\s]+) failed", txt)
        found_mix = []
        if mod_m:
            cm = _clean_modid(mod_m.group(1))
            found_mix = _try_mod_names([cm] if cm else [], logs) or ([cm] if cm else [])
        if not found_mix:
            json_names = re.findall(r"[ \[\{\(]([^ \[\{\(\n]+\.[^ \n]+)\.json", txt)
            for jn in json_names[:4]:
                cleaned = jn.replace("mixins", "mixin").replace(".mixin", "").replace("mixin.", "")
                cand = _try_mod_names([cleaned], logs)
                found_mix.extend(cand)
        found_mix = _uniq(found_mix, cap=5)
        add2(
            f"模组 Mixin 注入失败（{found_mix[0]}）" if len(found_mix) == 1 else ("模组 Mixin 注入失败" if not found_mix else f"模组 Mixin 注入失败（涉及 {len(found_mix)} 项线索）"),
            [
                "Mixin 失败代表该模组试图修改的游戏代码与当前环境不一致（常见于模组版本与 MC/加载器版本不匹配，或与其他修改同处代码的模组冲突）。",
                "可先临时移出下方可疑模组测试；若是整合包自带模组，请把结论发给房主核对客户端与服务端模组版本是否完全一致。",
            ],
            mods=found_mix, conf="medium" if found_mix else "low",
        )
        break

    # Fabric 给出的解决方案（中英文三种日志模板）
    fab_sol = []
    for marker in (
        "A potential solution has been determined:",
        "A potential solution has been determined, this may resolve your problem:",
        "确定了一种可能的解决方法，这样做可能会解决你的问题：",
    ):
        if marker in mc:
            seg = mc.split(marker, 1)[1][:2000]
            for ln in seg.splitlines()[1:]:
                s = ln.strip()
                if s.startswith("-"):
                    s2 = s.lstrip("- ").strip()
                    if s2:
                        fab_sol.append(s2)
            if fab_sol:
                break
    if fab_sol:
        add2("Fabric 提供了明确的解决方案", ["按 Fabric 给出的建议处理以下事项："], deps=fab_sol[:4], conf="high")
        return _pack_results(c2_results, logs)

    if not mixin_handled and "due to errors, provided by '" in mc:
        m_due = re.search(r"due to errors, provided by '([^']{1,64})'", mc)
        if m_due:
            cm = _clean_modid(m_due.group(1))
            ms = _try_mod_names([cm] if cm else [], logs) or ([cm] if cm else [])
            add2("模组加载失败：Fabric 定位到具体模组" if not ms else f"模组加载失败：{ms[0]}", [
                "Fabric 明确指出该模组初始化时报错，可先临时移出该模组测试。",
            ], mods=ms, conf="high")

    if cr and "Suspected Mod" in cr:
        sec = cr.split("Suspected Mod", 1)[1].split("Stacktrace", 1)[0]
        if not sec.lstrip().startswith(": None") and not sec.lstrip().startswith("s: None"):
            sus = re.findall(r"\n\t[^\(\t]+\(([^)\n]+)\)", sec)
            ms = []
            for s in sus:
                ms += _try_mod_names([s], logs) or []
                cm = _clean_modid(s)
                if cm:
                    ms.append(cm)
            ms = _uniq(ms, cap=5)
            if ms:
                add2("崩溃报告标记的可疑模组（Suspected Mod）", [
                    "这是游戏加载器给出的嫌疑名单（仅供参考，不一定 100% 准确）：可依次临时移出验证。",
                ], mods=ms, conf="medium")

    if "An exception was thrown, the game will display an error screen and halt." in mc and not c2_results:
        m_ex = re.search(r"the game will display an error screen and halt\.[\r\n]+[^\r\n]*?([A-Za-z0-9_.$]*Exception)(?::\s*([^\r\n]{0,100}))?", mc)
        ex_cls = m_ex.group(1).split(".")[-1] if m_ex else "Exception"
        add2(f"Forge 捕获到异常：{ex_cls}", [
            "Forge 捕获到了未处理的模组异常，详细报错位置可在下方日志中搜索 Exception 查看。",
        ], conf="medium")

    if c2_results:
        return _pack_results(c2_results, logs)

    # =======================================================================
    # 第三优先级：堆栈关键字分析（仅当安装了模组加载器时进行，避免纯原版误判）
    # =======================================================================
    if any(k in all_txt for k in ("orge", "abric", "uilt", "iteloader")):
        kws = _analyze_stack_keywords(_stack_segments(logs))
        if kws:
            names = _try_mod_names(kws, logs)
            if names:
                return _pack_results([(
                    f"堆栈分析怀疑模组：{names[0]}" if len(names) == 1 else "堆栈分析定位到若干可疑模组",
                    [
                        "根据崩溃堆栈中反复出现的非系统包名定位到上述模组（属于高参考价值线索，但不能 100% 确定是唯一元凶）。",
                        "可依次临时移出上述模组启动验证；确认是某个模组引发后再决定是否升级或更换它。",
                    ],
                    _uniq(names, cap=5), [], "medium",
                )], logs)
            clean_hints = [w for w in kws if _SAFE_TOKEN_HINT_RE.match(w)][:5]
            if clean_hints:
                return {
                    "headline": "堆栈分析找到可疑代码线索（未对应到具体 jar）",
                    "items": [
                        "以下关键词来自报错调用栈的非系统代码段，若你装了名字相近的模组可优先排查：" + "、".join(clean_hints),
                        "若无法对应到具体模组，请把下方错误报告文件或日志尾部发给房主协助定位。",
                    ],
                    "mods": [], "deps": [], "confidence": "low",
                    "report_name": logs["crash_name"],
                }

    # =======================================================================
    # 第四优先级 Crit3：低优先级补充（Mod resolution failed / 实例创建失败 / 方块与实体位置）
    # =======================================================================
    c3_results = []
    if "Mod resolution failed" in mc:
        c3_results.append(("模组依赖解析失败（Mod resolution failed）", [
            "常见于 Fabric 前置模组缺失或模组之间版本要求互相冲突，请查看上方/下方日志中的依赖说明。",
        ], [], [], "medium"))
    m_fmi = re.search(r"Failed to create mod instance\. (?:ModID:\s*([^,\s\r\n]+)|ModId\s+([^\s\r\n]+)\s+for )", mc)
    if m_fmi:
        mid = _clean_modid(m_fmi.group(1) or m_fmi.group(2) or "")
        ms = _try_mod_names([mid] if mid else [], logs) or ([mid] if mid else [])
        c3_results.append(("模组实例初始化失败" + (f"（{ms[0]}）" if ms else ""), [
            "模组在创建实例阶段抛异常，可能是该模组自身 Bug 或与当前环境不兼容；可先临时移出该模组验证。",
        ], ms, [], "medium"))
    m_ent = re.search(r"Entity Type:\s*([A-Za-z0-9_.:]+)", cr)
    if m_ent or "Description: Ticking entity" in cr or "Entity's Exact location: " in cr:
        eid = m_ent.group(1) if m_ent else ""
        ceid = eid if eid and _SAFE_ID_RE.match(eid) else ""
        c3_results.append((f"世界中的实体导致崩溃（{ceid}）" if ceid else "世界中的实体导致崩溃（Ticking entity）", [
            "某个生物或掉落物等实体在更新时抛异常。可以让房主在服务器中先备份存档，再到对应区域清理异常实体（如使用 /kill 指令指定类型）后重进。",
            "若是朋友刚进入特定坐标附近就闪退而其他人正常，基本可确定是人物附近存在异常实体。",
        ], [], [], "medium"))
    m_blk = re.search(r"Block:\s*Block\{([^}\r\n]{1,64})\}[\s\S]{0,200}?Block location: World:\s*(\([^\)\r\n]{1,40}\))", cr)
    if m_blk:
        bid = m_blk.group(1) if _SAFE_ID_RE.match(m_blk.group(1)) else ""
        loc = m_blk.group(2) if re.fullmatch(r"\(\s*-?\d+\s*,\s*-?\d+\s*,\s*-?\d+\s*\)", m_blk.group(2)) else ""
        c3_results.append((f"特定方块更新导致崩溃（{bid or '未知方块'} {loc}）".strip(), [
            "可让房主备份存档后移除/替换该坐标处的异常方块（方块实体如箱子/机器常因数据异常崩溃）。",
        ], [], [], "medium"))

    if c3_results:
        return _pack_results(c3_results, logs)

    # 兜底：确实非零退出但以上特征都没命中
    rc_txt = f"（退出码 {int(exit_code)}）" if isinstance(exit_code, int) and exit_code != 0 else ""
    return {
        "headline": f"游戏异常退出{rc_txt}，暂未匹配到已知典型原因",
        "items": [
            "可以展开下方日志，搜索最后一个 Exception / ERROR 行查看具体报错。",
            "若刚手动增删过模组或修改过配置，先撤回最近改动再试；若首次进服即退出，确认房主客户端与朋友的模组列表完全一致。",
            "求助时请发送错误报告文件（crash-reports 目录）或日志文件，而不只是拍一张报错截图。",
        ],
        "mods": [], "deps": [], "confidence": "low", "report_name": logs["crash_name"],
    }


def _pack_results(results, logs: dict, default_conf: str = "medium") -> dict:
    """把多条命中规则合并为紧凑结果：headline 取前两条，items 去重最多 4 条，mods/deps 汇总。"""
    heads = _uniq([r[0] for r in results], cap=2)
    headline = heads[0] if len(heads) == 1 else " / ".join(heads)
    if len(headline) > 85:
        headline = heads[0]
    items, mods, deps = [], [], []
    for _h, its, ms, ds, _c in results:
        items.extend(its)
        mods.extend(ms)
        deps.extend(ds)
    conf = "high" if any(r[4] == "high" for r in results) else default_conf
    return {
        "headline": headline[:85],
        "items": _uniq(items, cap=4),
        "mods": _uniq(mods, cap=8),
        "deps": _uniq(deps, cap=4),
        "confidence": conf,
        "report_name": logs.get("crash_name") or "",
    }
