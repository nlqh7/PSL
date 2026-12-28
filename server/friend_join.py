# -*- coding: utf-8 -*-
"""朋友侧「粘贴一个地址 → 自动识别整合包 → 补齐并启动进服」业务层。

职责边界：
- 地址与名片校验：支持 PSLF1 好友口令、纯 host:port、浏览器复制的 http(s)://host:port/... 链接或整段邀请话。
  名片 JSON 做严格结构/哈希/白名单域名校验，绝不信任其中的本地路径或任意 URL。
- 路径安全：游戏根目录默认 `<仓库同级>/PSLClient`（PSL 自管），实例目录名只由本地计算的 10 位 hex instance_key
  派生（不直接采用名片里的任意目录名）；模组文件名经过严格的 basename 白名单校验并做目录包含检查。
- 模组与配置：优先 Modrinth CDN / MCIM 镜像 / CurseForge 镜像（SHA1 强校验）；失败或公网查不到的模组由房主地址
  `/.psl/files/<sha1>` 直传兜底（仅连接用户输入的那个 host:port，禁代理禁重定向，强制 SHA1 校验）。
  旧版由 PSL 管理但本次房主移除的模组移入 `mods_disabled/psl-old-...`（遵守「不直接删模组」红线）；
  朋友自己额外放的 jar 与 `saves/` 世界存档绝不碰。
- 令牌安全：正版/皮肤站 access_token 只存在于内存，绝不写入日志、错误提示或任何接口响应。
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from . import accounts, client_runtime, crash_diag, friends
from .config import BASE, _atomic_write_text

STATE_FILE = BASE / "data" / "friend_instances.json"
DEFAULT_GAME_ROOT = BASE.parent / "PSLClient"

_MANIFEST_MAX_BYTES = 4 * 1024 * 1024
_MOD_MAX_BYTES = 256 * 1024 * 1024
_OVERRIDES_MAX_BYTES = 48 * 1024 * 1024
_OVERRIDES_ALLOWED_TOPS = ("config", "defaultconfigs")
_ALLOWED_OVERRIDES_EXT = {".toml", ".json", ".cfg", ".conf", ".properties", ".xml", ".yaml", ".yml", ".ini", ".txt", ".png", ".lang", ".ogg", ".mcmeta"}
_SENSITIVE_OV_RE = re.compile(r"(?:^|[/_.-])(server\.properties|rcon|password|passwd|secret|token|ops|whitelist|banned|banned-players|banned-ips)(?:[/_.-]|$)", re.I)

_JOB_LOCK = threading.Lock()
_PROC = None
_REDACT_SECRETS: list[str] = []
_LAST_CRASH_TAIL = ""
_GAME_LAUNCHED_AT = 0.0
_DIAG_CACHE = {}
_JOB: dict = {
    "running": False, "cancel": False, "finished": False, "launched": False, "game_running": False,
    "stage": "", "detail": "", "percent": 0, "done_bytes": 0, "total_bytes": 0,
    "error": "", "summary": "", "instance_name": "", "pack_name": "", "server_addr": "",
    "pid": 0, "exit_code": None, "started_at": 0.0, "finished_at": 0.0,
    "need_account": False, "launch_requested": True,
}


def _redact(text: str) -> str:
    s = str(text or "")
    for tok in list(_REDACT_SECRETS):
        if tok and len(tok) >= 8:
            s = s.replace(tok, "***")
    s = re.sub(r"(?i)(access[_-]?token[\"'\s:=]+)([A-Za-z0-9._-]{20,})", r"\1***", s)
    return s


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # 不跟随任何重定向


# ---------------------------------------------------------------------------
# 输入解析与远端名片拉取
# ---------------------------------------------------------------------------

def resolve_target_input(text: str) -> dict:
    """把用户输入规整为 {host, port, address, scheme}。兼容整段话、口令与带 http(s):// 的链接。"""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("请先粘贴房主发给你的地址")

    scheme = None
    host, port = None, None

    # 1) 显式带 scheme 的 URL（如 http://xxx.sakurafrp.com:12345 或 https://...）
    m_url = re.search(r"(?i)(https?)://([A-Za-z0-9.\-:\[\]]+)", raw)
    if m_url:
        scheme = m_url.group(1).lower()
        hostport = m_url.group(2)
        try:
            h, p = friends.parse_host_port(hostport, default_port=(443 if scheme == "https" else 80))
            # 浏览器复制 http://host（无端口）时默认 80 多半不对；但若用户明确给了 :port 用该 port。
            if ":" not in hostport and not hostport.startswith("["):
                # 未写端口时退回 MC 默认端口 25565（朋友分享地址一般带公网端口，不写端口按默认 25565 更合理）
                h, p = friends.parse_host_port(hostport, default_port=25565)
            host, port = h, p
        except friends.FriendInputError as e:
            raise ValueError(str(e))

    if host is None:
        try:
            parsed = friends.parse_friend_input(raw)
            host, port = parsed["host"], int(parsed["port"])
        except friends.FriendInputError as e:
            raise ValueError(str(e))

    address = friends.format_addr(host, int(port))
    return {"host": host, "port": int(port), "address": address, "scheme": scheme or "http"}


def _fetch_owner_json(host: str, port: int, scheme: str, path: str, max_bytes: int, timeout: float = 8.0):
    url = f"{scheme}://{friends.format_addr(host, int(port))}{path}"
    schemes = [scheme] if scheme == "https" else [scheme, "https"]
    last_err = "无法连接"
    for sch in dict.fromkeys(schemes):
        u = f"{sch}://{friends.format_addr(host, int(port))}{path}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        req = urllib.request.Request(u, headers={"User-Agent": "PSL-Friend/1.0", "Accept": "application/json"}, method="GET")
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise ValueError("响应过大")
            obj = json.loads(raw.decode("utf-8"))
            return obj, sch
        except Exception as e:
            last_err = str(e)[:120]
            continue
    raise RuntimeError(last_err)


def _download_owner_bytes(host: str, port: int, scheme: str, sha1: str, expected_size: int,
                          max_bytes: int, cancel_check=None, timeout: float = 45.0) -> bytes:
    """从房主 mux 拉取精确 sha1 文件到内存（仅用于配置 zip 等小文件）；禁代理、禁重定向、强校验 sha1。"""
    if not re.fullmatch(r"[0-9a-f]{40}", sha1):
        raise ValueError("非法 sha1")
    u = f"{scheme}://{friends.format_addr(host, int(port))}/.psl/files/{sha1}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    req = urllib.request.Request(u, headers={"User-Agent": "PSL-Friend/1.0"}, method="GET")
    with opener.open(req, timeout=timeout) as r:
        cap = min(int(max_bytes), int(expected_size) + 4 * 1024 * 1024 if expected_size else int(max_bytes))
        buf = bytearray()
        while True:
            if cancel_check and cancel_check():
                raise client_runtime.CancelledError("已取消")
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > cap:
                raise RuntimeError("房主直传文件超出大小上限，已中止")
    data = bytes(buf)
    if hashlib.sha1(data).hexdigest() != sha1:
        raise RuntimeError("房主直传文件 SHA1 校验未通过")
    return data


def _download_owner_to_file(host: str, port: int, scheme: str, sha1: str, expected_size: int,
                            dest: Path, cancel_check=None, timeout: float = 45.0) -> None:
    """从房主 mux 流式下载模组 jar 到 dest（.part 临时文件 + sha1 校验后原子替换）。"""
    if not re.fullmatch(r"[0-9a-f]{40}", sha1):
        raise ValueError("非法 sha1")
    u = f"{scheme}://{friends.format_addr(host, int(port))}/.psl/files/{sha1}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    req = urllib.request.Request(u, headers={"User-Agent": "PSL-Friend/1.0"}, method="GET")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f"{dest.name}.{os.getpid()}.{sha1[:8]}.part")
    h = hashlib.sha1()
    total = 0
    cap = min(_MOD_MAX_BYTES, int(expected_size) + 4 * 1024 * 1024 if expected_size else _MOD_MAX_BYTES)
    try:
        with opener.open(req, timeout=timeout) as r, open(part, "wb") as out:
            while True:
                if cancel_check and cancel_check():
                    raise client_runtime.CancelledError("已取消")
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > cap:
                    raise RuntimeError("模组文件超出大小上限")
                h.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if h.hexdigest() != sha1:
            raise RuntimeError("SHA1 校验未通过")
        os.replace(str(part), str(dest))
    except Exception:
        part.unlink(missing_ok=True)
        raise


def _safe_mod_filename(name: str) -> str:
    s = str(name or "").strip()
    if not s or "/" in s or "\\" in s or ".." in s or ":" in s:
        raise ValueError("模组文件名不合法")
    if any(ord(ch) < 32 for ch in s):
        raise ValueError("模组文件名含非法控制字符")
    if not s.lower().endswith(".jar"):
        s = s + ".jar"
    if len(s) > 180:
        s = s[:172] + ".jar"
    return s


def validate_manifest(obj) -> dict:
    """严格校验远端名片 JSON 结构，返回净化后的副本（剔除所有未白名单公网 URL 与非法条目）。"""
    if not isinstance(obj, dict):
        raise ValueError("房主返回的名片不是有效 JSON 对象")
    app = str(obj.get("app") or "")
    if app != "psl-pack-share/1" and not (obj.get("v") == 1 and obj.get("name") and isinstance(obj.get("files"), list)):
        raise ValueError("这不是 PSL 整合包分享地址（未识别到 psl-pack-share/1 名片）")

    name = str(obj.get("name") or "个人服务器")[:60].strip() or "个人服务器"
    mc = str(obj.get("mc") or "").strip()
    if not re.match(r"^[0-9]+\.[0-9]+(\.[0-9]+)?([._-][0-9A-Za-z]+)?$", mc):
        raise ValueError("名片缺少有效的 Minecraft 版本号")

    lk = str(obj.get("loader_kind") or "").lower().strip()
    lv = str(obj.get("loader_version") or "").strip()
    if lk not in ("neoforge", "forge", "fabric") or not re.match(r"^[0-9][0-9A-Za-z.\-]{0,40}$", lv):
        raise ValueError("名片中的模组加载器信息不完整或不支持")

    from .pack_share import _clean_public_urls
    files = []
    seen_sha1 = set()
    seen_name = set()
    for raw in (obj.get("files") or [])[:1000]:
        if not isinstance(raw, dict):
            continue
        sha1 = str(raw.get("sha1") or "").lower().strip()
        if not re.fullmatch(r"[0-9a-f]{40}", sha1) or sha1 in seen_sha1:
            continue
        try:
            fname = _safe_mod_filename(raw.get("name") or "")
        except Exception:
            continue
        if fname.lower() in seen_name:
            continue
        sz = int(raw.get("size") or 0)
        if sz < 0 or sz > _MOD_MAX_BYTES:
            continue
        seen_sha1.add(sha1)
        seen_name.add(fname.lower())
        urls = _clean_public_urls(raw.get("urls") or [])
        src = str(raw.get("source") or ("modrinth" if urls else "host"))
        if src not in ("modrinth", "curseforge", "host"):
            src = "host"
        files.append({
            "name": fname,
            "title": str(raw.get("title") or fname[:-4])[:80],
            "sha1": sha1,
            "size": sz,
            "source": src,
            "urls": urls,
        })

    ov = obj.get("overrides")
    ov_clean = None
    if isinstance(ov, dict):
        osha1 = str(ov.get("sha1") or "").lower().strip()
        if re.fullmatch(r"[0-9a-f]{40}", osha1):
            ov_clean = {
                "sha1": osha1,
                "size": max(0, min(_OVERRIDES_MAX_BYTES, int(ov.get("size") or 0))),
                "count": max(0, min(5000, int(ov.get("count") or 0))),
            }

    # instance_key 只信任合法的 10 位 hex；否则本地根据 name|mc 重算
    ikey = str(obj.get("instance_key") or "").lower().strip()
    if not re.fullmatch(r"[0-9a-f]{10}", ikey):
        ikey = hashlib.sha256(f"{name}|{mc}".encode("utf-8")).hexdigest()[:10]
    mid = str(obj.get("manifest_id") or "").strip()[:32]

    return {
        "v": 1,
        "app": "psl-pack-share/1",
        "name": name,
        "mc": mc,
        "loader": str(obj.get("loader") or f"{lk.title()} {lv}")[:60],
        "loader_kind": lk,
        "loader_version": lv,
        "instance_key": ikey,
        "instance_name": f"psl-{ikey}",  # 本地派生，绝不直接用远端 instance_name
        "manifest_id": mid,
        "overrides": ov_clean,
        "files": files,
        "stats": {
            "mods_total": len(files),
            "public_cdn": sum(1 for f in files if f["urls"]),
            "host_only": sum(1 for f in files if not f["urls"]),
        },
    }


def game_root_path() -> Path:
    return Path(DEFAULT_GAME_ROOT).resolve()


def instance_dir_for(instance_name: str) -> Path:
    if not re.fullmatch(r"psl-[0-9a-f]{10}", instance_name):
        raise ValueError("非法实例标识")
    gr = game_root_path()
    p = (gr / "versions" / instance_name).resolve()
    if not str(p).lower().startswith(str(gr).lower() + os.sep):
        raise ValueError("实例路径越界")
    return p


# ---------------------------------------------------------------------------
# 本地状态持久化与已具备匹配
# ---------------------------------------------------------------------------

def _load_state() -> dict:
    try:
        if STATE_FILE.exists():
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("instances"), dict):
                return d
    except Exception:
        pass
    return {"version": 1, "instances": {}}


def _save_state(st: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(STATE_FILE, json.dumps(st, ensure_ascii=False, indent=2))


def _dir_jar_sha1s(mods_dir: Path) -> dict[str, str]:
    """返回 {filename_lower: sha1} 与路径映射列表用局部小函数。"""
    out = {}
    if not mods_dir.is_dir():
        return out
    for p in mods_dir.glob("*.jar"):
        if not p.is_file() or p.name.endswith(".disabled"):
            continue
        try:
            h = hashlib.sha1()
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            out[p.name.lower()] = h.hexdigest()
        except Exception:
            continue
    return out


def _compute_local_match(m: dict, instance_dir: Path) -> dict:
    mods_dir = instance_dir / "mods"
    local_by_name = _dir_jar_sha1s(mods_dir)
    local_all_sha1s = set(local_by_name.values())

    have = 0
    need = 0
    need_bytes = 0
    pub_missing = 0
    host_missing = 0
    for f in m["files"]:
        ok = (f["sha1"] in local_all_sha1s)
        if not ok and f["name"].lower() in local_by_name:
            # 同名但内容不同：仍需要重新下载
            ok = (local_by_name[f["name"].lower()] == f["sha1"])
        if ok:
            have += 1
        else:
            need += 1
            need_bytes += int(f["size"] or 0)
            if f["urls"]:
                pub_missing += 1
            else:
                host_missing += 1

    marker_path = instance_dir / ".psl-overrides-sha1"
    applied_ov = ""
    try:
        if marker_path.is_file():
            applied_ov = marker_path.read_text(encoding="utf-8").strip()
    except Exception:
        applied_ov = ""
    ov_sha1 = (m.get("overrides") or {}).get("sha1") or ""
    overrides_needed = bool(m.get("overrides") and applied_ov != ov_sha1)

    st = _load_state().get("instances", {}).get(m["instance_name"]) or {}
    runtime_ready = bool(
        st.get("runtime_complete")
        and st.get("mc") == m["mc"]
        and st.get("loader_version") == m["loader_version"]
        and (instance_dir / f"{m['instance_name']}.json").is_file()
        and (instance_dir / f"{m['instance_name']}.jar").is_file()
    )
    all_ready = runtime_ready and (need == 0) and not overrides_needed
    # 本地 Java 预检（只查本机，不联网）：不匹配时前端提前告知将自动准备对应 Java，无需手动装 JDK
    try:
        req_java = client_runtime.java_requirement(mc_version=m["mc"], loader_kind=m["loader_kind"], loader_version=m["loader_version"])
        j_found = client_runtime.find_java_in_range(req_java, extra_roots=[game_root_path()], use_settings=True)
        java_label, java_ready = req_java.label, bool(j_found)
    except Exception:
        java_label, java_ready = "", True
    return {
        "instance_dir": str(instance_dir),
        "have_mods": have,
        "need_mods": need,
        "need_bytes": need_bytes,
        "public_missing": pub_missing,
        "host_missing": host_missing,
        "overrides_needed": overrides_needed,
        "runtime_ready": runtime_ready,
        "all_ready": all_ready,
        "local_managed_count": len(st.get("managed_files") or {}),
        "java_label": java_label,
        "java_ready": java_ready,
    }


# ---------------------------------------------------------------------------
# 预览接口
# ---------------------------------------------------------------------------

def preview_join(mgr=None, body: dict | None = None) -> dict:
    body = body if isinstance(body, dict) else {}
    text = str(body.get("address") or body.get("text") or "")
    try:
        tgt = resolve_target_input(text)
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    host, port = tgt["host"], tgt["port"]
    address = tgt["address"]
    timeout = float(body.get("timeout") or 7.0)
    timeout = max(2.0, min(15.0, timeout))

    try:
        raw_m, used_scheme = _fetch_owner_json(host, port, tgt["scheme"], "/.psl/manifest.json", _MANIFEST_MAX_BYTES, timeout=timeout)
    except Exception:
        # 对方没开名片服务或网络不通：前端自动识别场景保持安静，不报错弹窗
        return {
            "ok": True, "has_pack_share": False, "address": address,
            "hint": "这个地址暂时没有响应整合包名片（房主需要开启内网穿透隧道后才会附带名片；普通地址仍可正常作为好友保存）。",
        }

    try:
        m = validate_manifest(raw_m)
    except ValueError as e:
        return {"ok": True, "has_pack_share": False, "address": address, "hint": str(e)}

    instance_dir = instance_dir_for(m["instance_name"])
    lm = _compute_local_match(m, instance_dir)
    from .pack_share import _clean_public_urls  # noqa: F401（确保未引入额外字段）
    # 仅返回安全的公开摘要（manifest 内本身不含本地路径）
    safe_files = [
        {"name": f["name"], "title": f["title"], "size": f["size"], "source": f["source"], "public": bool(f["urls"])}
        for f in m["files"][:80]
    ]
    return {
        "ok": True,
        "has_pack_share": True,
        "address": address,
        "scheme": used_scheme or tgt["scheme"],
        "name": m["name"],
        "mc": m["mc"],
        "loader": m["loader"],
        "loader_kind": m["loader_kind"],
        "loader_version": m["loader_version"],
        "manifest_id": m["manifest_id"],
        "stats": m["stats"],
        "overrides_count": (m.get("overrides") or {}).get("count", 0),
        "local": lm,
        "account": client_runtime.account_public_summary(),
        "sample_mods": safe_files,
    }


# ---------------------------------------------------------------------------
# 安全应用配置覆盖包
# ---------------------------------------------------------------------------

def apply_overrides_zip(data: bytes, expected_sha1: str, instance_dir: Path, write_options: bool = True) -> int:
    """在客户端实例目录内安全解压配置覆盖包（白名单目录+白名单扩展名+防 zip-slip+防 zip bomb）。"""
    if hashlib.sha1(data).hexdigest() != expected_sha1:
        raise ValueError("配置覆盖包 SHA1 校验失败")
    if len(data) > _OVERRIDES_MAX_BYTES:
        raise ValueError("配置覆盖包过大")
    inst = Path(instance_dir).resolve()
    inst.mkdir(parents=True, exist_ok=True)
    from .pack_share import _SENSITIVE_NAME_RE as _HOST_SENS_RE
    written = 0
    raw_total = 0

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = zf.infolist()
        if len(infos) > 6000:
            raise ValueError("配置覆盖包文件数量异常")
        for info in infos:
            if info.file_size < 0 or info.file_size > 16 * 1024 * 1024:
                continue
            raw_total += info.file_size
            if raw_total > 128 * 1024 * 1024:
                raise ValueError("配置覆盖包解压体积超限")
            fn = info.filename.replace("\\", "/")
            if not fn or info.is_dir() or fn.startswith("/") or "%" in fn or "\\" in info.filename:
                continue
            parts = fn.split("/")
            if any(p in ("", ".", "..") for p in parts) or ":" in fn:
                continue
            top = parts[0].lower()
            if top == "options.txt":
                if not write_options:
                    continue  # 二次同步时保留朋友自己的窗口/键位微调
                pass
            elif top in _OVERRIDES_ALLOWED_TOPS and len(parts) >= 2:
                pass
            elif top == "kubejs" and len(parts) >= 3 and parts[1].lower() == "assets":
                pass
            else:
                continue
            if _SENSITIVE_OV_RE.search(fn) or _HOST_SENS_RE.search(parts[-1]):
                continue
            ext = Path(fn).suffix.lower()
            if ext not in _ALLOWED_OVERRIDES_EXT:
                continue
            target = (inst / fn).resolve()
            if not str(target).lower().startswith(str(inst).lower() + os.sep):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            content = zf.read(info)
            tmp = target.with_name(target.name + f".psl{os.getpid()}.tmp")
            tmp.write_bytes(content)
            os.replace(str(tmp), str(target))
            written += 1
    return written


# ---------------------------------------------------------------------------
# 单个模组下载：公网源优先，房主直传兜底（两轮重试）
# ---------------------------------------------------------------------------

def _fetch_one_mod(f: dict, tgt: dict, mods_dir: Path, cancel_check) -> tuple[bool, int, str]:
    dest = mods_dir / f["name"]
    if client_runtime._hash_matches(dest, sha1=f["sha1"]):
        return True, 0, "cached"
    urls = list(f.get("urls") or [])
    host_port = tgt["address"]
    # 房主直传 URL 由朋友本地用 host/port 构造，绝不用 manifest 里的任意 URL
    owner_first_urls = None  # 标记走房主直传函数

    last_err = ""
    # 最多两轮：第 1 轮公网源 → 房主直传；第 2 轮针对失败项再试一次公网镜像（先镜像顺序反转）与房主直传
    for attempt in range(2):
        if cancel_check and cancel_check():
            raise client_runtime.CancelledError("已取消下载")
        ordered_urls = urls if attempt == 0 else list(reversed(urls))
        if ordered_urls:
            try:
                client_runtime._dl_file(
                    ordered_urls, dest, sha1=f["sha1"], max_bytes=_MOD_MAX_BYTES,
                    timeout=45, cancel_check=cancel_check,
                )
                if client_runtime._hash_matches(dest, sha1=f["sha1"]):
                    return True, int(f["size"] or 0), "public"
            except client_runtime.CancelledError:
                raise
            except Exception as e:
                last_err = str(e)[:120]
        try:
            _download_owner_to_file(
                tgt["host"], tgt["port"], tgt["scheme"], f["sha1"], int(f["size"] or 0),
                dest, cancel_check=cancel_check, timeout=60,
            )
            return True, int(f["size"] or 0), "owner"
        except client_runtime.CancelledError:
            raise
        except Exception as e:
            last_err = f"房主直传也失败：{str(e)[:100]}"
    return False, 0, last_err or "下载失败"


# ---------------------------------------------------------------------------
# 异步任务状态机
# ---------------------------------------------------------------------------

def _sanitize_diag_for_api(diag) -> dict:
    if not isinstance(diag, dict) or not diag.get("headline"):
        return {}
    out = {
        "headline": _redact(str(diag.get("headline") or ""))[:85],
        "items": [_redact(str(x))[:200] for x in (diag.get("items") or [])[:4] if str(x or "").strip()],
        "mods": [_redact(str(x))[:120] for x in (diag.get("mods") or [])[:8] if str(x or "").strip()],
        "deps": [_redact(str(x))[:140] for x in (diag.get("deps") or [])[:4] if str(x or "").strip()],
        "confidence": str(diag.get("confidence") or "medium") if diag.get("confidence") in ("high", "medium", "low") else "medium",
        "report_name": _redact(str(diag.get("report_name") or "").replace("\\", "/").split("/")[-1])[:120],
    }
    return out if out["headline"] else {}


def job_status() -> dict:
    with _JOB_LOCK:
        d = dict(_JOB)
        global _PROC, _LAST_CRASH_TAIL
        proc = _PROC
        if proc is not None:
            try:
                rc = proc.poll()
            except Exception:
                rc = None
            if rc is None:
                d["game_running"] = True
                d["exit_code"] = None
            else:
                d["game_running"] = False
                d["exit_code"] = rc
                if rc != 0 and not _LAST_CRASH_TAIL:
                    try:
                        inst_name = d.get("instance_name") or ""
                        p = instance_dir_for(inst_name) / "logs" / "psl-latest.log" if inst_name else None
                        if p and p.is_file():
                            raw = p.read_bytes()[-8192:]
                            _LAST_CRASH_TAIL = _redact(raw.decode("utf-8", errors="replace")[-1600:])
                    except Exception:
                        pass
            # 崩溃诊断：仅在游戏非零退出时计算一次并按进程缓存，所有字段再过 _redact
            if rc is not None and int(rc) != 0:
                inst_name = str(d.get("instance_name") or "")
                ckey = (id(proc), int(rc), inst_name, round(float(_GAME_LAUNCHED_AT or 0.0), 3))
                if ckey not in _DIAG_CACHE:
                    diag_obj = {}
                    try:
                        if inst_name:
                            inst_dir = instance_dir_for(inst_name)
                            lp = inst_dir / "logs" / "psl-latest.log"
                            tail_for_diag = lp.read_bytes()[-16384:].decode("utf-8", errors="replace") if lp.is_file() else ""
                            diag_obj = crash_diag.analyze_instance(
                                inst_dir, exit_code=int(rc), extra_log=tail_for_diag,
                                since_ts=float(_GAME_LAUNCHED_AT or 0.0),
                            )
                    except Exception:
                        diag_obj = {}
                    _DIAG_CACHE.clear()
                    _DIAG_CACHE[ckey] = _sanitize_diag_for_api(diag_obj)
                d["diag"] = dict(_DIAG_CACHE.get(ckey) or {})
            else:
                d["diag"] = {}
        else:
            d["game_running"] = False
            d["diag"] = {}
    d["detail"] = _redact(d.get("detail") or "")
    d["error"] = _redact(d.get("error") or "")
    if _LAST_CRASH_TAIL and not d["game_running"]:
        d["log_tail"] = _LAST_CRASH_TAIL[-900:]
    return d


def _set_job(**kw) -> None:
    with _JOB_LOCK:
        _JOB.update(kw)


def cancel_job(body: dict | None = None) -> dict:
    with _JOB_LOCK:
        if not _JOB.get("running"):
            return {"ok": True, "cancelled": False, "status": job_status()}
        _JOB["cancel"] = True
    return {"ok": True, "cancelled": True, "status": job_status()}


def start_job(mgr=None, body: dict | None = None) -> dict:
    global _LAST_CRASH_TAIL, _GAME_LAUNCHED_AT, _PROC
    body = body if isinstance(body, dict) else {}
    with _JOB_LOCK:
        if _JOB.get("running"):
            return {"ok": False, "error": "已有同步或启动任务正在进行中，请稍候", "status": dict(_JOB)}
        text = str(body.get("address") or body.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "请填写房主的服务器地址"}
        try:
            resolve_target_input(text)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        launch_after = bool(body.get("launch", True))
        save_friend = bool(body.get("save_friend", True))

        # 原子解绑上一次游戏进程并清空其崩溃残留，防止新任务准备期间 job_status 读到旧退出码/旧日志尾部
        _PROC = None
        _LAST_CRASH_TAIL = ""
        _GAME_LAUNCHED_AT = 0.0
        _DIAG_CACHE.clear()
        _JOB.clear()
        _JOB.update({
            "running": True, "cancel": False, "finished": False, "launched": False, "game_running": False,
            "stage": "connecting", "detail": "正在读取房主整合包名片…", "percent": 1,
            "done_bytes": 0, "total_bytes": 0, "error": "", "summary": "",
            "instance_name": "", "pack_name": "", "server_addr": "", "pid": 0, "exit_code": None,
            "started_at": time.time(), "finished_at": 0.0, "need_account": False, "launch_requested": launch_after,
        })

    t = threading.Thread(target=_run_job_safe, args=(mgr, text, launch_after, save_friend), daemon=True)
    t.start()
    return {"ok": True, "started": True, "status": job_status()}


def _run_job_safe(mgr, text: str, launch_after: bool, save_friend: bool) -> None:
    cancel_check = lambda: bool(_JOB.get("cancel"))
    try:
        _run_job(mgr, text, launch_after, save_friend, cancel_check)
    except client_runtime.CancelledError:
        _set_job(
            running=False, finished=True, stage="cancelled",
            detail="已取消（已下载好的部分会保留，下次可继续）", finished_at=time.time(),
        )
    except Exception as e:
        msg = _redact(str(e) or type(e).__name__)
        need_acc = ("登录游戏账号" in msg or "登录票据" in msg)
        _set_job(
            running=False, finished=True, stage="error", error=msg,
            detail=msg[:160], finished_at=time.time(), need_account=need_acc,
        )


def _run_job(mgr, text: str, launch_after: bool, save_friend: bool, cancel_check) -> None:
    tgt = resolve_target_input(text)
    host, port, address, scheme = tgt["host"], tgt["port"], tgt["address"], tgt["scheme"]
    _set_job(detail="正在从房主拉取整合包名片…", server_addr=address, percent=2)

    raw_m, used_scheme = _fetch_owner_json(host, port, scheme, "/.psl/manifest.json", _MANIFEST_MAX_BYTES, timeout=10)
    m = validate_manifest(raw_m)
    tgt["scheme"] = used_scheme or scheme

    ikey_name = m["instance_name"]
    gr = game_root_path()
    inst_dir = instance_dir_for(ikey_name)
    mods_dir = inst_dir / "mods"
    mods_dir.mkdir(parents=True, exist_ok=True)
    work_dir = gr / "install-cache"
    work_dir.mkdir(parents=True, exist_ok=True)

    # 安全护栏：自管 game_root 绝不能指向房主的真实服务器目录
    if mgr is not None:
        try:
            sd = Path(mgr.server_dir()).resolve()
            if gr == sd or str(gr).lower().startswith(str(sd).lower() + os.sep):
                raise RuntimeError("PSL 客户端目录不能放在服务器目录内")
        except RuntimeError:
            raise
        except Exception:
            pass

    _set_job(
        instance_name=ikey_name, pack_name=m["name"],
        detail=f"已识别「{m['name']}」（Minecraft {m['mc']} · {m['loader']}），开始检查模组…",
        percent=4,
    )

    # 顺带单向加入好友列表（去重由 friends.add_friend 保证），方便以后看在线人数
    if save_friend:
        try:
            friends.add_friend({"text": address, "name": m["name"]})
        except Exception:
            pass

    # ---- 1. 模组同步 ----
    local_by_name = _dir_jar_sha1s(mods_dir)
    local_sha1s = set(local_by_name.values())
    to_fetch = []
    missing_bytes = 0
    for f in m["files"]:
        have = (f["sha1"] in local_sha1s) or (local_by_name.get(f["name"].lower()) == f["sha1"])
        if not have:
            to_fetch.append(f)
            missing_bytes += int(f["size"] or 0)

    total_dl = max(1, missing_bytes)
    done_dl = 0
    failed_mods = []
    owner_served = 0
    for idx, f in enumerate(to_fetch):
        if cancel_check():
            raise client_runtime.CancelledError("已取消下载")
        pct = 5 + int((done_dl / total_dl) * 27)
        mode_lbl = "公网源/镜像" if f["urls"] else "房主直传"
        _set_job(
            stage="mods", percent=min(32, pct),
            detail=f"补齐模组 {idx + 1}/{len(to_fetch)}：{f['title']}（{mode_lbl}）",
            done_bytes=done_dl, total_bytes=missing_bytes,
        )
        ok, got_b, tag = _fetch_one_mod(f, tgt, mods_dir, cancel_check)
        if ok:
            done_dl += int(f["size"] or 0)
            if tag == "owner":
                owner_served += 1
        else:
            failed_mods.append(f"{f['name']}（{tag}）")

    if failed_mods:
        raise RuntimeError(
            f"有 {len(failed_mods)} 个模组未能下载完成：{'、'.join(failed_mods[:3])}"
            + (" 等；请确认房主隧道仍开着，或让房主更新名片后重试" if len(failed_mods) > 3 else "。请确认房主隧道开着后重试（已下好的不用重下）")
        )

    # 清理旧托管模组（仅移入 mods_disabled，不删；朋友自己放的 jar 不动）
    st_all = _load_state()
    prev_rec = (st_all.get("instances", {}).get(ikey_name) or {})
    prev_managed = prev_rec.get("managed_files") or {}
    keep_sha1s = {f["sha1"] for f in m["files"]}
    retired_dir = inst_dir / "mods_disabled" / f"psl-old-{time.strftime('%Y%m%d-%H%M%S')}"
    cur_by_name = _dir_jar_sha1s(mods_dir)
    for old_fname, old_sha1 in prev_managed.items():
        if old_sha1 in keep_sha1s:
            continue
        # 找该旧 sha1 对应的实际文件
        matches = [nm for nm, sh in cur_by_name.items() if sh == old_sha1]
        for nm_low in matches:
            real_p = None
            for cand in mods_dir.glob("*.jar"):
                if cand.name.lower() == nm_low:
                    real_p = cand
                    break
            if real_p and real_p.is_file():
                retired_dir.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.move(str(real_p), str(retired_dir / real_p.name))
                except Exception:
                    pass

    # ---- 2. 游戏核心与加载器 ----
    need_runtime = not _compute_local_match(m, inst_dir)["runtime_ready"]
    # 即便 runtime 已就绪，也校验 vanilla JSON 在缓存中存在
    mc_dir = gr / "versions" / m["mc"]

    _set_job(stage="runtime", percent=36, detail=f"准备 Minecraft {m['mc']} 游戏核心与版本信息…")
    mc_dir.mkdir(parents=True, exist_ok=True)
    vanilla_json = client_runtime.fetch_vanilla_json(m["mc"])
    client_runtime.prepare_vanilla_root(vanilla_json, m["mc"], gr, cancel_check=cancel_check)

    req_java = client_runtime.java_requirement(
        vanilla_json=vanilla_json, mc_version=m["mc"], loader_kind=m["loader_kind"], loader_version=m["loader_version"]
    )
    java_prog_last = [0.0]

    def _java_prog(done_f, total_f, done_b, total_b):
        now_p = time.time()
        if now_p - java_prog_last[0] < 0.25 and done_f < total_f:
            return
        java_prog_last[0] = now_p
        ratio = done_f / max(1, total_f)
        pct = 37 + int(ratio * 7)  # 37~44 区间平滑前进，后接 loader 的 46
        _set_job(
            stage="java", percent=min(44, pct),
            detail=f"正在下载适配的 Java 运行时：{done_f}/{total_f} 个文件（{done_b / 1048576:.0f}/{total_b / 1048576:.0f} MB）…",
        )

    java_path, java_major = client_runtime.ensure_java(
        vanilla_json, m["mc"], m["loader_kind"], m["loader_version"],
        mc_root=gr, use_settings=True,
        log_fn=lambda s: _set_job(stage="java", detail=str(s)[:120]),
        progress_cb=_java_prog, cancel_check=cancel_check,
    )
    _set_job(percent=42, stage="runtime", detail=f"使用 Java {java_major}（{req_java.label}）准备运行环境…")

    if not need_runtime:
        merged = json.loads((inst_dir / f"{ikey_name}.json").read_text(encoding="utf-8"))
        _set_job(percent=58, detail="客户端加载器与运行库已就绪，正在快速校验…")
    else:
        _set_job(percent=46, stage="loader", detail=f"正在安装 {m['loader']} 客户端环境（首次约需几分钟）…")
        loader_json = client_runtime.run_loader_client_install(
            m["loader_kind"], m["loader_version"], m["mc"], gr, work_dir, java_path,
            log_fn=lambda s: _set_job(detail=s[:140]),
            cancel_check=cancel_check,
        )
        merged = client_runtime.ensure_instance_client_json_and_jar(
            gr, inst_dir, ikey_name, vanilla_json, loader_json
        )

    # ---- 3. 运行库与 Natives ----
    lib_info = client_runtime.collect_libraries(merged, gr)

    def _lib_prog(done, total, msg):
        ratio = (done / max(1, total))
        _set_job(stage="libraries", percent=60 + int(ratio * 14), detail=msg[:120])

    _set_job(stage="libraries", percent=60, detail="正在校验游戏运行库…")
    client_runtime.download_library_tasks(lib_info["tasks"], progress_cb=_lib_prog, cancel_check=cancel_check, workers=6)
    log4j_path = client_runtime.prepare_logging_config(vanilla_json, gr)
    natives_dir = client_runtime.extract_natives(lib_info["natives"], inst_dir, ikey_name)

    # ---- 4. 资源文件 ----
    asset_base_pct = [76]

    def _asset_log(s: str):
        # 在 76–92 之间平滑前进
        m2 = re.search(r"(\d+)/(\d+)", s)
        pct = 86
        if m2:
            d0, t0 = int(m2.group(1)), max(1, int(m2.group(2)))
            pct = 76 + int(min(1.0, d0 / t0) * 15)
        _set_job(stage="assets", percent=max(asset_base_pct[0], min(92, pct)), detail=s[:120])

    _set_job(stage="assets", percent=76, detail="正在准备游戏资源文件…")
    client_runtime.ensure_assets(vanilla_json, gr, log_fn=_asset_log, cancel_check=cancel_check, instance_dir=inst_dir)

    # ---- 5. 配置覆盖 ----
    ov = m.get("overrides")
    ov_sha1 = (ov or {}).get("sha1") or ""
    marker_path = inst_dir / ".psl-overrides-sha1"
    applied_ov = marker_path.read_text(encoding="utf-8").strip() if marker_path.is_file() else ""
    if ov and ov_sha1 != applied_ov:
        if cancel_check():
            raise client_runtime.CancelledError("已取消")
        _set_job(stage="config", percent=93, detail="正在应用房主客户端配置（已自动过滤脚本与服务器私密项）…")
        ov_bytes = _download_owner_bytes(
            tgt["host"], tgt["port"], tgt["scheme"], ov_sha1, int(ov.get("size") or 0),
            _OVERRIDES_MAX_BYTES, cancel_check=cancel_check,
        )
        is_first = not bool(prev_rec)
        apply_overrides_zip(ov_bytes, ov_sha1, inst_dir, write_options=is_first)
        _atomic_write_text(marker_path, ov_sha1)

    # ---- 6. 落盘托管状态 ----
    managed_files = {f["name"]: f["sha1"] for f in m["files"]}
    st_all = _load_state()
    st_all.setdefault("instances", {})[ikey_name] = {
        "pack_name": m["name"], "mc": m["mc"],
        "loader_kind": m["loader_kind"], "loader_version": m["loader_version"],
        "loader_display": m["loader"], "instance_dir": str(inst_dir),
        "manifest_id": m["manifest_id"], "overrides_sha1": ov_sha1,
        "managed_files": managed_files, "runtime_complete": True,
        "last_server_addr": address, "updated_at": time.time(),
    }
    _save_state(st_all)

    if not launch_after:
        _set_job(
            running=False, finished=True, stage="done", percent=100,
            detail="整合包已同步完成！下次打开直接点「启动并进服」即可。",
            summary=f"{m['name']} · 模组 {len(m['files'])} 个 · MC {m['mc']}",
            finished_at=time.time(),
        )
        return

    # ---- 7. 拉起游戏并自动进服 ----
    _set_job(stage="launch", percent=95, detail="正在准备登录票据…")
    account = client_runtime.prepare_launch_account(gr)
    tok = account.get("access_token") or ""
    if tok:
        _REDACT_SECRETS.append(tok)
        del _REDACT_SECRETS[:-6]

    classpath = [p for p in lib_info["classpath"] if Path(p).is_file()]
    mem_gb = client_runtime.default_memory_gb()
    cmd, _main = client_runtime.build_launch_command(
        merged, gr, inst_dir, ikey_name, java_path, account,
        classpath, natives_dir, mem_gb=mem_gb, log4j_path=log4j_path, server_target=address,
    )
    client_runtime.write_servers_dat(inst_dir, f"房主 · {m['name']}", address)

    global _PROC, _GAME_LAUNCHED_AT, _LAST_CRASH_TAIL
    proc = client_runtime.launch_game(cmd, inst_dir, java_path, gr, log_fn=lambda s: _set_job(detail=s[:120]))
    with _JOB_LOCK:
        _GAME_LAUNCHED_AT = time.time()
        _LAST_CRASH_TAIL = ""
        _DIAG_CACHE.clear()
        _PROC = proc
        _JOB.update({
            "running": False, "finished": True, "launched": True, "game_running": True,
            "stage": "launched", "percent": 100, "pid": int(proc.pid),
            "detail": f"游戏已启动（账号 {account['name']}），正在自动进入服务器…",
            "summary": f"{m['name']} · {account['name']}",
            "finished_at": time.time(),
        })
