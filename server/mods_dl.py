# -*- coding: utf-8 -*-
"""Modrinth 模组搜索、版本筛选与受控多线程分段下载（SHA512/SHA1 校验、原子不覆盖提交）。

安全约束：
- 只接受 Modrinth project_id/version_id，下载地址由后端向 Modrinth API 查询，禁止前端直接传任意 URL。
- 非本地测试环境强制 https + Modrinth 官方 CDN 域名白名单；本机测试源仅允许 127.0.0.1/localhost。
- 文件名必须是单层 .jar；已存在的目标文件绝不覆盖（os.link 原子失败提交）。
- 服务端支持 HTTP Range 时最多 4 段并发分段下载（真实提速）；不支持则单流下载；任一步失败清理 .part。
"""
import concurrent.futures
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

API_BASE = os.environ.get("MCSC_MODRINTH_API_BASE", "https://api.modrinth.com/v2").rstrip("/")
USER_AGENT = "MC-KaiFuTai/2.0 (local Minecraft server manager; Modrinth API)"
SUPPORTED_LOADERS = ("neoforge", "forge", "fabric", "quilt")
CDN_HOSTS = ("cdn.modrinth.com", "cdn-raw.modrinth.com")
CHUNK = 256 * 1024
MAX_FILE_BYTES = 1024 * 1024 * 1024
MAX_ACTIVE_JOBS = 3

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{128}$")
_HEX40 = re.compile(r"^[0-9a-fA-F]{40}$")

_JOBS = {}
_JOBS_LOCK = threading.Lock()

_ICON_DIR = Path(__file__).resolve().parents[1] / "data" / "mod-icons"
_ICON_HOSTS = {"cdn.modrinth.com", "cdn-raw.modrinth.com", "cdn.bbsmc.net", "bbsmc.net"}
_ICON_CT_EXT = {"image/webp": ".webp", "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif"}
_ICON_MAGIC = {
    ".webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP",
    ".png": lambda b: b[:8] == b"\x89PNG\r\n\x1a\n",
    ".jpg": lambda b: b[:3] == b"\xff\xd8\xff",
    ".gif": lambda b: b[:4] == b"GIF8",
}
_ICON_SEM = threading.Semaphore(6)


def icon_proxy_url(raw_url):
    u = str(raw_url or "").strip()
    if not u:
        return ""
    try:
        host = (urllib.parse.urlparse(u).hostname or "").lower()
    except Exception:
        return ""
    if (host not in _ICON_HOSTS and not host.endswith(".bbsmc.net") and not host.endswith(".mcimirror.top")) or not u.startswith("https://"):
        return ""
    return "/static/mod-icon?u=" + urllib.parse.quote(u, safe="")


def fetch_mod_icon(u_str):
    """从 Modrinth 官方 CDN 拉取小图标并落盘缓存（仅白名单域名、图片类型与魔数校验、最大 3MB）。
    优先走系统代理（通常 0.5s 内），失败回退直连；返回 (ok, bytes, content_type)。"""
    u = str(u_str or "").strip()
    if len(u) > 600 or not u.startswith("https://"):
        return False, b"", ""
    try:
        parsed = urllib.parse.urlparse(u)
    except Exception:
        return False, b"", ""
    host = (parsed.hostname or "").lower()
    if (host not in _ICON_HOSTS and not host.endswith(".bbsmc.net") and not host.endswith(".mcimirror.top")) or parsed.username or parsed.password:
        return False, b"", ""
    key = hashlib.sha256(u.encode("utf-8")).hexdigest()[:32]
    try:
        _ICON_DIR.mkdir(parents=True, exist_ok=True)
        for f in _ICON_DIR.glob(key + ".*"):
            if f.suffix in _ICON_CT_EXT and f.is_file() and 0 < f.stat().st_size <= 3 * 1024 * 1024:
                ext = f.suffix
                ct = next((k for k, v in _ICON_CT_EXT.items() if v == ext), "image/webp")
                return True, f.read_bytes(), ct
    except Exception:
        pass
    from .net_dl import _open_url
    if not _ICON_SEM.acquire(timeout=3):
        return False, b"", ""
    try:
        # 再次检查缓存，避免并发重复下载同一张图标
        for f in _ICON_DIR.glob(key + ".*"):
            if f.suffix in _ICON_CT_EXT and f.is_file() and f.stat().st_size > 0:
                ct = next((k for k, v in _ICON_CT_EXT.items() if v == f.suffix), "image/webp")
                return True, f.read_bytes(), ct
        last_err = None
        for use_proxy in (True, False):
            try:
                with _open_url(u, use_proxy=use_proxy, timeout=6 if use_proxy else 5,
                               allowed_hosts=("cdn.modrinth.com", "cdn-raw.modrinth.com", "bbsmc.net", "mcimirror.top")) as resp:
                    ct_hdr = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    raw = resp.read(3 * 1024 * 1024 + 1)
                    # 部分社区 CDN（如 BBSMC 的 _96.webp）把 WebP 字节标成 image/png，必须按真实魔数识别格式
                    ext = next((e for e, chk in _ICON_MAGIC.items() if chk(raw)), None)
                    if not raw or len(raw) > 3 * 1024 * 1024 or not ext:
                        last_err = f"图标内容校验未通过（声明类型 {ct_hdr}）"
                        continue
                    ct_hdr = next((k for k, v in _ICON_CT_EXT.items() if v == ext), "image/webp")
                    tmp = _ICON_DIR / (key + ext + ".part")
                    with open(tmp, "wb") as fh:
                        fh.write(raw)
                    os.replace(tmp, _ICON_DIR / (key + ext))
                    return True, raw, ct_hdr
            except Exception as e:
                last_err = str(e)
        return False, b"", ""
    finally:
        _ICON_SEM.release()


def _is_local_host(host):
    return (host or "").lower() in ("127.0.0.1", "localhost")


_MODS_REDIRECT_HOSTS = ("modrinth.com", "bbsmc.net", "mcimirror.top", "mcsw.io", "mangofanfan.cn", "sakura.sld.tw")


class _SafeModsRedirect(urllib.request.HTTPRedirectHandler):
    """每次 302 跳转都重新校验协议与域名：禁降级 http（除本机测试）、禁 userinfo、防跳内网地址。"""

    def __init__(self, origin_url, allowed_hosts=None):
        super().__init__()
        self.origin_url = origin_url
        self.origin_host = (urllib.parse.urlparse(origin_url).hostname or "").lower()
        self.allowed_hosts = tuple(allowed_hosts) if allowed_hosts else None

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlparse(newurl)
        host = (u.hostname or "").lower()
        if u.username or u.password or not host:
            raise RuntimeError("下载重定向地址不合法，已拒绝")
        is_local_new = _is_local_host(host)
        is_local_origin = _is_local_host(self.origin_host)
        if u.scheme != "https" and not (u.scheme == "http" and is_local_new and is_local_origin):
            raise RuntimeError("下载重定向到了非 https 地址，已拒绝")
        if self.allowed_hosts is not None:
            ok_host = any(host == h or host.endswith("." + h) for h in self.allowed_hosts)
        else:
            ok_host = (host == self.origin_host
                       or any(host == h or host.endswith("." + h) for h in _MODS_REDIRECT_HOSTS)
                       or (is_local_new and is_local_origin))
        if not ok_host:
            raise RuntimeError(f"重定向到了未受信任的域名（{host}），已拒绝")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _mods_opener(use_proxy, redirect_handler):
    ph = urllib.request.ProxyHandler() if use_proxy else urllib.request.ProxyHandler({})
    return urllib.request.build_opener(ph, redirect_handler)


def _http_get(url, headers=None, timeout=15, allowed_hosts=None):
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json, application/octet-stream;q=0.9, */*;q=0.1"}
    for k, v in (headers or {}).items():
        hdrs[k] = v
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    host = urllib.parse.urlparse(url).hostname
    rh = _SafeModsRedirect(url, allowed_hosts)
    if _is_local_host(host):
        opener = _mods_opener(False, rh)
        return opener.open(req, timeout=timeout)
    # 开启了系统代理时 Modrinth 元数据 API 优先走系统代理（0.8s 左右稳定返回），失败再回退直连
    has_sys_proxy = bool(urllib.request.getproxies().get("https") or urllib.request.getproxies().get("http"))
    if has_sys_proxy:
        try:
            return _mods_opener(True, rh).open(req, timeout=min(float(timeout or 12), 8.0))
        except Exception:
            return _mods_opener(False, rh).open(req, timeout=6)
    # 无系统代理：优先直连（上限 5 秒快速失败），失败回退系统代理
    try:
        return _mods_opener(False, rh).open(req, timeout=min(float(timeout or 15), 5.0))
    except Exception:
        return _mods_opener(True, rh).open(req, timeout=timeout)


def _fetch_json(url, timeout=12):
    with _http_get(url, timeout=timeout) as resp:
        raw = resp.read(8 * 1024 * 1024)
    return json.loads(raw.decode("utf-8", errors="replace"))


def _norm_api_base(api_base=""):
    b = str(api_base or "").strip()[:200].rstrip("/")
    if not b:
        return API_BASE
    u = urllib.parse.urlparse(b)
    if u.username or u.password:
        raise ValueError("源地址不能包含账号密码")
    if u.scheme == "https" and u.hostname:
        return b
    if u.scheme == "http" and _is_local_host(u.hostname):
        return b
    raise ValueError("自定义源需以 https:// 开头（例如 https://api.bbsmc.net/v2）")


def _allowed_cdn_host(host, api_base=""):
    host = (host or "").lower()
    if host in CDN_HOSTS or host.endswith(".bbsmc.net") or host.endswith(".mcimirror.top"):
        return True
    try:
        ah = (urllib.parse.urlparse(api_base).hostname or "").lower()
        if ah and host == ah:
            return True
        if ah and ah.count(".") >= 1:
            # 兼容个人网站源 API 在 api.xxx.com、文件 CDN 在 cdn.xxx.com 的情况（排除常见公共二级后缀）
            root2 = ".".join(ah.split(".")[-2:])
            if root2.split(".")[0] not in ("co", "com", "org", "net", "gov") and (
                host == root2 or host.endswith("." + root2)
            ):
                return True
    except Exception:
        pass
    return False


def _norm_loader(loader):
    s = str(loader or "").strip().lower()
    for l in SUPPORTED_LOADERS:
        if l in s:
            return l
    return ""


def _expand_query_alias(q):
    """把精确的中文别名（如「锂」「机械动力」「铁氧体」）映射为 Modrinth 英文 slug。

    只做精确匹配，绝不用子串包含：否则「优化」「网络」这类通用分类词会被劫持成某个特定模组。
    """
    from .mod_catalog import MOD_SLUG_ZH
    ql = q.lower().strip()
    curated = {
        "锂": "lithium", "钠": "sodium", "铁氧体": "ferrite-core",
        "机械动力": "create", "暮色森林": "twilight-forest",
        "农夫乐事": "farmers-delight", "精妙背包": "sophisticated-backpacks",
        "苹果皮": "appleskin", "传送石碑": "waystones",
    }
    if ql in curated:
        return curated[ql]
    for slug, zh in MOD_SLUG_ZH.items():
        if not zh:
            continue
        zl = zh.lower().strip()
        # 中文部分精确相等（如「玉」「Jade 玉」里的「玉」），或整段中文名精确相等
        zh_chars = "".join(re.findall(r"[\u4e00-\u9fff]+", zh))
        if ql == slug or ql == zl or (len(zh_chars) >= 1 and ql == zh_chars):
            return slug
    return q


def search_projects(query="", mc_version="", loader="", limit=12, offset=0, project_type="mod", api_base=""):
    q = str(query or "")[:80].strip()
    mc = str(mc_version or "")[:20].strip()
    ld = _norm_loader(loader)
    pt = "modpack" if str(project_type or "") == "modpack" else "mod"
    lim = max(1, min(20, int(limit or 12)))
    off = max(0, min(1000, int(offset or 0)))
    try:
        base = _norm_api_base(api_base)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    sq = _expand_query_alias(q) if q else ""
    facets = [[f"project_type:{pt}"]]
    # 模组锁定当前实例 MC/加载器；整合包建的是新实例，不按当前实例过滤，保证热门整合包能推荐出来
    if pt == "mod":
        if ld:
            facets.append([f"categories:{ld}"])
        if mc:
            facets.append([f"versions:{mc}"])
    # 多取一些候选再本地做相关性过滤；空关键词直接走下载量排序展示热门推荐
    fetch_n = lim if not sq else min(100, max(lim * 4, 40))
    qs = urllib.parse.urlencode({
        "query": sq, "facets": json.dumps(facets, separators=(",", ":")),
        "index": ("relevance" if sq else "downloads"), "limit": str(fetch_n), "offset": "0",
    })
    try:
        data = _fetch_json(f"{base}/search?{qs}", timeout=12)
    except Exception as e:
        return {"ok": False, "error": f"连接下载源搜索失败：{e}（请检查网络/代理或切换源）"}
    from .mod_catalog import MOD_SLUG_ZH
    loader_set = {"neoforge", "forge", "fabric", "quilt"}
    if not sq:
        chosen = [h for h in (data.get("hits") or [])]
        page = chosen[off:off + lim] if off else chosen[:lim]
        return _format_search_page(page, pt, q, sq, mc, ld, MOD_SLUG_ZH, loader_set, total=int(data.get("total_hits") or len(chosen)))
    q_full = sq.lower().strip()
    tokens = [t for t in re.findall(r"[a-z0-9]{2,}", q_full) if t]
    if not tokens and q_full:
        tokens = [q_full]
    q_compact = re.sub(r"[\s\-_]+", "", q_full)

    scored = []
    desc_fallback = []
    for h in (data.get("hits") or []):
        slug = h.get("slug") or ""
        title = h.get("title") or slug or ""
        zh_title = MOD_SLUG_ZH.get(slug.lower(), "")
        desc = str(h.get("description") or "")
        tl, sl, zl, dl = title.lower(), slug.lower(), zh_title.lower(), desc.lower()
        t_compact = re.sub(r"[\s\-_]+", "", tl)
        s_compact = re.sub(r"[\s\-_]+", "", sl)
        score = 0
        # 精确/前缀命中标题或 slug 优先级最高
        if q_full and (tl == q_full or sl == q_full or zl == q_full):
            score = 1200
        elif q_full and (tl.startswith(q_full) or sl.startswith(q_full) or s_compact.startswith(q_compact)):
            score = 800
        elif q_full and (q_full in tl or q_full in sl or (q_full and q_full in zl) or q_compact in t_compact):
            score = 600
        elif tokens and all(t in tl or t in sl or t in t_compact or t in s_compact for t in tokens):
            score = 500
        elif tokens and all(t in dl for t in tokens):
            # 仅描述提到关键词：只有标题匹配一个都没有时才作低优先补充，避免村民模组之类凑数
            desc_fallback.append((300, h))
            continue
        if score > 0:
            scored.append((score + min(int(h.get("downloads") or 0) // 500000, 100), h))

    scored.sort(key=lambda x: -x[0])
    chosen = [h for _, h in scored]
    if not chosen and len(tokens) >= 2:
        desc_fallback.sort(key=lambda x: -x[0])
        chosen = [h for _, h in desc_fallback]

    page = chosen[off:off + lim]
    res = _format_search_page(page, pt, q, sq, mc, ld, MOD_SLUG_ZH, loader_set, total=len(chosen))
    res["raw_hits"] = data.get("total_hits", len(chosen))
    return res


def _format_search_page(page, pt, q, sq, mc, ld, MOD_SLUG_ZH, loader_set, total=0):
    hits = []
    for h in page:
        srv = h.get("server_side")
        slug = h.get("slug") or ""
        cats = h.get("categories") or []
        gvs = [str(v) for v in (h.get("versions") or []) if re.match(r"^\d+\.\d+(?:\.\d+)?$", str(v))]
        title = h.get("title") or slug or ""
        # BBSMC 标题本身常带中文（如「连锁采集 - Veinminer」），避免重复拼接中文名
        has_zh_in_title = bool(re.search(r"[\u4e00-\u9fff]", title))
        hits.append({
            "project_id": h.get("project_id") or "",
            "slug": slug,
            "title": title,
            "zh_title": ("" if has_zh_in_title else MOD_SLUG_ZH.get(slug.lower(), "")) if pt == "mod" else "",
            "author": h.get("author") or "",
            "description": str(h.get("description") or "")[:200],
            "downloads": int(h.get("downloads") or 0),
            "icon_url": icon_proxy_url(h.get("icon_url")),
            "categories": cats[:8],
            "loaders": [c for c in cats if c in loader_set],
            "game_versions": gvs,
            "date_modified": h.get("date_modified") or "",
            "server_unsupported": srv == "unsupported" if pt == "mod" else False,
            "project_type": pt,
        })
    return {"ok": True, "results": hits, "total_hits": total or len(hits),
            "raw_hits": total or len(hits), "project_type": pt,
            "query": q, "search_query": sq, "mc_version": mc, "loader": ld}


def list_versions(project_id, mc_version="", loader="", project_type="mod", api_base=""):
    pid = str(project_id or "").strip()
    if not _ID_RE.match(pid):
        return {"ok": False, "error": "项目 ID 无效"}
    pt = "modpack" if str(project_type or "") == "modpack" else "mod"
    try:
        base = _norm_api_base(api_base)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    params = {}
    if pt == "mod":
        ld = _norm_loader(loader)
        if ld:
            params["loaders"] = json.dumps([ld])
        mc = str(mc_version or "")[:20].strip()
        if mc:
            params["game_versions"] = json.dumps([mc])
    suffix = ("?" + urllib.parse.urlencode(params)) if params else ""
    try:
        arr = _fetch_json(f"{base}/project/{urllib.parse.quote(pid)}/version{suffix}", timeout=12)
    except Exception as e:
        return {"ok": False, "error": f"获取兼容版本失败：{e}"}
    out = []
    for v in (arr or [])[:6]:
        files = v.get("files") or []
        f0, ext_url, netdisk = None, "", ""
        if pt == "mod":
            f0 = next((f for f in files if f.get("primary") and str(f.get("filename", "")).lower().endswith(".jar")),
                      next((f for f in files if str(f.get("filename", "")).lower().endswith(".jar")), None))
        else:
            # 整合包优先 .mrpack，其次直链 .zip；都没有时若是网盘/外部页面链接则返回外链下载方式
            packs = [f for f in files if str(f.get("filename") or f.get("url") or "").lower().split("?")[0].endswith((".mrpack", ".zip"))]
            f0 = next((f for f in packs if f.get("primary")), packs[0] if packs else None)
            if not f0:
                for f in files:
                    fu = str(f.get("url") or "")
                    if fu.startswith("https://") and not fu.lower().endswith((".mrpack", ".zip", ".jar")):
                        ext_url = fu
                        break
                    if fu.startswith("https://") and ("pan." in fu or "/s/" in fu):
                        ext_url = fu
                        break
            if ext_url:
                hl = ext_url.lower()
                netdisk = "夸克网盘" if "quark.cn" in hl else ("百度网盘" if "baidu" in hl else ("123云盘" if "123pan" in hl else "外部下载页"))
        # 每个版本构造返回结构
        item = {
            "id": v.get("id") or "",
            "name": v.get("name") or v.get("version_number") or "",
            "version_number": v.get("version_number") or "",
            "version_type": v.get("version_type") or "release",
            "date_published": v.get("date_published") or "",
            "game_versions": (v.get("game_versions") or [])[:6],
            "loaders": v.get("loaders") or [],
            "file": ({"filename": f0.get("filename"), "size": f0.get("size") or 0} if f0 else None),
            "external_url": ext_url,
            "netdisk_name": netdisk,
            "project_type": pt,
        }
        out.append(item)
    return {"ok": True, "versions": out, "project_type": pt}


def list_versions_all(project_id, mc_version="", loader=""):
    pid = str(project_id or "").strip()
    if not _ID_RE.match(pid):
        return []
    ld = _norm_loader(loader)
    params = {}
    if ld:
        params["loaders"] = json.dumps([ld])
    mc = str(mc_version or "")[:20].strip()
    if mc:
        params["game_versions"] = json.dumps([mc])
    suffix = ("?" + urllib.parse.urlencode(params)) if params else ""
    arr = _fetch_json(f"{api_base or API_BASE}/project/{urllib.parse.quote(pid)}/version{suffix}", timeout=12)
    return arr if isinstance(arr, list) else []


def _validate_download_url(url, api_base=""):
    u = urllib.parse.urlparse(url or "")
    api_host = urllib.parse.urlparse(api_base or API_BASE).hostname
    if _is_local_host(api_host):
        if u.scheme not in ("http", "https") or not _is_local_host(u.hostname):
            raise ValueError("本地测试模式下仅允许本机回环下载地址")
        return
    if u.scheme != "https" or not _allowed_cdn_host(u.hostname, api_base):
        raise ValueError("下载地址不在允许的源 CDN 白名单内，已拒绝")


def _file_hash_info(fobj):
    h = fobj.get("hashes") or {}
    if _HEX64.match(str(h.get("sha512") or "")):
        return "sha512", str(h["sha512"]).lower()
    if _HEX40.match(str(h.get("sha1") or "")):
        return "sha1", str(h["sha1"]).lower()
    raise ValueError("该文件缺少 SHA512/SHA1 哈希，拒绝下载未经校验的文件")


def _valid_filename(name):
    s = str(name or "")
    stem = s.upper().split(".")[0]
    reserved = stem in ("CON", "PRN", "AUX", "NUL") or bool(re.fullmatch(r"(COM|LPT)[1-9]", stem))
    if (not s or len(s) > 170 or Path(s).name != s or "/" in s or "\\" in s or ":" in s
            or s.startswith(".") or s.endswith((" ", ".")) or not s.lower().endswith(".jar")
            or any(ord(ch) < 32 for ch in s)):
        raise ValueError(f"模组文件名不安全：{s!r}")
    if reserved:
        raise ValueError(f"Windows 保留文件名：{s}")
    return s


def list_jobs(limit=20):
    with _JOBS_LOCK:
        items = sorted(_JOBS.values(), key=lambda j: j.get("started_at", 0), reverse=True)[:limit]
        return [dict(j) for j in items]


def _new_job(vid, mods_dir, instance_id=""):
    jid = "dl-" + uuid.uuid4().hex[:10]
    job = {
        "id": jid, "version_id": vid, "instance_id": str(instance_id or ""),
        "mods_dir": str(mods_dir), "filename": "", "version_name": "",
        "status": "preparing", "mode": "", "total_bytes": 0, "downloaded_bytes": 0,
        "percent": 0, "speed_bps": 0, "error": "", "path": "",
        "started_at": time.time(), "finished_at": None,
    }
    with _JOBS_LOCK:
        _JOBS[jid] = job
    return jid, job


def start_download(version_id, mods_dir, instance_id=""):
    vid = str(version_id or "").strip()
    if not _ID_RE.match(vid):
        return {"ok": False, "error": "版本 ID 无效"}
    with _JOBS_LOCK:
        running = sum(1 for j in _JOBS.values() if j.get("status") in ("preparing", "running", "queued"))
        if running >= MAX_ACTIVE_JOBS:
            return {"ok": False, "error": f"同时进行的下载已达 {MAX_ACTIVE_JOBS} 个，请等待完成"}
    jid, job = _new_job(vid, mods_dir, instance_id)
    t = threading.Thread(target=_worker, args=(jid, vid, Path(mods_dir)), daemon=True)
    t.start()
    return {"ok": True, "job": dict(job)}


def _primary_jar(meta):
    files = meta.get("files") or []
    jars = [f for f in files if str(f.get("filename", "")).lower().endswith(".jar")]
    return next((f for f in jars if f.get("primary")), jars[0] if jars else None)


def _resolve_best_version(project_id, mc_version, loader, api_base=""):
    params = {}
    ld = _norm_loader(loader)
    if ld:
        params["loaders"] = json.dumps([ld])
    if mc_version:
        params["game_versions"] = json.dumps([mc_version])
    suffix = ("?" + urllib.parse.urlencode(params)) if params else ""
    arr = _fetch_json(f"{API_BASE}/project/{urllib.parse.quote(project_id)}/version{suffix}", timeout=15)
    if not isinstance(arr, list) or not arr:
        return None
    # 优先 release，其次列表首个（Modrinth 默认按发布时间倒序）
    return next((v for v in arr if v.get("version_type") == "release"), arr[0])


def start_download_with_deps(version_id, mods_dir, instance_id="", include_deps=True, loader="", mc_version="", api_base=""):
    base = _norm_api_base(api_base)
    """下载主模组并自动解析 required 前置依赖；同名已存在文件跳过；队列顺序下载不撞并发上限。"""
    vid = str(version_id or "").strip()
    if not _ID_RE.match(vid):
        return {"ok": False, "error": "版本 ID 无效"}
    mods_dir = Path(mods_dir)
    try:
        meta = _fetch_json(f"{base}/version/{urllib.parse.quote(vid)}", timeout=15)
    except Exception as e:
        return {"ok": False, "error": f"获取模组版本信息失败：{e}"}

    ld = _norm_loader(loader)
    if not ld and meta.get("loaders"):
        cand = [x for x in meta["loaders"] if _norm_loader(x)]
        ld = cand[0] if cand else ""
    mc = mc_version
    if not mc:
        gvs = [str(v) for v in (meta.get("game_versions") or []) if re.match(r"^\d+\.\d+(?:\.\d+)?$", str(v))]
        mc = gvs[0] if gvs else ""

    seen_pids = set()
    for pr in (meta.get("dependencies") or []):
        if pr.get("project_id"):
            seen_pids.add(pr["project_id"])
    seen_pids.add(meta.get("project_id") or "")

    dep_items = []   # [(vid, filename, label)] 按依赖在前的顺序执行
    dep_errors = []

    def walk(m):
        for d in (m.get("dependencies") or []):
            if d.get("dependency_type") != "required":
                continue
            if len(dep_items) >= 12:
                return
            pid = d.get("project_id") or ""
            try:
                dv = None
                if d.get("version_id") and _ID_RE.match(str(d["version_id"])):
                    dv = _fetch_json(f"{base}/version/{urllib.parse.quote(str(d['version_id']))}", timeout=15)
                elif pid and _ID_RE.match(pid) and pid not in seen_pids:
                    seen_pids.add(pid)
                    dv = _resolve_best_version(pid, mc, ld, base)
                if not dv or not dv.get("id"):
                    continue
                walk(dv)
                fobj = _primary_jar(dv)
                fn = fobj.get("filename") if fobj else ""
                if fn and not (mods_dir / fn).exists():
                    if all(x[0] != dv["id"] for x in dep_items):
                        dep_items.append((dv["id"], fn, d.get("reason") or ""))
            except Exception as e:
                dep_errors.append(str(e)[:80])

    if include_deps:
        try:
            walk(meta)
        except Exception as e:
            dep_errors.append(str(e)[:80])

    f0 = _primary_jar(meta)
    main_fn = f0.get("filename") if f0 else ""
    # 主模组放最后下（或最先下均可；先下前置保证模组 jar 到位时依赖已齐），但去重保护主模组
    ordered = dep_items + [(vid, main_fn or "", "主模组")]
    ids = [v for v, _, _ in ordered]
    label_map = {v: (label if label else "") for v, _, label in ordered}

    jids = []
    jobs_out = []
    for jvid, fn, tag in ordered:
        if fn and (mods_dir / fn).exists() and jvid != vid:
            continue  # 前置已存在同名文件，直接跳过
        jid, job = _new_job(jvid, mods_dir, instance_id)
        job["status"] = "queued"
        job["is_dependency"] = jvid != vid
        job["dep_label"] = tag
        if fn:
            job["filename"] = fn
        _update_job(jid, status="queued", filename=job["filename"],
                    is_dependency=(jvid != vid), dep_label=tag)
        jids.append(jid)
        jobs_out.append(dict(job))

    def _seq_worker():
        for j in jids:
            with _JOBS_LOCK:
                jvid = _JOBS.get(j, {}).get("version_id") or ""
            if not jvid:
                continue
            _update_job(j, status="preparing")
            _worker(j, jvid, mods_dir, base)

    threading.Thread(target=_seq_worker, daemon=True).start()
    first = jobs_out[-1] if jobs_out else {}
    return {
        "ok": True,
        "job": dict(first) if first else {},
        "jobs": jobs_out,
        "deps_count": max(0, len(jobs_out) - 1),
        "dep_warnings": dep_errors[:3],
        "main_filename": main_fn,
    }


def _update_job(jid, **kw):
    with _JOBS_LOCK:
        if jid in _JOBS:
            _JOBS[jid].update(kw)


def _commit_no_overwrite(tmp, dest):
    """同卷硬链接原子提交：若目标已存在则失败且不覆盖，再删除 .part。"""
    try:
        os.link(str(tmp), str(dest))
    except FileExistsError:
        raise ValueError(f"目标目录已存在同名文件，未覆盖：{dest.name}")
    except Exception:
        # 回退：Windows 下 os.rename 在目标存在时同样抛错
        os.rename(str(tmp), str(dest))
        return
    os.unlink(str(tmp))


def _verify_hash(path, algo, expected):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    if not hmac.compare_digest(h.hexdigest().lower(), expected.lower()):
        raise ValueError(f"{algo.upper()} 校验失败，下载文件可能损坏，已删除临时文件")


def _worker(jid, vid, mods_dir, api_base=""):
    base = api_base or API_BASE
    tmp = None
    try:
        meta = _fetch_json(f"{base}/version/{urllib.parse.quote(vid)}", timeout=15)
        fobj = _primary_jar(meta)
        if not fobj:
            raise ValueError("该版本没有可下载的 .jar 文件")
        filename = _valid_filename(fobj.get("filename"))
        url = fobj.get("url") or ""
        _validate_download_url(url, base)
        algo, expected_hash = _file_hash_info(fobj)
        expected_size = int(fobj.get("size") or 0)
        if expected_size > MAX_FILE_BYTES:
            raise ValueError("文件超过 1GB 安全上限")

        mods_dir.mkdir(parents=True, exist_ok=True)
        dest = mods_dir / filename
        if dest.exists():
            raise ValueError(f"目标 mods 目录已存在同名文件，未覆盖：{filename}")
        tmp = mods_dir / (filename + f".part-{jid}")

        _update_job(jid, status="running", filename=filename,
                    version_name=meta.get("version_number") or meta.get("name") or vid,
                    total_bytes=expected_size, path=str(dest))

        # 探测 Range 支持
        range_total = None
        try:
            with _http_get(url, headers={"Range": "bytes=0-0"}, timeout=12) as pr:
                if pr.status == 206:
                    cr = pr.headers.get("Content-Range") or ""
                    m = re.search(r"/(\d+)\s*$", cr)
                    if m:
                        range_total = int(m.group(1))
        except Exception:
            range_total = None

        state = {"done": 0, "t0": time.time(), "last_t": time.time(), "last_bytes": 0, "speed": 0.0}
        lock = threading.Lock()

        def tick(delta):
            now = time.time()
            with lock:
                state["done"] += delta
                done = state["done"]
                tot = state.get("total") or expected_size or 0
                if now - state["last_t"] >= 0.15:
                    inst_speed = (done - state["last_bytes"]) / max(0.001, now - state["last_t"])
                    state["speed"] = inst_speed if state["speed"] <= 0 else state["speed"] * 0.55 + inst_speed * 0.45
                    state["last_t"] = now
                    state["last_bytes"] = done
                    spd = state["speed"]
                else:
                    spd = state["speed"]
            pct = round(min(100.0, done * 100.0 / tot), 1) if tot else 0
            _update_job(jid, downloaded_bytes=done, total_bytes=tot or done, percent=pct, speed_bps=round(spd))

        if range_total and range_total > 0:
            with lock:
                state["total"] = range_total
            _update_job(jid, total_bytes=range_total, mode="segmented")
            # 至少 512KB 以上才分段；小文件单流
            if range_total >= 512 * 1024:
                parts = max(2, min(4, range_total // (1024 * 1024)))
                parts = max(2, parts) if range_total >= 2 * 1024 * 1024 else 2
                with open(tmp, "wb") as f:
                    f.truncate(range_total)

                def seg_worker(i):
                    start = range_total * i // parts
                    end = (range_total * (i + 1) // parts) - 1
                    want = end - start + 1
                    for attempt in range(3):
                        got = 0
                        pos = start
                        try:
                            with _http_get(url, headers={"Range": f"bytes={start}-{end}"}, timeout=30) as resp:
                                if resp.status != 206:
                                    raise RuntimeError(f"分段请求未返回 206（HTTP {resp.status}）")
                                with open(tmp, "r+b") as out:
                                    out.seek(start)
                                    while True:
                                        buf = resp.read(CHUNK)
                                        if not buf:
                                            break
                                        if pos + len(buf) > end + 1:
                                            raise ValueError("服务端返回的分段字节超出请求范围")
                                        out.write(buf)
                                        pos += len(buf)
                                        got += len(buf)
                                        tick(len(buf))
                            if got != want:
                                raise ValueError(f"分段字节不完整（{got}/{want}）")
                            return
                        except Exception:
                            # 重试前回退本段已计字节（重下整段）
                            with lock:
                                state["done"] -= got
                            if attempt == 2:
                                raise

                with concurrent.futures.ThreadPoolExecutor(max_workers=parts) as ex:
                    futs = [ex.submit(seg_worker, i) for i in range(parts)]
                    for fu in futs:
                        fu.result()
            else:
                _download_single(url, tmp, tick, max_bytes=(expected_size if expected_size else MAX_FILE_BYTES))
        else:
            _download_single(url, tmp, tick, max_bytes=(expected_size if expected_size else MAX_FILE_BYTES))

        actual_size = tmp.stat().st_size
        if expected_size and actual_size != expected_size:
            raise ValueError(f"下载大小不符（{actual_size}/{expected_size}）")
        _update_job(jid, status="verifying", speed_bps=0, percent=99.9)
        _verify_hash(tmp, algo, expected_hash)
        _commit_no_overwrite(tmp, dest)
        tmp = None
        _update_job(jid, status="done", percent=100, downloaded_bytes=actual_size,
                    total_bytes=actual_size, speed_bps=0, finished_at=time.time())
    except Exception as e:
        if tmp is not None:
            try:
                Path(tmp).unlink(missing_ok=True)
            except Exception:
                pass
        _update_job(jid, status="error", speed_bps=0,
                    error=str(e)[:360], finished_at=time.time())


def _download_single(url, tmp, tick, max_bytes=MAX_FILE_BYTES):
    cap = int(max_bytes or MAX_FILE_BYTES)
    got = 0
    with _http_get(url, timeout=30) as resp:
        if resp.status not in (200, 206):
            raise RuntimeError(f"下载失败（HTTP {resp.status}）")
        with open(tmp, "wb") as out:
            while True:
                buf = resp.read(CHUNK)
                if not buf:
                    break
                got += len(buf)
                if got > cap:
                    raise ValueError(f"服务端实际发送字节超过预期上限（>{cap}），已中止下载")
                out.write(buf)
                tick(len(buf))

def start_pack_download(version_id, api_base=""):
    """把直链 .mrpack/.zip 整合包下载进上传暂存区并做哈希校验，完成后可直接走原 pack_identify/pack_init 向导。"""
    from .packs import PACK_STAGING, PACK_MAX_UPLOAD
    vid = str(version_id or "").strip()
    if not _ID_RE.match(vid):
        return {"ok": False, "error": "版本 ID 无效"}
    try:
        base = _norm_api_base(api_base)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    with _JOBS_LOCK:
        running = sum(1 for j in _JOBS.values() if j.get("status") in ("preparing", "running", "queued"))
        if running >= MAX_ACTIVE_JOBS:
            return {"ok": False, "error": f"同时进行的下载已达 {MAX_ACTIVE_JOBS} 个，请稍候"}
    jid = "pk-" + uuid.uuid4().hex[:10]
    job = {
        "id": jid, "job_type": "modpack", "version_id": vid, "instance_id": "",
        "mods_dir": str(PACK_STAGING), "filename": "", "version_name": "",
        "status": "preparing", "mode": "direct", "total_bytes": 0, "downloaded_bytes": 0,
        "percent": 0, "speed_bps": 0, "error": "", "path": "", "stage_id": "",
        "started_at": time.time(), "finished_at": None,
    }
    with _JOBS_LOCK:
        _JOBS[jid] = job
    threading.Thread(target=_pack_worker, args=(jid, vid, base), daemon=True).start()
    return {"ok": True, "job": dict(job)}


def _pack_worker(jid, vid, base):
    from .packs import PACK_STAGING, PACK_MAX_UPLOAD
    tmp = None
    try:
        meta = _fetch_json(f"{base}/version/{urllib.parse.quote(vid)}", timeout=15)
        files = meta.get("files") or []
        packs = [f for f in files if str(f.get("filename") or f.get("url") or "").lower().split("?")[0].endswith((".mrpack", ".zip"))]
        fobj = next((f for f in packs if f.get("primary")), packs[0] if packs else None)
        if not fobj:
            raise ValueError("该版本没有直链整合包文件（可能是网盘分享，请用「网盘下载」打开）")
        raw_name = str(fobj.get("filename") or "").strip()
        ext = ".mrpack" if raw_name.lower().endswith(".mrpack") else ".zip"
        safe_name = re.sub(r"[\\/:*?\"<>|]", "_", Path(raw_name).name)[:150] if raw_name else f"整合包{ext}"
        if not safe_name.lower().endswith(ext):
            safe_name += ext
        url = fobj.get("url") or ""
        _validate_download_url(url, base)
        algo, expected_hash = _file_hash_info(fobj)
        expected_size = int(fobj.get("size") or 0)
        if expected_size > PACK_MAX_UPLOAD:
            raise ValueError("整合包超过 2 GB 安全上限")

        PACK_STAGING.mkdir(parents=True, exist_ok=True)
        sid = uuid.uuid4().hex + ext
        dest = PACK_STAGING / sid
        tmp = PACK_STAGING / (sid + ".part")
        state = {"done": 0, "t0": time.time(), "last_t": time.time(), "last_bytes": 0, "speed": 0.0}
        lock = threading.Lock()

        def tick(delta):
            now = time.time()
            with lock:
                state["done"] += delta
                if now - state["last_t"] >= 0.2:
                    inst_spd = (state["done"] - state["last_bytes"]) / max(0.001, now - state["last_t"])
                    state["speed"] = inst_spd if state["speed"] <= 0 else state["speed"] * 0.5 + inst_spd * 0.5
                    state["last_t"] = now
                    state["last_bytes"] = state["done"]
                spd = state["speed"]
            tot = expected_size or 0
            pct = round(min(100.0, state["done"] * 100.0 / tot), 1) if tot else 0
            _update_job(jid, downloaded_bytes=state["done"], total_bytes=tot or state["done"],
                        percent=pct, speed_bps=round(spd))

        _update_job(jid, status="running", filename=safe_name,
                    version_name=meta.get("version_number") or meta.get("name") or vid,
                    total_bytes=expected_size)
        max_pack_bytes = expected_size if expected_size > 0 else PACK_MAX_UPLOAD
        with _http_get(url, timeout=60) as resp:
            if resp.status not in (200, 206):
                raise RuntimeError(f"整合包下载失败（HTTP {resp.status}）")
            got = 0
            with open(tmp, "wb") as out:
                while True:
                    buf = resp.read(CHUNK)
                    if not buf:
                        break
                    got += len(buf)
                    if got > max_pack_bytes:
                        raise ValueError("服务端实际发送字节超过整合包安全上限，已中止下载")
                    out.write(buf)
                    tick(len(buf))
        actual = tmp.stat().st_size
        if expected_size and actual != expected_size:
            raise ValueError(f"整合包大小不符（{actual}/{expected_size}）")
        _update_job(jid, status="verifying", percent=99.9, speed_bps=0)
        _verify_hash(tmp, algo, expected_hash)
        os.replace(tmp, dest)
        tmp = None
        _update_job(jid, status="done", percent=100, downloaded_bytes=actual,
                    total_bytes=actual, speed_bps=0, stage_id=sid, finished_at=time.time())
    except Exception as e:
        if tmp is not None:
            try:
                Path(tmp).unlink(missing_ok=True)
            except Exception:
                pass
        _update_job(jid, status="error", speed_bps=0, error=str(e)[:360], finished_at=time.time())


def open_external_url(url):
    """在系统默认浏览器打开受信任的社区/网盘 https 下载页（白名单域名，防 file:// 与任意跳转滥用）。"""
    import webbrowser
    u = str(url or "").strip()[:500]
    try:
        p = urllib.parse.urlparse(u)
    except Exception:
        return {"ok": False, "error": "链接格式无效"}
    if p.scheme != "https" or p.username or p.password or not p.hostname:
        return {"ok": False, "error": "只允许打开 https:// 安全链接"}
    host = p.hostname.lower()
    allowed = ("quark.cn", "baidu.com", "123pan.com", "123912.com", "bbsmc.net", "modrinth.com", "lanzou", "aliyundrive", "alipan.com")
    ok_host = any(host == a or host.endswith("." + a) for a in allowed)
    if not ok_host:
        return {"ok": False, "error": "仅允许打开主流网盘或模组社区网站链接"}
    threading.Thread(target=lambda: webbrowser.open(u), daemon=True).start()
    return {"ok": True}

