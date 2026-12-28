# -*- coding: utf-8 -*-
"""房主侧「单地址整合包名片」构建与持久哈希缓存。

设计目标：房主只需分享一个公网地址；朋友拿到该地址即可读取一份不含本地路径、不含任何密钥的
只读整合包名片（pack manifest），知道整合包名、MC/加载器版本、模组清单（公网 URL 或房主直传兜底）
与安全过滤后的客户端配置覆盖包哈希。

参考与致谢（合规说明）：
- CurseForge 指纹算法（MurmurHash2 seed=1，过滤 0x09/0x0A/0x0D/0x20 字节）参考自
  PCL2-CE 社区版 PCL.Core/Utils/Hash/MurmurHash2Provider.cs（Apache License 2.0，PCL Community）。
- `.mrpack` 索引/环境字段语义与 CurseForge 指纹端点 `/v1/fingerprints/432`、Modrinth CDN 镜像替换
  `cdn.modrinth.com` ↔ `mod.mcimirror.top`、CurseForge CDN 镜像替换 `edge.forgecdn.net` ↔ `mod.mcimirror.top`
  的实现思路参考自 PCL / PCL2-CE（PCL 实现思路致谢：龙腾猫跃；第三方独立 Python 实现，非复制代码）。

安全边界：
1. manifest 只包含版本号、模组元数据、sha1/size 与白名单公网 URL；绝不包含本机磁盘路径、token、密码。
2. 配置覆盖包仅收 `config/`、`defaultconfigs/` 文本配置（以及 `kubejs/assets` 资源），扩展名白名单；
   明确拒绝一切可执行/脚本/压缩包（.exe/.bat/.ps1/.sh/.js/.jar 等），并剔除任何名字涉及
   rcon/password/secret/token 或 server.properties / whitelist / ops / banned 的文件（防服务器隐私外泄）。
3. 房主本机直传兜底由 pack_mux 按内存文件表精确 sha1 映射提供，朋友下载后强制校验 sha1。
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import threading
import time
import urllib.parse
import zipfile
from pathlib import Path

from . import accounts, dl_mirrors, mods_dl, props
from .config import BASE, _atomic_write_text, _load_instances, load_settings

CACHE_FILE = BASE / "data" / "mod_hash_cache.json"

MODRINTH_OFFICIAL_API = "https://api.modrinth.com/v2"
MCIM_MODRINTH_API = "https://mod.mcimirror.top/modrinth"
MCIM_HOST = "https://mod.mcimirror.top"
CF_FP_OFFICIAL = "https://api.curseforge.com/v1/fingerprints/432"
CF_FP_MCIM = "https://mod.mcimirror.top/curseforge/v1/fingerprints/432"

# 朋友端允许从公网下载模组文件的域名（除此之外的 manifest URL 一律忽略，只能走朋友自己输入的房主地址直传兜底）
PUBLIC_FILE_HOSTS = (
    "cdn.modrinth.com", "cdn-raw.modrinth.com",
    "mod.mcimirror.top", "edge.forgecdn.net", "media.forgecdn.net", "mediafilez.forgecdn.net",
)

# 扩展名白名单（仅文本类配置；绝不包含任何可执行脚本/类文件/嵌套压缩包）
_CONFIG_EXTS = {".toml", ".json", ".cfg", ".conf", ".properties", ".xml", ".yaml", ".yml", ".ini", ".txt"}
_SENSITIVE_NAME_RE = re.compile(
    r"(?i)(server\.properties|eula\.txt|whitelist\.json|whitelist\.txt|banned-|ops\.json|usercache|usernamecache"
    r"|.*rcon.*|.*password.*|.*passwd.*|.*secret.*|.*token.*|.*credential.*)"
)
_MAX_OVERRIDES_FILE = 8 * 1024 * 1024
_MAX_OVERRIDES_TOTAL = 50 * 1024 * 1024
_MAX_OVERRIDES_COUNT = 5000
_MAX_MODS = 500
_MANIFEST_TTL = 12.0
_NEGATIVE_CACHE_TTL = 24 * 3600

_CACHE_LOCK = threading.RLock()
_BUILD_LOCK = threading.RLock()
_SHA1_CACHE: dict = {}  # (str(path), size, mtime_ns) -> sha1，增量哈希缓存（小容量内存字典）
_CACHE_MEMO: dict | None = None

_MANIFEST_SLOT: dict = {"at": 0.0, "manifest": None, "files_table": {}}


# ---------------------------------------------------------------------------
# CurseForge 指纹（MurmurHash2 seed=1）
# 算法与字节过滤规则参考自 PCL2-CE PCL.Core/Utils/Hash/MurmurHash2Provider.cs
# （SPDX-License-Identifier: Apache-2.0，版权所有 PCL Community 贡献者）。
# ---------------------------------------------------------------------------

def murmur2_curseforge(data: bytes) -> int:
    """计算 CurseForge 模组指纹：剔除 \\t \\n \\r 与空格字节后做 MurmurHash2(seed=1)。"""
    filtered = bytes(b for b in data if b not in (9, 10, 13, 32))
    m = 0x5BD1E995
    h = (1 ^ len(filtered)) & 0xFFFFFFFF
    n = len(filtered)
    i = 0
    while i <= n - 4:
        k = filtered[i] | (filtered[i + 1] << 8) | (filtered[i + 2] << 16) | (filtered[i + 3] << 24)
        k = (k * m) & 0xFFFFFFFF
        k ^= (k >> 24)
        k = (k * m) & 0xFFFFFFFF
        h = ((h * m) & 0xFFFFFFFF) ^ k
        i += 4
    rem = n - i
    if rem == 3:
        h ^= filtered[i] | (filtered[i + 1] << 8) | (filtered[i + 2] << 16)
        h = (h * m) & 0xFFFFFFFF
    elif rem == 2:
        h ^= filtered[i] | (filtered[i + 1] << 8)
        h = (h * m) & 0xFFFFFFFF
    elif rem == 1:
        h ^= filtered[i]
        h = (h * m) & 0xFFFFFFFF
    h ^= (h >> 13)
    h = (h * m) & 0xFFFFFFFF
    h ^= (h >> 15)
    return h & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# 基础工具与缓存
# ---------------------------------------------------------------------------

def _sha1_file(path: Path) -> str:
    p = Path(path)
    st = p.stat()
    key = (str(p), st.st_size, st.st_mtime_ns)
    if key in _SHA1_CACHE:
        return _SHA1_CACHE[key]
    h = hashlib.sha1()
    with open(p, "rb") as f:
        while True:
            buf = f.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    digest = h.hexdigest()
    if len(_SHA1_CACHE) > 2048:
        _SHA1_CACHE.clear()
    _SHA1_CACHE[key] = digest
    return digest


def _load_cache() -> dict:
    global _CACHE_MEMO
    with _CACHE_LOCK:
        if _CACHE_MEMO is not None:
            return _CACHE_MEMO
        # version=2：CF 多路 CDN + mediafilez + MCIM 镜像链与 downloadUrl 空兜底；v1 缓存只含 1~2 条 URL，自动作废重查一次
        c = {"version": 2, "hits": {}, "misses": {}}
        try:
            if CACHE_FILE.exists():
                raw = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("version") == 2:
                    if isinstance(raw.get("hits"), dict):
                        c["hits"] = raw["hits"]
                    if isinstance(raw.get("misses"), dict):
                        c["misses"] = raw["misses"]
        except Exception:
            pass
        _CACHE_MEMO = c
        return c


def _save_cache_locked() -> None:
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = _CACHE_MEMO or {"version": 2, "hits": {}, "misses": {}}
        # 限制体积（保留最近使用/命中的条目）
        if len(data["hits"]) > 20000:
            data["hits"] = dict(list(data["hits"].items())[-12000:])
        if len(data["misses"]) > 20000:
            data["misses"] = dict(list(data["misses"].items())[-8000:])
        _atomic_write_text(CACHE_FILE, json.dumps(data, ensure_ascii=False))
    except Exception:
        pass


def _public_file_url_ok(url: str) -> bool:
    try:
        u = urllib.parse.urlparse(str(url or ""))
    except Exception:
        return False
    if u.scheme != "https" or u.username or u.password:
        return False
    host = (u.hostname or "").lower()
    return host in PUBLIC_FILE_HOSTS


def _clean_public_urls(urls) -> list[str]:
    out, seen = [], set()
    for u in (urls or []):
        s = str(u or "").strip()
        if _public_file_url_ok(s) and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _api_http_json(method: str, url: str, body=None, timeout: float = 12.0):
    """带域名白名单与直连/代理回退的 JSON 请求（复用 accounts._http）。"""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    allowed = (host,) if host else ()
    status, parsed, _raw = accounts._http(
        method, url, json_body=body, timeout=timeout, allowed_hosts=allowed, proxy_first=False
    )
    return status, parsed


# ---------------------------------------------------------------------------
# Modrinth / CurseForge 跨源匹配（PCL / PCL2-CE 实现思路的独立 Python 实现）
# ---------------------------------------------------------------------------

def _modrinth_api_bases() -> list[str]:
    env_base = os.environ.get("MCSC_MODRINTH_API_BASE", "").strip().rstrip("/")
    if env_base:
        return [env_base]
    out, seen = [], set()
    for b in (mods_dl.API_BASE, MCIM_MODRINTH_API, MODRINTH_OFFICIAL_API):
        b = (b or "").rstrip("/")
        if b and b not in seen:
            seen.add(b)
            out.append(b)
    return out


def _cf_fp_urls() -> list[str]:
    env_base = os.environ.get("MCSC_CF_FP_API_BASE", "").strip().rstrip("/")
    if env_base:
        return [env_base + "/v1/fingerprints/432"]
    return [CF_FP_MCIM, CF_FP_OFFICIAL]


def _pick_modrinth_file(version_obj: dict, sha1: str) -> dict | None:
    files = version_obj.get("files") or []
    for f in files:
        if str(((f or {}).get("hashes") or {}).get("sha1") or "").lower() == sha1.lower():
            return f
    for f in files:
        if f.get("primary"):
            return f
    return files[0] if files else None


def _lookup_modrinth(sha1_list: list[str]) -> tuple[dict[str, dict], set[str], bool]:
    """按 sha1 批量反查 Modrinth。返回 (matched_map, genuinely_unmatched_set, api_failed_flag)。"""
    matched: dict[str, dict] = {}
    unmatched: set[str] = set()
    if not sha1_list:
        return matched, unmatched, False
    any_ok = False
    bases = _modrinth_api_bases()

    for base in bases:
        rem = [h for h in sha1_list if h not in matched]
        if not rem:
            break
        base_failed_chunks = 0
        for i in range(0, len(rem), 150):
            chunk = rem[i:i + 150]
            try:
                status, obj = _api_http_json(
                    "POST", f"{base}/version_files", {"hashes": chunk, "algorithm": "sha1"}, timeout=12
                )
                if status != 200 or not isinstance(obj, dict):
                    base_failed_chunks += 1
                    continue
            except Exception:
                base_failed_chunks += 1
                continue
            any_ok = True
            pids, ver_by_pid = [], {}
            for h in chunk:
                v = obj.get(h) or obj.get(h.lower())
                if not isinstance(v, dict):
                    continue
                f = _pick_modrinth_file(v, h)
                if not f or not f.get("url"):
                    continue
                url = str(f["url"]).replace("http://", "https://", 1) if str(f["url"]).startswith("http://") else str(f["url"])
                urls = [url]
                if "cdn.modrinth.com" in url:
                    urls.append(url.replace("https://cdn.modrinth.com", MCIM_HOST))
                hashes = f.get("hashes") or {}
                f_sha1 = str(hashes.get("sha1") or h).lower()
                if f_sha1 != h.lower():
                    # 非精确 sha1 文件不纳入公网清单（走房主直传保真）
                    continue
                pid = str(v.get("project_id") or "")
                if pid and pid not in ver_by_pid:
                    ver_by_pid[pid] = True
                    pids.append(pid)
                matched[h] = {
                    "source": "modrinth",
                    "project_id": pid,
                    "version_id": str(v.get("id") or ""),
                    "urls": urls,
                    "size": int(f.get("size") or 0),
                    "title": "",
                    "client_side": "required",
                }

        # 批量拉取项目名称与 client_side（剔除纯服务端模组 client_side == "unsupported"）
        all_pids = sorted({m["project_id"] for m in matched.values() if m.get("project_id")})
        proj_meta: dict[str, dict] = {}
        for b in bases:
            if len(proj_meta) >= len(all_pids):
                break
            for i in range(0, len(all_pids), 25):
                sub = all_pids[i:i + 25]
                missing_sub = [p for p in sub if p not in proj_meta]
                if not missing_sub:
                    continue
                try:
                    ids_q = urllib.parse.quote(json.dumps(missing_sub))
                    st, arr = _api_http_json("GET", f"{b}/projects?ids={ids_q}", timeout=12)
                    if st == 200 and isinstance(arr, list):
                        for p in arr:
                            if isinstance(p, dict) and p.get("id"):
                                proj_meta[str(p["id"])] = p
                except Exception:
                    continue

        # 更新本 base 匹配项的标题与端标记
        for h, info in list(matched.items()):
            pm = proj_meta.get(info.get("project_id") or "") or {}
            if pm.get("title"):
                info["title"] = str(pm.get("title"))[:80]
            if pm.get("client_side"):
                info["client_side"] = str(pm.get("client_side"))

        if base_failed_chunks == 0:
            # 该 API base 全部分块成功响应：所有未命中项均视为该源确无此文件
            for h in sha1_list:
                if h not in matched:
                    unmatched.add(h)
            break
    return matched, unmatched, (not any_ok)


def _lookup_curseforge_fp(murmur_items: list[tuple[str, int]]) -> tuple[dict[str, dict], bool]:
    """通过 MCIM 免密钥 CurseForge 指纹端点（及官方回退）反查。返回 ({sha1: info}, network_failed)。"""
    if not murmur_items:
        return {}, False
    fp_to_sha1 = {}
    for sha1, fp in murmur_items:
        fp_to_sha1[int(fp)] = sha1
    found: dict[str, dict] = {}
    for url in _cf_fp_urls():
        for i in range(0, len(murmur_items), 200):
            sub = murmur_items[i:i + 200]
            sub_fps = [fp for _s, fp in sub]
            try:
                st, obj = _api_http_json("POST", url, {"fingerprints": sub_fps}, timeout=12)
                if st != 200 or not isinstance(obj, dict):
                    continue
            except Exception:
                continue
            data = obj.get("data") if isinstance(obj.get("data"), dict) else obj
            exact = (data or {}).get("exactMatches") or []
            sub_sha1_by_fp = {}
            for s0, fp0 in sub:
                sub_sha1_by_fp.setdefault(int(fp0), s0)
            sub_sha1s = {s0 for s0, _fp0 in sub}
            for m in exact:
                if not isinstance(m, dict):
                    continue
                fp_val = m.get("id", m.get("fingerprint"))
                try:
                    key_fp = int(fp_val)
                except Exception:
                    key_fp = None
                sha1 = sub_sha1_by_fp.get(key_fp) if key_fp is not None else None
                f0 = m.get("file") or {}
                if not sha1:
                    # 兼容未回传指纹 id 的镜像：用返回文件自带的 sha1(algo=1) 精确匹配本批待查哈希
                    hvals = [
                        str(hv.get("value") or "").lower()
                        for hv in (f0.get("hashes") or [])
                        if int(hv.get("algo") or 0) == 1
                    ]
                    for s0 in sub_sha1s:
                        if s0.lower() in hvals:
                            sha1 = s0
                            break
                if not sha1 or sha1 in found:
                    continue
                fid = int(f0.get("id") or f0.get("fileId") or 0)
                dl_raw = str(f0.get("downloadUrl") or "").strip()
                fname = str(f0.get("fileName") or "") or (Path(urllib.parse.urlsplit(dl_raw).path).name if dl_raw else "")
                # PCL `ResourceVersion`：downloadUrl 为空（或 isAvailable=false）时只要 fileId 与文件名在，就能拼 CDN 直链；
                # 不再像旧版那样直接丢弃（若 CDN 全部失效，朋友端还会自动回退房主直传兜底）。
                if not dl_raw and not (fid > 0 and fname):
                    continue
                if not fname and dl_raw:
                    fname = Path(urllib.parse.urlsplit(dl_raw).path).name
                urls = _clean_public_urls(dl_mirrors.parse_curseforge_download_urls(dl_raw, file_id=fid, file_name=fname))
                if not urls:
                    continue
                found[sha1] = {
                    "source": "curseforge",
                    "urls": urls,
                    "title": Path(fname).stem[:80] if fname else "",
                    "client_side": "required",
                }
    # 仅当全部候选端点都网络失败时才算 network_failed；MCIM 通但官方 401 不算失败（已有结果）
    network_failed = False
    return found, network_failed


# ---------------------------------------------------------------------------
# 配置白名单打包
# ---------------------------------------------------------------------------

def build_overrides_zip(overrides_root: Path, include_options_txt: bool = False):
    """白名单打包客户端配置，返回 (zip_bytes_or_None, sha1_or_None, 文件数)。绝不写入磁盘。"""
    root = Path(overrides_root)
    buf = io.BytesIO()
    total = 0
    count = 0
    used_names: set[str] = set()

    def _allow_rel(rel_posix: str, name: str) -> bool:
        low = name.lower()
        if _SENSITIVE_NAME_RE.search(name):
            return False
        ext = Path(low).suffix.lower()
        if ext not in _CONFIG_EXTS:
            return False
        parts = rel_posix.split("/")
        if any(p in ("", ".", "..") or ":" in p for p in parts):
            return False
        return True

    # 1) config/ 与 defaultconfigs/ 目录白名单
    for top in ("config", "defaultconfigs"):
        base_dir = root / top
        if not base_dir.is_dir() or base_dir.is_symlink():
            continue
        for p in sorted(base_dir.rglob("*")):
            try:
                if p.is_symlink() or not p.is_file():
                    continue
                rel = p.relative_to(root).as_posix()
            except Exception:
                continue
            if not _allow_rel(rel, p.name):
                continue
            try:
                sz = p.stat().st_size
                if sz <= 0 or sz > _MAX_OVERRIDES_FILE:
                    continue
                raw = p.read_bytes()
            except Exception:
                continue
            if total + len(raw) > _MAX_OVERRIDES_TOTAL or count >= _MAX_OVERRIDES_COUNT:
                break
            arc = rel
            if arc in used_names:
                continue
            used_names.add(arc)
            total += len(raw)
            count += 1
            with zipfile.ZipFile(buf, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                zf.writestr(arc, raw)

    # 2) kubejs/assets 仅静态资源（严格排除 scripts 下一切 .js/.ts 脚本，遵守「不运行脚本」红线）
    kj_assets = root / "kubejs" / "assets"
    if kj_assets.is_dir() and not kj_assets.is_symlink():
        for p in sorted(kj_assets.rglob("*")):
            try:
                if p.is_symlink() or not p.is_file():
                    continue
                rel = p.relative_to(root).as_posix()
            except Exception:
                continue
            if p.suffix.lower() not in (".png", ".json", ".lang", ".ogg", ".mcmeta"):
                continue
            if _SENSITIVE_NAME_RE.search(p.name) or any(seg in ("", ".", "..") or ":" in seg for seg in rel.split("/")):
                continue
            try:
                sz = p.stat().st_size
                if sz <= 0 or sz > _MAX_OVERRIDES_FILE:
                    continue
                raw = p.read_bytes()
            except Exception:
                continue
            if total + len(raw) > _MAX_OVERRIDES_TOTAL or count >= _MAX_OVERRIDES_COUNT:
                break
            if rel in used_names:
                continue
            used_names.add(rel)
            total += len(raw)
            count += 1
            with zipfile.ZipFile(buf, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                zf.writestr(rel, raw)

    # 3) 房主客户端 options.txt（仅在房主分享的是客户端实例时，且非好友选项隐私；只取渲染/键位文本，原样体积很小）
    if include_options_txt:
        opt = root / "options.txt"
        if opt.is_file() and not opt.is_symlink():
            try:
                raw = opt.read_bytes()
                if 0 < len(raw) < 256 * 1024 and "options.txt" not in used_names:
                    total += len(raw)
                    count += 1
                    with zipfile.ZipFile(buf, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                        zf.writestr("options.txt", raw)
            except Exception:
                pass

    if count == 0:
        return None, None, 0
    data = buf.getvalue()
    return data, hashlib.sha1(data).hexdigest(), count


# ---------------------------------------------------------------------------
# 实例信息解析与名片构建
# ---------------------------------------------------------------------------

def parse_loader(loader_raw: str, inst: dict | None = None, settings: dict | None = None) -> tuple[str, str, str]:
    """解析 'NeoForge 21.1.192' 或 '21.1.192' 等写法 -> (kind, version, 原文)。返回 kind 小写 neoforge/forge/fabric。"""
    raw = str(loader_raw or "").strip()
    inst = inst or {}
    settings = settings or {}
    m = re.search(r"(?i)(neoforge|forge|fabric)[\s:\-_]*([0-9][0-9A-Za-z.\-+]*)", raw)
    if m:
        kind = m.group(1).lower()
        ver = m.group(2).strip("-")
        return kind, ver, raw or f"{kind.title()} {ver}"
    m2 = re.search(r"[0-9][0-9A-Za-z.\-]*", raw)
    kind = str(inst.get("loader_kind") or inst.get("loader_type") or "").strip().lower()
    if kind not in ("neoforge", "forge", "fabric"):
        arg_hint = str(settings.get("launch_arg_file") or inst.get("launch_arg_file") or "").lower()
        if "neoforge" in arg_hint or "neoforge" in raw.lower():
            kind = "neoforge"
        elif "forge" in arg_hint:
            kind = "forge"
        elif "fabric" in arg_hint:
            kind = "fabric"
        else:
            kind = "neoforge"
    ver = m2.group(0) if m2 else ""
    return kind, ver, raw or f"{kind} {ver}".strip()


def resolve_owner_context(mgr=None, inst_override: dict | None = None) -> dict:
    """只读解析房主分享来源：整合包名、MC/加载器版本、模组目录与配置来源根目录。绝不修改任何真实服文件。"""
    settings = load_settings()
    inst = copy.deepcopy(inst_override) if isinstance(inst_override, dict) else {}
    if not inst_override:
        try:
            d = _load_instances()
            lst = d.get("list") or []
            act = d.get("active")
            chosen = next((x for x in lst if isinstance(x, dict) and x.get("id") == act), None)
            if not chosen and lst and isinstance(lst[0], dict):
                chosen = lst[0]
            if chosen:
                inst = copy.deepcopy(chosen)
        except Exception:
            inst = {}

    mc = str(inst.get("mc") or "").strip()
    if not re.match(r"^[0-9]+\.[0-9]+(\.[0-9]+)?([._-][0-9A-Za-z]+)?$", mc):
        raise ValueError("当前实例缺少有效的 Minecraft 版本号（请在实例配置里填写如 1.21.1）")

    loader_raw = str(inst.get("loader") or settings.get("loader") or "")
    kind, lver, loader_display = parse_loader(loader_raw, inst, settings)
    if not lver:
        raise ValueError("当前实例缺少加载器版本号（如 NeoForge 21.1.192）")

    server_dir_raw = inst.get("dir")
    if server_dir_raw:
        server_dir = Path(server_dir_raw)
    elif mgr is not None and hasattr(mgr, "server_dir"):
        server_dir = Path(mgr.server_dir())
    else:
        server_dir = Path(settings.get("server_dir") or "")

    pack_name = str(inst.get("pack") or inst.get("name") or "个人服务器").strip() or "个人服务器"
    pack_name = pack_name[:60]

    cm_raw = str(inst.get("client_mods_dir") or settings.get("client_mods_dir") or "").strip()
    cm = Path(cm_raw) if cm_raw else None
    origin = "server"
    include_opt = False
    mods_dir = server_dir / "mods"
    overrides_root = server_dir
    if cm is not None and cm.is_dir() and not cm.is_symlink():
        if any(True for _ in cm.glob("*.jar")):
            mods_dir = cm
            overrides_root = cm.parent
            origin = "client"
            include_opt = True

    if mods_dir and mods_dir.is_dir():
        jars = [p for p in mods_dir.glob("*.jar") if p.is_file() and not p.is_symlink()]
    else:
        jars = []
    # 服务端模组兜底来源时，过滤纯客户端渲染模组（若服务端目录意外放了它们）
    if origin == "server":
        try:
            from .packs import CLIENT_MOD_HINTS
            jars = [p for p in jars if not any(h in p.name.lower() for h in CLIENT_MOD_HINTS)]
        except Exception:
            pass
    jars = sorted(jars, key=lambda p: p.name.lower())[:_MAX_MODS]

    port_hint = 25565
    sp = server_dir / "server.properties"
    if sp.is_file():
        try:
            pv = props.read_props(server_dir)
            raw_port = pv.get("server-port") if isinstance(pv, dict) else None
            if raw_port is not None:
                pi = int(str(raw_port).strip())
                if 1 <= pi <= 65535:
                    port_hint = pi
        except Exception:
            pass

    return {
        "pack_name": pack_name,
        "mc": mc,
        "loader_kind": kind,
        "loader_version": lver,
        "loader_display": loader_display,
        "mods_dir": mods_dir,
        "jars": jars,
        "overrides_root": overrides_root,
        "include_options_txt": include_opt,
        "mod_origin": origin,
        "server_dir": server_dir,
        "port_hint": port_hint,
    }


def _instance_key(pack_name: str, mc: str) -> str:
    return hashlib.sha256(f"{pack_name}|{mc}".encode("utf-8")).hexdigest()[:10]


def build_manifest(mgr=None, force: bool = False, allow_network: bool = True, inst_override: dict | None = None) -> dict:
    """构建（或返回 TTL 内缓存的）房主名片与内存文件映射表。

    返回 {"ok": True, "manifest": dict, "files_table": dict, "cached": bool}；失败抛 ValueError。
    """
    ctx = resolve_owner_context(mgr=mgr, inst_override=inst_override)
    now = time.time()
    if (not force and _MANIFEST_SLOT["manifest"] is not None
            and (now - _MANIFEST_SLOT["at"]) < _MANIFEST_TTL
            and (_MANIFEST_SLOT.get("network") or not allow_network)):
        m = _MANIFEST_SLOT["manifest"]
        if m.get("name") == ctx["pack_name"] and m.get("mc") == ctx["mc"] and m.get("loader_version") == ctx["loader_version"]:
            return {"ok": True, "manifest": m, "files_table": _MANIFEST_SLOT["files_table"], "cached": True}

    with _BUILD_LOCK:
        now = time.time()
        if (not force and _MANIFEST_SLOT["manifest"] is not None
                and (now - _MANIFEST_SLOT["at"]) < _MANIFEST_TTL
                and (_MANIFEST_SLOT.get("network") or not allow_network)):
            m = _MANIFEST_SLOT["manifest"]
            if m.get("name") == ctx["pack_name"] and m.get("mc") == ctx["mc"] and m.get("loader_version") == ctx["loader_version"]:
                return {"ok": True, "manifest": m, "files_table": _MANIFEST_SLOT["files_table"], "cached": True}

        jars: list[Path] = ctx["jars"]
        sha1_by_path: dict[Path, str] = {}
        size_by_path: dict[Path, int] = {}
        for p in jars:
            try:
                sha1_by_path[p] = _sha1_file(p)
                size_by_path[p] = p.stat().st_size
            except Exception:
                continue

        cache = _load_cache()
        with _CACHE_LOCK:
            hits_cache = dict(cache["hits"])
            misses_cache = dict(cache["misses"])
            now_ts = time.time()

        remaining = []
        resolved: dict[str, dict] = {}
        skipped_server_only: set[str] = set()

        for p, sha1 in sha1_by_path.items():
            ent = hits_cache.get(sha1)
            if ent and ent.get("source") in ("modrinth", "curseforge") and _clean_public_urls(ent.get("urls")):
                info = dict(ent)
                urls_c = _clean_public_urls(ent.get("urls"))
                if info.get("source") == "curseforge" and urls_c:
                    mc_m = re.search(r"/files/(\d+)/(\d+)/([^/?#]+)", urls_c[0])
                    fid_c = int(mc_m.group(1)) * 1000 + int(mc_m.group(2)) if mc_m else 0
                    fn_c = urllib.parse.unquote(mc_m.group(3)) if mc_m else Path(urllib.parse.urlsplit(urls_c[0]).path).name
                    urls_c = _clean_public_urls(dl_mirrors.parse_curseforge_download_urls(urls_c[0], file_id=fid_c, file_name=fn_c)) or urls_c
                info["urls"] = urls_c
                if info.get("client_side") == "unsupported":
                    skipped_server_only.add(sha1)
                    continue
                resolved[sha1] = info
                continue
            miss_ts = float(misses_cache.get(sha1) or 0)
            if (now_ts - miss_ts) < _NEGATIVE_CACHE_TTL:
                continue  # 24h 内已确认两源无此文件，直接走房主直传
            remaining.append((p, sha1))

        if allow_network and remaining:
            # 第一批先跑 Modrinth sha1 精确反查
            rem_sha1s = [s for _p, s in remaining]
            mod_hit, genuine_miss, _failed = {}, set(), False
            try:
                mod_hit, genuine_miss, _failed = _lookup_modrinth(rem_sha1s)
            except Exception:
                mod_hit, genuine_miss = {}, set()

            cf_candidates = []
            for p, sha1 in remaining:
                info = mod_hit.get(sha1)
                if info:
                    urls = _clean_public_urls(info.get("urls"))
                    if urls:
                        info["urls"] = urls
                        info["urls"] = urls
                        info["size"] = size_by_path[p]
                        resolved[sha1] = info
                        if info.get("client_side") == "unsupported":
                            skipped_server_only.add(sha1)
                            continue
                        continue
                # 只有 Modrinth 正常给出否定结论时才去查 CurseForge 指纹；网络全挂时直接走房主直传（更快）
                if sha1 in genuine_miss:
                    cf_candidates.append((p, sha1))

            if cf_candidates:
                fp_pairs = []
                for p, sha1 in cf_candidates:
                    try:
                        fp = murmur2_curseforge(p.read_bytes())
                        fp_pairs.append((sha1, fp))
                    except Exception:
                        continue
                try:
                    cf_hit, _ = _lookup_curseforge_fp(fp_pairs)
                except Exception:
                    cf_hit = {}
                cf_map = {s: v for s, v in cf_hit.items()}
                for p, sha1 in cf_candidates:
                    info = cf_map.get(sha1)
                    if info:
                        urls = _clean_public_urls(info.get("urls"))
                        if urls:
                            info["urls"] = urls
                            info["size"] = size_by_path[p]
                            resolved[sha1] = info

            # 写缓存：命中永久缓存；只有 Modrinth 明确 200 未命中且 CurseForge 也未命中时写 24h 否定缓存
            with _CACHE_LOCK:
                c = _load_cache()
                now_ts = time.time()
                changed = False
                for sha1, info in resolved.items():
                    if sha1 in sha1_by_path.values():
                        clean_ent = {k: info[k] for k in ("source", "urls", "title", "client_side") if k in info}
                        if c["hits"].get(sha1) != clean_ent:
                            c["hits"][sha1] = clean_ent
                            changed = True
                for _p, sha1 in remaining:
                    if sha1 not in resolved and sha1 not in skipped_server_only and sha1 in genuine_miss:
                        if sha1 not in c["misses"]:
                            c["misses"][sha1] = now_ts
                            changed = True
                for sha1 in skipped_server_only:
                    # 纯服务端模组不加入朋友端，也不永久当 miss 缓存（属版本/侧向判断），直接缓存其标记
                    if sha1 in c["misses"]:
                        c["misses"].pop(sha1, None)
                        changed = True
                if changed:
                    _save_cache_locked()

        files = []
        files_table = {}
        pub_cdn_cnt = 0
        host_only_cnt = 0
        total_bytes = 0

        for p in jars:
            if p not in sha1_by_path:
                continue
            sha1 = sha1_by_path[p]
            if sha1 in skipped_server_only:
                continue
            sz = size_by_path[p]
            info = resolved.get(sha1)
            if info and _clean_public_urls(info.get("urls")):
                src = info.get("source") or "modrinth"
                urls = _clean_public_urls(info.get("urls"))
                title = str(info.get("title") or p.stem)[:80]
                pub_cdn_cnt += 1
            else:
                src = "host"
                urls = []
                title = p.stem[:80]
                host_only_cnt += 1
            files.append({
                "name": p.name,
                "title": title,
                "sha1": sha1,
                "size": sz,
                "kind": "mod",
                "source": src,
                "urls": urls,
            })
            total_bytes += sz
            files_table[sha1] = {"kind": "path", "path": str(p), "size": sz, "name": p.name}

        files.sort(key=lambda f: f["name"].lower())

        ov_bytes, ov_sha1, ov_count = build_overrides_zip(ctx["overrides_root"], ctx["include_options_txt"])
        overrides_info = None
        if ov_bytes is not None and ov_sha1:
            overrides_info = {"sha1": ov_sha1, "size": len(ov_bytes), "count": ov_count}
            files_table[ov_sha1] = {"kind": "bytes", "data": ov_bytes, "size": len(ov_bytes), "name": "psl-config-overrides.zip"}
            total_bytes += len(ov_bytes)

        ikey = _instance_key(ctx["pack_name"], ctx["mc"])
        core = {
            "name": ctx["pack_name"], "mc": ctx["mc"],
            "lk": ctx["loader_kind"], "lv": ctx["loader_version"],
            "files": [f["sha1"] for f in files], "ov": ov_sha1 or "",
        }
        manifest_id = hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]

        manifest = {
            "v": 1,
            "app": "psl-pack-share/1",
            "name": ctx["pack_name"],
            "mc": ctx["mc"],
            "loader": ctx["loader_display"],
            "loader_kind": ctx["loader_kind"],
            "loader_version": ctx["loader_version"],
            "instance_key": ikey,
            "instance_name": f"psl-{ikey}",
            "manifest_id": manifest_id,
            "server_port_hint": ctx["port_hint"],
            "mod_origin": ctx["mod_origin"],
            "overrides": overrides_info,
            "files": files,
            "stats": {
                "mods_total": len(files),
                "public_cdn": pub_cdn_cnt,
                "host_only": host_only_cnt,
                "total_bytes": total_bytes,
                "config_files": ov_count,
            },
        }
        # 对外提供服务的名片槽只由联网完整构建更新（或首次冷启动空槽兜底）；
        # 无网本地预览（如房主页 host_info 轮询）绝不把已就绪的 CDN 名片覆盖成「全部房主直传」的降级名片。
        if allow_network or _MANIFEST_SLOT.get("manifest") is None:
            _MANIFEST_SLOT.update({"at": time.time(), "manifest": manifest, "files_table": files_table, "network": bool(allow_network)})
        return {"ok": True, "manifest": manifest, "files_table": files_table, "cached": False}


def current_files_table() -> dict:
    return dict(_MANIFEST_SLOT.get("files_table") or {})


def current_manifest() -> dict | None:
    m = _MANIFEST_SLOT.get("manifest")
    return copy.deepcopy(m) if m else None


_BG_REFRESH = {"running": False}
_BG_REFRESH_LOCK = threading.Lock()


def kick_background_refresh(mgr=None, force: bool = False) -> None:
    """后台守护线程刷新名片（同一时刻最多一个），不阻塞 HTTP 轮询或 mux 请求。"""
    with _BG_REFRESH_LOCK:
        if _BG_REFRESH["running"]:
            return
        _BG_REFRESH["running"] = True

    def _run():
        try:
            build_manifest(mgr=mgr, force=force, allow_network=True)
        except Exception:
            pass
        finally:
            with _BG_REFRESH_LOCK:
                _BG_REFRESH["running"] = False

    threading.Thread(target=_run, name="psl-pack-manifest-refresh", daemon=True).start()


def prewarm(mgr=None) -> None:
    """隧道/mux 启动后预热名片（供隧道模块调用）。"""
    kick_background_refresh(mgr=mgr, force=False)


def get_manifest_for_serving(mgr=None) -> tuple[dict | None, dict]:
    """mux 收到 HTTP 拉取时的提供器：已有名片立即返回并后台刷新；仅首次冷启动现场构建。"""
    try:
        if _MANIFEST_SLOT.get("manifest") is not None:
            m = _MANIFEST_SLOT["manifest"]
            age = time.time() - float(_MANIFEST_SLOT.get("at") or 0)
            if age >= _MANIFEST_TTL or not _MANIFEST_SLOT.get("network"):
                kick_background_refresh(mgr=mgr, force=False)
            return m, dict(_MANIFEST_SLOT.get("files_table") or {})
        r = build_manifest(mgr=mgr, force=False, allow_network=True)
        return r["manifest"], r["files_table"]
    except Exception:
        return None, {}


def host_info(mgr=None, force_refresh: bool = False) -> dict:
    """房主邀请页内嵌横条的数据：只读名片摘要 + 隧道运行状态 + mux 状态。不泄露任何本地路径、不阻塞网络。"""
    from . import pack_mux, tunnel
    t_st = {}
    try:
        t_st = tunnel.status()
    except Exception:
        t_st = {}
    t_running = t_st.get("state") == "running"
    pub_addr = str(t_st.get("public_address") or "").strip()
    mx = pack_mux.mux_status()
    try:
        r = build_manifest(mgr=mgr, force=False, allow_network=False)
        if force_refresh or (t_running and (not _MANIFEST_SLOT.get("network") or (time.time() - _MANIFEST_SLOT.get("at", 0)) > _MANIFEST_TTL)):
            kick_background_refresh(mgr=mgr, force=force_refresh)
        m = r["manifest"]
        return {
            "ok": True,
            "ready": True,
            "name": m["name"],
            "mc": m["mc"],
            "loader": m["loader"],
            "loader_kind": m["loader_kind"],
            "manifest_id": m["manifest_id"],
            "stats": m["stats"],
            "overrides_count": (m.get("overrides") or {}).get("count", 0),
            "tunnel_running": t_running,
            "public_address": pub_addr,
            "mux": mx,
        }
    except Exception as e:
        return {
            "ok": False,
            "ready": False,
            "error": str(e)[:200],
            "tunnel_running": t_running,
            "public_address": pub_addr,
            "mux": mx,
        }


def refresh_public_cache_for_tests() -> None:
    """仅供测试重置内存缓存。"""
    global _CACHE_MEMO
    with _CACHE_LOCK:
        _CACHE_MEMO = None
    _MANIFEST_SLOT.update({"at": 0.0, "manifest": None, "files_table": {}, "network": False})
    _SHA1_CACHE.clear()
