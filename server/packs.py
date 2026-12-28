# -*- coding: utf-8 -*-
"""Server Pack 只读识别、上传暂存与安全初始化。"""
import json, os, re, shutil, subprocess, threading, time, zipfile
from pathlib import Path
from .config import load_settings, _load_instances, BASE
# ======================= Pack wizard (read-only inspection + safe init) =======================
PACK_STAGING = BASE / "data" / "pack-staging"
PACK_STAGING.mkdir(parents=True, exist_ok=True)
PACK_MAX_UPLOAD = 2 * 1024 ** 3
PACK_MAX_ENTRIES = 20000
PACK_MAX_TOTAL = 6 * 1024 ** 3
PACK_MAX_SINGLE = 2 * 1024 ** 3
PACK_TEXT_LIMIT = 256 * 1024
PACK_STAGE_RE = re.compile(r"^[a-f0-9]{16,40}\.(zip|mrpack)$")
CLIENT_MOD_HINTS = ("iris", "sodium", "oculus", "rubidium", "embeddium", "optifine",
                    "dynamicfps", "entityculling", "continuity", "citresewn")
SCRIPT_EXTS = (".bat", ".cmd", ".ps1", ".sh", ".vbs", ".command")


SERVICE_ID = "mc-kai-fu-tai"
API_VERSION = 2
_PACK_INIT_LOCK = threading.Lock()


def capabilities():
    return {"ok": True, "service": SERVICE_ID, "api_version": API_VERSION, "version": API_VERSION,
            "pack_wizard": True, "pack_init": True, "instance_isolation": True, "java_probe": True,
            "switch_start": True, "rules_import": True, "mods_disable": True,
            "tools": True, "mod_download": True, "mrpack_convert": True,
            "mod_recycle": True, "skin_offline_setup": True}


def _java_probe(java_path):
    jp = Path(java_path or "")
    if not java_path:
        return {"status": "unconfigured", "path": "", "detail": "未配置 Java 路径"}
    if not jp.exists():
        return {"status": "missing", "path": java_path, "detail": "配置的 Java 文件不存在"}
    try:
        cp = subprocess.run([str(jp), "-version"], capture_output=True, text=True, timeout=8,
                            creationflags=0x08000000 if os.name == "nt" else 0)
        txt = (cp.stderr or "") + "\n" + (cp.stdout or "")
        m = re.search(r'version\s+"([^"]+)"', txt)
        ver = m.group(1) if m else ""
        major = None
        if ver:
            if ver.startswith("1."):
                try:
                    major = int(ver.split(".")[1])
                except Exception:
                    major = None
            else:
                try:
                    major = int(re.match(r"(\d+)", ver).group(1))
                except Exception:
                    major = None
        if cp.returncode == 0 and ver:
            return {"status": "ok", "path": java_path, "version": ver, "major": major,
                    "detail": f"Java {ver}（仅执行 java -version 探测）"}
        return {"status": "unknown", "path": java_path, "version": ver, "major": major,
                "detail": f"无法解析 Java 版本（退出码 {cp.returncode}）"}
    except Exception as e:
        return {"status": "unknown", "path": java_path, "detail": f"Java 探测失败：{e}"}


def _required_java(mc_version):
    if not mc_version:
        return None
    m = re.match(r"^1\.(\d+)(?:\.(\d+))?", str(mc_version))
    if not m:
        return None
    minor = int(m.group(1)); patch = int(m.group(2) or 0)
    if minor >= 21 or (minor == 20 and patch >= 5):
        return 21
    if minor >= 18:
        return 17
    if minor == 17:
        return 17
    return 8


_WIN_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _safe_win_segment(part: str) -> bool:
    """单个 zip 路径段是否能在 Windows 安全落盘（防 NTFS 流 `:`、盘符、设备名、尾随点/空格与控制字符）。"""
    if not part or part == "..":
        return False
    if part.endswith((" ", ".")):
        return False
    if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in part):
        return False
    base = part.split(".", 1)[0].strip().upper()
    if base in _WIN_RESERVED:
        return False
    return True


def _clean_zip_name(name):
    if not name or "\x00" in name:
        return None
    n = str(name).replace("\\", "/")
    while n.startswith("./"):
        n = n[2:]
    if not n:
        return ""
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        return None
    parts = []
    for part in n.split("/"):
        if part in ("", "."):
            continue
        if not _safe_win_segment(part):
            return None
        parts.append(part)
    return "/".join(parts)


def _is_symlink_info(info):
    import stat as _stat
    mode = (info.external_attr >> 16) & 0xFFFF
    try:
        return _stat.S_ISLNK(mode)
    except Exception:
        return False


def _read_props_text(text):
    out = {}
    for line in str(text).splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _detect_loader(logical_paths):
    neo = re.compile(r"^libraries/net/neoforged/neoforge/([^/]+)/(win_args|unix_args)\.txt$")
    forge = re.compile(r"^libraries/net/minecraftforge/forge/([^/]+)/(win_args|unix_args)\.txt$")
    found = {"loader": "", "version": "", "win_args": "", "unix_args": "", "mc": ""}
    for p in logical_paths:
        low = p.lower()
        m = neo.match(low)
        if m:
            found["loader"] = "NeoForge"; found["version"] = m.group(1)
            found[m.group(2)] = p
            mm = re.match(r"^(\d+)\.(\d+)", m.group(1))
            if mm:
                found["mc"] = f"1.{int(mm.group(1))}.{int(mm.group(2))}"
            continue
        m = forge.match(low)
        if m:
            found["loader"] = "Forge"; found["version"] = m.group(1)
            found[m.group(2)] = p
            mm = re.match(r"^(\d+\.\d+(?:\.\d+)?)-", m.group(1))
            if mm:
                found["mc"] = mm.group(1)
    if not found["loader"]:
        for p in logical_paths:
            low = p.lower()
            if low.endswith("fabric-server-launch.jar") or low.endswith("fabric-server-launcher.properties"):
                found["loader"] = "Fabric"; found["version"] = "unknown"; break
    return found


def _collect_from_zip(zpath, source_meta):
    import zipfile
    p = Path(zpath)
    if not p.exists() or not p.is_file():
        return {"ok": False, "kind": "invalid_archive", "error": "文件不存在"}
    try:
        zf = zipfile.ZipFile(p)
    except Exception as e:
        return {"ok": False, "kind": "invalid_archive", "error": f"不是有效的 ZIP 压缩包：{e}"}
    with zf:
        infos = zf.infolist()
        if len(infos) == 0:
            return {"ok": False, "kind": "empty", "error": "压缩包为空"}
        if len(infos) > PACK_MAX_ENTRIES:
            return {"ok": False, "kind": "unsafe_archive", "error": f"压缩包条目过多（{len(infos)} > {PACK_MAX_ENTRIES}），已拒绝"}
        total = 0
        raw = []
        unsafe = []
        for info in infos:
            clean = _clean_zip_name(info.filename)
            if clean is None:
                unsafe.append(info.filename[:160])
                continue
            if _is_symlink_info(info):
                unsafe.append("symlink:" + info.filename[:140])
                continue
            if info.file_size > PACK_MAX_SINGLE:
                unsafe.append("single>limit:" + info.filename[:120])
                continue
            total += info.file_size
            raw.append((info, clean))
        if total > PACK_MAX_TOTAL:
            unsafe.append(f"uncompressed total {total} > {PACK_MAX_TOTAL}")
        files = [clean for info, clean in raw if not info.is_dir() and clean]
        tops = set(f.split("/")[0] for f in files)
        prefix = ""
        if len(tops) == 1 and files and all("/" in f for f in files):
            only = next(iter(tops))
            if not any(f == only for f in files):
                prefix = only + "/"
        logical = []
        info_by_logical = {}
        for info, clean in raw:
            if not clean:
                continue
            rel = clean[len(prefix):] if prefix and clean.startswith(prefix) else clean
            if not rel:
                continue
            if info.is_dir():
                continue
            logical.append(rel)
            info_by_logical[rel] = info
        def read_text(rel, limit=PACK_TEXT_LIMIT):
            info = info_by_logical.get(rel) or info_by_logical.get(rel.lower())
            if not info or info.file_size > limit:
                return ""
            try:
                with zf.open(info) as fh:
                    return fh.read(limit).decode("utf-8", errors="replace")
            except Exception:
                return ""
        return _build_identify_dict(
            format="zip", source_name=p.name, source_path=str(p), size_bytes=p.stat().st_size,
            entries=len(infos), prefix=prefix, logical=logical, unsafe=unsafe,
            read_text_fn=read_text, stage_id=source_meta.get("stage_id", ""),
        )


def _collect_from_dir(dirpath, source_meta):
    p = Path(dirpath)
    if not p.exists() or not p.is_dir():
        return {"ok": False, "kind": "directory_not_server", "error": "目录不存在"}
    logical = []
    unsafe = []
    try:
        for root, dirs, files in os.walk(p):
            relroot = os.path.relpath(root, p)
            depth = 0 if relroot == "." else relroot.count(os.sep) + 1
            if depth > 4:
                dirs[:] = []
                continue
            if relroot != ".":
                dirs[:] = [d for d in dirs if d not in ("world", "world_nether", "world_the_end", "logs", "cache", "backups", ".git")]
            for fn in files:
                rel = fn if relroot == "." else os.path.join(relroot, fn)
                rel = rel.replace("\\", "/")
                if len(logical) > PACK_MAX_ENTRIES:
                    break
                logical.append(rel)
    except Exception as e:
        return {"ok": False, "kind": "directory_not_server", "error": f"无法读取目录：{e}"}
    def read_text(rel, limit=PACK_TEXT_LIMIT):
        fp = p / rel
        try:
            if fp.exists() and fp.is_file() and fp.stat().st_size <= limit:
                return fp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            pass
        return ""
    total_size = 0
    try:
        for f in p.iterdir():
            if f.is_file():
                total_size += f.stat().st_size
    except Exception:
        pass
    return _build_identify_dict(
        format="directory", source_name=p.name, source_path=str(p), size_bytes=total_size,
        entries=len(logical), prefix="", logical=logical, unsafe=unsafe,
        read_text_fn=read_text, stage_id="", is_dir=True,
    )


def _build_identify_dict(format, source_name, source_path, size_bytes, entries, prefix, logical, unsafe,
                         read_text_fn, stage_id="", is_dir=False):
    lower_all = [x.lower() for x in logical]
    lset = set(lower_all)
    loader = _detect_loader(logical)
    mod_jars = [x for x in logical if x.lower().startswith("mods/") and x.lower().endswith(".jar")]
    mod_names = [x.rsplit("/", 1)[-1] for x in mod_jars]
    client_risks = sorted({n for n in mod_names for h in CLIENT_MOD_HINTS if h in n.lower()})
    config_count = sum(1 for x in lower_all if x.startswith("config/"))
    scripts = [x for x in logical if x.lower().endswith(SCRIPT_EXTS)]
    props_txt = read_text_fn("server.properties")
    props = _read_props_text(props_txt) if props_txt else {}
    has_eula = "eula.txt" in lset
    has_props = "server.properties" in lset
    online_raw = props.get("online-mode")
    online_mode = True if str(online_raw).lower() == "true" else (False if str(online_raw).lower() == "false" else None)
    try:
        port = int(props.get("server-port") or 25565)
    except Exception:
        port = 25565
    level_name = props.get("level-name", "world")
    has_mods_dir = any(x.startswith("mods/") for x in lower_all) or "mods" in lset or bool(mod_jars)
    client_markers = [m for m in ("manifest.json", "modlist.html", "minecraftinstance.json", "instance.cfg",
                                  "mmc-pack.json", "modrinth.index.json") if m in lset]
    has_overrides = any(x.startswith("overrides/") for x in lower_all) or any(x.startswith("server-overrides/") for x in lower_all)
    has_libraries = any(x.startswith("libraries/") for x in lower_all)
    mrpack_info = None
    mrpack_text = read_text_fn("modrinth.index.json") if "modrinth.index.json" in lset else ""
    if mrpack_text and format == "zip":
        from .pack_convert import parse_mrpack_index_text
        mrpack_info = parse_mrpack_index_text(mrpack_text)
        if mrpack_info.get("loader"):
            loader["loader"] = mrpack_info["loader"]
            loader["version"] = mrpack_info["loader_version"]
        if mrpack_info.get("mc"):
            loader["mc"] = mrpack_info["mc"]
        ov_props_txt = read_text_fn("server-overrides/server.properties") or read_text_fn("overrides/server.properties")
        if ov_props_txt and not has_props:
            props = _read_props_text(ov_props_txt)
            online_raw = props.get("online-mode")
            online_mode = True if str(online_raw).lower() == "true" else (False if str(online_raw).lower() == "false" else None)
            try:
                port = int(props.get("server-port") or 25565)
            except Exception:
                port = 25565

    kind = "unknown"
    summary = ""
    missing = []
    notes = []
    if unsafe:
        kind = "unsafe_archive"
        summary = "压缩包含越界路径、符号链接或超出大小限制的条目，已拒绝作为可初始化包。"
        notes.append("拒绝原因示例：" + "; ".join(unsafe[:3]))
    elif mrpack_info is not None:
        from .pack_convert import mrpack_can_init
        can_m, m_reason = mrpack_can_init(mrpack_info)
        kind = "client_pack_mrpack"
        st = mrpack_info.get("stats", {})
        if can_m:
            summary = (f"这是 Modrinth 客户端整合包（{mrpack_info.get('loader')} {mrpack_info.get('loader_version')} / MC {mrpack_info.get('mc')}），"
                       f"含 {st.get('server_mods', 0)} 个服务端模组（跳过 {st.get('skipped_client_only', 0)} 个纯客户端项）；"
                       "可在你显式确认后自动下载官方加载器服务端与整合包模组并转换初始化。")
        else:
            summary = "识别为 Modrinth .mrpack 整合包，但暂不能安全自动转换：" + (m_reason or "包结构不安全")
            missing.append(m_reason or "安全的包结构")
    elif loader["loader"] in ("NeoForge", "Forge"):
        if loader["win_args"] and has_mods_dir:
            kind = "server_pack_supported"
            summary = f"检测到 {loader['loader']} {loader['version']} 服务端结构与启动参数文件，可安全初始化到新的独立实例（仅结构验证，未启动验证）。"
        elif loader["unix_args"] and not loader["win_args"]:
            kind = "server_pack_needs_setup"
            summary = "检测到服务端参数文件但缺少 Windows 用的 win_args.txt，当前后端无法直接启动。"
            missing.append(loader["unix_args"].replace("unix_args.txt", "win_args.txt"))
        else:
            kind = "server_pack_needs_setup"
            summary = "检测到加载器文件，但缺少 libraries/.../win_args.txt（可能需要安装器生成启动参数；向导不会运行安装器）。"
            missing.append("libraries/.../win_args.txt")
        if not has_mods_dir:
            missing.append("mods/")
            kind = "server_pack_needs_setup"
            summary = "缺少 mods/ 目录，不能视为完整服务端包。"
    elif loader["loader"] == "Fabric":
        kind = "server_pack_unsupported"
        summary = "检测到 Fabric 服务端包；当前后端仅支持 NeoForge/Forge 的 @win_args.txt 启动方式，需要额外组件/适配，暂不支持初始化。"
    elif client_markers or (has_overrides and not has_libraries):
        kind = "client_modpack"
        summary = "这是客户端整合包/索引（含 " + (", ".join(client_markers[:3]) or "overrides/") + "，缺少服务端 libraries 与启动参数），不能直接当服务端；请使用整合包作者提供的 Server Pack。"
        missing += ["服务端 libraries/", "libraries/.../win_args.txt"]
    elif has_props and (has_mods_dir or has_libraries or scripts):
        kind = "server_pack_needs_setup"
        summary = "看起来是服务端文件，但未检测到可确认的 NeoForge/Forge 启动参数（win_args.txt），暂不支持自动初始化。"
        missing.append("libraries/.../win_args.txt")
    elif is_dir:
        kind = "directory_not_server"
        summary = "该目录不像已有服务端目录：未同时找到 server.properties 与 mods/，也未找到加载器启动参数。"
        missing += ["server.properties", "mods/"]
    else:
        kind = "unknown"
        summary = "无法识别该压缩包类型（不是完整的 NeoForge/Forge Server Pack，也不是常见客户端整合包格式）。"
        missing += ["server.properties", "mods/", "libraries/.../win_args.txt"]

    if is_dir and kind not in ("unsafe_archive",):
        if has_props and has_mods_dir and loader["loader"] in ("NeoForge", "Forge") and loader["win_args"]:
            kind = "existing_server_dir"
            summary = "检测到已有服务端目录（server.properties + mods + 加载器启动参数），可只读识别后直接注册为实例，不会移动或改写任何文件。"
        elif has_props and has_mods_dir:
            kind = "existing_server_dir"
            summary = "检测到已有服务端目录（server.properties + mods）；注册后可启动，但启动参数/加载器仍需运行时确认（不会改写文件）。"
            if not loader["loader"]:
                notes.append("未检测到 libraries/.../win_args.txt；后端启动时可能报错，仅注册不修改目录。")

    checks = []
    checks.append({"key": "format", "label": "包格式", "status": "ok" if not unsafe else "warn",
                   "detail": ("ZIP 压缩包" if format == "zip" else "本机目录") + f" · {entries} 个条目" + (f" · 顶层目录 {prefix.rstrip('/')}" if prefix else "")})
    if unsafe:
        checks.append({"key": "safety", "label": "路径与压缩安全", "status": "warn", "detail": "存在不安全条目（越界路径/符号链接/超限），已拒绝初始化：" + "; ".join(unsafe[:3])})
    else:
        checks.append({"key": "safety", "label": "路径与压缩安全", "status": "ok", "detail": "未发现 ../ 越界、绝对路径、符号链接或超限条目"})
    if loader["loader"]:
        lv = f"{loader['loader']} {loader['version']}"
        checks.append({"key": "loader", "label": "加载器", "status": "ok", "detail": f"{lv}（来自文件路径，未启动验证）"})
    else:
        checks.append({"key": "loader", "label": "加载器", "status": "warn", "detail": "未检测到 NeoForge / Forge / Fabric 标记；无法确认启动方式"})
    if loader["win_args"]:
        checks.append({"key": "win_args", "label": "启动参数文件", "status": "ok", "detail": loader["win_args"]})
    elif mrpack_info is not None and kind == "client_pack_mrpack":
        checks.append({"key": "win_args", "label": "启动参数文件", "status": "info",
                       "detail": "转换初始化时由官方加载器安装器生成 win_args.txt（需你显式确认下载并运行官方安装器）"})
    else:
        checks.append({"key": "win_args", "label": "启动参数文件", "status": "warn", "detail": "缺少 libraries/.../win_args.txt（Windows 启动所需；向导不会运行安装器生成）"})
    if loader["mc"]:
        checks.append({"key": "mc_version", "label": "Minecraft 版本", "status": "info",
                       "detail": f"从路径推断为 {loader['mc']}（未启动验证；请核对整合包说明）"})
    else:
        checks.append({"key": "mc_version", "label": "Minecraft 版本", "status": "info", "detail": "无法从文件推断 MC 版本；需人工确认"})
    cfg = load_settings()
    jp = cfg.get("java_path", "")
    jprobe = _java_probe(jp)
    need_java = _required_java(loader["mc"])
    if jprobe.get("status") == "ok":
        major = jprobe.get("major")
        if need_java and major and major < need_java:
            checks.append({"key": "java", "label": "Java 运行时", "status": "warn",
                           "detail": f"当前 Java {jprobe.get('version')}（主版本 {major}），该 MC 版本通常需要 Java {need_java}；可在环境设置中修改路径"})
        elif need_java and major:
            checks.append({"key": "java", "label": "Java 运行时", "status": "ok",
                           "detail": f"{jprobe.get('detail')}，满足推断版本所需 Java {need_java}"})
        else:
            checks.append({"key": "java", "label": "Java 运行时", "status": "info", "detail": f"{jprobe.get('detail')}；所需 Java 版本无法推断"})
    else:
        checks.append({"key": "java", "label": "Java 运行时", "status": "warn",
                       "detail": f"{jprobe.get('detail')}（全局 Java 路径：{jp or '未配置'}；可在环境设置中修改，向导不会下载/安装 Java）"})
    conflict = []
    try:
        for x in _load_instances().get("list", []):
            if int(x.get("port") or 25565) == port:
                conflict.append(x.get("name") or x.get("id"))
    except Exception:
        pass
    if conflict:
        checks.append({"key": "port", "label": "端口占用", "status": "warn",
                       "detail": f"server.properties / 默认端口 {port} 已被现有实例使用：{', '.join(conflict[:4])}（同一时间只运行一个实例；可后续改端口）"})
    else:
        checks.append({"key": "port", "label": "端口占用", "status": "ok",
                       "detail": f"端口 {port} 未与当前实例列表冲突" + ("" if has_props else "（未包含 server.properties，默认按 25565 估算）")})
    if has_props:
        checks.append({"key": "server_props", "label": "server.properties", "status": "ok",
                       "detail": f"level-name={level_name} · port={port} · online-mode={online_raw if online_raw is not None else '未设置'}"})
    else:
        checks.append({"key": "server_props", "label": "server.properties", "status": "info",
                       "detail": "包内未包含 server.properties（首次启动时由服务端生成默认配置；本向导不会代写）"})
    if has_eula:
        checks.append({"key": "eula", "label": "EULA", "status": "info", "detail": "包内已有 eula.txt（原样处理，不校验内容）"})
    else:
        checks.append({"key": "eula", "label": "EULA", "status": "info",
                       "detail": "未包含 eula.txt；首次启动前需按 Mojang EULA 同意（不在向导中自动写入）"})
    if online_mode is False:
        checks.append({"key": "online_mode", "label": "身份认证", "status": "warn",
                       "detail": "server.properties 中 online-mode=false（离线模式）：存在冒名与 UUID 变化风险；本向导不修改现有配置"})
    elif online_mode is True:
        checks.append({"key": "online_mode", "label": "身份认证", "status": "ok",
                       "detail": "server.properties 中 online-mode=true（正版验证）；如需离线联机必须在设置中显式修改并了解风险"})
    if client_risks:
        checks.append({"key": "mods", "label": "模组与端侧风险", "status": "warn",
                       "detail": f"mods/ 共 {len(mod_jars)} 个 jar，含疑似客户端渲染/优化 mod：{', '.join(client_risks[:5])}；服务端可能需要剔除（向导不会自动删除）"})
    elif kind == "client_pack_mrpack":
        st = (mrpack_info or {}).get("stats", {})
        checks.append({"key": "mods", "label": "整合包模组", "status": "ok",
                       "detail": f"索引含 {st.get('server_mods', 0)} 个服务端模组（转换时下载并校验哈希），跳过 {st.get('skipped_client_only', 0)} 个纯客户端项（zip 内未预置 jar）"})
    else:
        checks.append({"key": "mods", "label": "模组与端侧风险", "status": "ok" if has_mods_dir else "warn",
                       "detail": f"mods/ 共 {len(mod_jars)} 个 jar" + ("" if has_mods_dir else "（缺少 mods/ 目录）")})
    if scripts:
        checks.append({"key": "scripts", "label": "包内脚本", "status": "info",
                       "detail": f"发现 {len(scripts)} 个脚本（{', '.join(scripts[:4])} 等）：仅作为普通文件处理/原样解压，绝不执行；向导不会运行安装器或启动脚本"})
    checks.append({"key": "auth_skin", "label": "身份与皮肤说明", "status": "info",
                   "detail": "本向导初始化不自动修改 online-mode；初始化完成后可在「服务器规则 → 离线联机与皮肤」显式配置（自动备份原配置、按实例版本匹配 TrueUUID / SkinsRestorer 并核验内部模组描述符）。"})

    init_supported = False
    init_reason = ""
    if kind == "server_pack_supported" and not unsafe:
        init_supported = True
    elif kind == "client_pack_mrpack" and mrpack_info is not None and not unsafe:
        from .pack_convert import mrpack_can_init
        init_supported, init_reason = mrpack_can_init(mrpack_info)
    if not init_supported and not init_reason:
        init_reason = "当前包类型不支持安全初始化：" + summary
    pack_name = re.sub(r"\.(zip|mrpack)$", "", source_name, flags=re.I)
    if mrpack_info is not None and mrpack_info.get("name"):
        pack_name = mrpack_info["name"]
    detected_mpack = {}
    if mrpack_info is not None:
        st = mrpack_info.get("stats", {})
        detected_mpack = {
            "init_mode": "mrpack_convert", "mrpack_name": mrpack_info.get("name"),
            "mrpack_server_mods": st.get("server_mods", 0),
            "mrpack_client_only_skipped": st.get("skipped_client_only", 0),
            "mrpack_loader_slug": mrpack_info.get("loader_slug"),
        }
    return {
        "ok": True, "kind": kind, "summary": summary, "format": format,
        "init_supported": init_supported, "init_reason": init_reason,
        "source": {"type": "upload" if stage_id else format, "path": source_path, "stage_id": stage_id,
                   "name": source_name, "size_bytes": size_bytes, "entries": entries,
                   "wrapper_prefix": prefix},
        "detected": {
            "pack_name": pack_name, "loader": loader["loader"], "loader_version": loader["version"],
            "mc_version": loader["mc"], "mc_version_inferred": bool(loader["mc"]),
            "mods_count": len(mod_jars), "mods_dir": has_mods_dir, "client_mod_risk": client_risks,
            "config_count": config_count, "has_server_properties": has_props, "has_eula": has_eula,
            "online_mode": online_mode, "server_port": port, "level_name": level_name,
            "win_args_path": loader["win_args"], "unix_args_path": loader["unix_args"],
            "libraries": has_libraries, "scripts_count": len(scripts), "scripts_sample": scripts[:8],
            "next_launch_arg": loader["win_args"], **detected_mpack,
        },
        "checks": checks, "missing": missing, "notes": notes,
    }


def _resolve_pack_source(data):
    sid = (data.get("stage_id") or "").strip()
    if sid:
        if not PACK_STAGE_RE.match(sid):
            return None, "上传暂存标识无效"
        fp = PACK_STAGING / sid
        if not fp.exists():
            return None, "上传暂存文件已不存在，请重新拖入"
        return fp, ""
    raw = (data.get("path") or "").strip()
    if not raw:
        return None, "请提供本地目录/ZIP 路径，或拖入 ZIP 文件"
    return Path(raw), ""


def pack_identify(data):
    fp, err = _resolve_pack_source(data)
    if err:
        return {"ok": False, "error": err}
    try:
        if fp.is_dir():
            res = _collect_from_dir(fp, {"stage_id": (data.get("stage_id") or "").strip()})
        elif fp.is_file():
            meta = {"stage_id": (data.get("stage_id") or "").strip()}
            res = _collect_from_zip(fp, meta)
        else:
            return {"ok": False, "error": f"路径不存在：{fp}"}
    except Exception as e:
        return {"ok": False, "error": f"识别失败：{e}"}
    return res


def pack_stage_cleanup():
    try:
        now = time.time()
        for f in PACK_STAGING.iterdir():
            if f.is_file() and now - f.stat().st_mtime > 24 * 3600:
                f.unlink(missing_ok=True)
    except Exception:
        pass


def pack_delete_stage(stage_id):
    sid = (stage_id or "").strip()
    if not PACK_STAGE_RE.match(sid):
        return {"ok": False, "error": "无效的暂存标识"}
    try:
        (PACK_STAGING / sid).unlink(missing_ok=True)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def pack_init(data, mgr):
    """串行化 Server Pack 初始化：并发同目标/实例注册请求立即返回 busy，避免互相回滚/误删。"""
    if not _PACK_INIT_LOCK.acquire(blocking=False):
        return {"ok": False, "code": "busy", "error": "另一个 Server Pack 初始化操作正在进行，请稍后重试"}
    try:
        return _pack_init_impl(data, mgr)
    finally:
        _PACK_INIT_LOCK.release()


def _pack_init_impl(data, mgr):
    fp, err = _resolve_pack_source(data)
    if err:
        return {"ok": False, "error": err}
    if not fp.exists() or not fp.is_file():
        return {"ok": False, "error": "仅支持从 ZIP 文件安全初始化；目录请使用“注册已有服务端目录”"}
    target_raw = (data.get("target_dir") or "").strip()
    if not target_raw:
        return {"ok": False, "error": "请填写用于初始化新实例的新目录路径"}
    try:
        tp = Path(target_raw)
    except Exception:
        return {"ok": False, "error": "目标目录路径无效"}
    if not tp.is_absolute():
        return {"ok": False, "error": "目标目录必须是绝对路径"}
    if len(tp.parts) <= 1 or tp == Path(tp.anchor):
        return {"ok": False, "error": "目标目录不能是磁盘根目录"}
    try:
        resolved = tp.resolve()
    except Exception as e:
        return {"ok": False, "error": f"无法解析目标目录：{e}"}
    cfg = load_settings()
    protected = [Path(cfg.get("server_dir", ""))] if cfg.get("server_dir") else []
    try:
        for x in _load_instances().get("list", []):
            if x.get("dir"):
                protected.append(Path(x["dir"]))
    except Exception:
        pass
    for pr in protected:
        try:
            if pr.resolve() == resolved:
                return {"ok": False, "error": "目标目录与已有实例/全局服务端目录相同，已拒绝覆盖"}
        except Exception:
            pass
    existed = resolved.exists()
    if existed:
        if not resolved.is_dir():
            return {"ok": False, "error": "目标路径已存在且不是目录"}
        try:
            if any(resolved.iterdir()):
                return {"ok": False, "error": "目标目录已存在且非空，已拒绝覆盖（请选择全新或空目录）"}
        except Exception as e:
            return {"ok": False, "error": f"无法检查目标目录：{e}"}
    res = _collect_from_zip(fp, {"stage_id": (data.get("stage_id") or "").strip()})
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "源包识别失败"}
    if res.get("kind") == "client_pack_mrpack" and res.get("init_supported"):
        from .pack_convert import init_mrpack_into_target
        return init_mrpack_into_target(fp, res, data, mgr, resolved, existed)
    if res.get("kind") != "server_pack_supported" or not res.get("init_supported"):
        return {"ok": False, "error": res.get("init_reason") or res.get("summary") or "该包不支持安全初始化", "identify": res}
    import zipfile
    created_root = False
    extracted_files = 0
    extracted_bytes = 0
    created_files = []
    created_dirs = []

    def _rollback():
        """只删除本次调用登记的文件/目录；不对未知内容做 rmtree，保留既有空目录与并发/用户文件。"""
        errors = []
        for cp in reversed(created_files):
            try:
                Path(cp).unlink(missing_ok=True)
            except Exception as e:
                errors.append(f"{Path(cp).name}: {e}")
        for d in reversed(created_dirs):
            try:
                Path(d).rmdir()
            except Exception:
                pass
        if created_root:
            try:
                resolved.rmdir()
            except Exception as e:
                errors.append(f"目标根目录未能移除：{e}")
        return errors

    try:
        if not existed:
            resolved.mkdir(parents=True, exist_ok=False)
            created_root = True
        zf = zipfile.ZipFile(fp)
        with zf:
            prefix = res["source"]["wrapper_prefix"]
            infos = zf.infolist()
            total = 0
            plan = []
            for info in infos:
                clean = _clean_zip_name(info.filename)
                if clean is None or _is_symlink_info(info):
                    raise ValueError("包含不安全条目：" + info.filename[:120])
                if info.is_dir():
                    continue
                rel = clean[len(prefix):] if prefix and clean.startswith(prefix) else clean
                if not rel or rel.startswith("__MACOSX/"):
                    continue
                total += info.file_size
                if total > PACK_MAX_TOTAL:
                    raise ValueError("解压总大小超出限制")
                plan.append((info, rel))
            root_str = str(resolved).lower().rstrip("\\/")
            for info, rel in plan:
                dest = resolved.joinpath(*rel.split("/"))
                dest_str = str(dest.resolve()).lower()
                if not (dest_str == root_str or dest_str.startswith(root_str + os.sep)):
                    raise ValueError("条目越出目标目录：" + rel[:120])
                # 逐级创建缺失子目录并登记（只登记本次实际创建成功的目录；已存在的不登记）
                missing = []
                p = dest.parent
                while p != resolved and not p.exists():
                    missing.append(p)
                    p = p.parent
                for d in reversed(missing):
                    try:
                        d.mkdir()
                        if d not in created_dirs:
                            created_dirs.append(d)
                    except FileExistsError:
                        pass
                if dest.exists():
                    raise ValueError("目标文件已存在，拒绝覆盖：" + rel[:120])
                out = open(dest, "xb")
                created_files.append(dest)  # 独占创建成功后立即登记，写入中途失败也能清理半成品
                with out:
                    with zf.open(info) as zin:
                        while True:
                            chunk = zin.read(1024 * 1024)
                            if not chunk:
                                break
                            out.write(chunk)
                            extracted_bytes += len(chunk)
                extracted_files += 1
    except Exception as e:
        rb_errors = _rollback()
        note = "" if not rb_errors else "；回滚时有路径未能清理：" + "、".join(rb_errors[:3])
        return {"ok": False, "error": f"安全初始化失败，已回滚本次写入：{e}{note}"}

    det = res["detected"]
    name = (data.get("name") or "").strip() or det.get("pack_name") or "新服务器"
    inst_payload = {
        "name": name, "dir": str(resolved),
        "pack": (data.get("pack") or "").strip(),
        "mc": det.get("mc_version") or "",
        "loader": (f"{det.get('loader')} {det.get('loader_version')}".strip() if det.get("loader") else ""),
        "launch_arg_file": det.get("win_args_path") or "",
        "client_mods_dir": (data.get("client_mods_dir") or "").strip(),
        "mem_mode": data.get("mem_mode") or "manual",
        "mem_gb": int(data.get("mem_gb") or 8),
        "backup_interval_min": 0, "backup_keep": 10, "pre_start": "", "post_stop": "",
    }
    added = mgr.add_instance(inst_payload)
    if not added.get("ok"):
        rb_errors = _rollback()
        note = "" if not rb_errors else "；回滚时有路径未能清理：" + "、".join(rb_errors[:3])
        return {"ok": False, "error": "实例记录创建失败，已回滚解压内容：" + str(added.get("error")) + note}
    sid = (data.get("stage_id") or "").strip()
    if sid and PACK_STAGE_RE.match(sid):
        try:
            (PACK_STAGING / sid).unlink(missing_ok=True)
        except Exception:
            pass
    return {"ok": True, "instance": added.get("instance"), "extracted": {"files": extracted_files, "bytes": extracted_bytes},
            "target_dir": str(resolved), "warnings": res.get("notes", []),
            "checks": res.get("checks", []),
            "next_steps": ["实例已创建但未启动；不会执行包内脚本、不会代写 eula.txt 或修改配置。",
                           "到概览确认“启动前检查”后再手动启动；首次启动仍由后端校验 Java 与启动参数。",
                           "离线模式与皮肤组件需后续显式配置，并自行评估冒名与 UUID 数据风险。"]}
