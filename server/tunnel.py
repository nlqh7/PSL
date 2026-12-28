# -*- coding: utf-8 -*-
"""异地联机隧道（frp sidecar 子进程管理）。

设计要点：
- 复用项目预置的上游官方 frpc（tools/frp/frpc.exe，0.61.x，Apache-2.0），无需用户下载任何第三方启动器。
- 默认使用 sakura（樱花穿透）：走官方 SakuraFrp API v4，粘贴一次「访问密钥」即可自动匹配/新建
  本地 MC 端口的 TCP 隧道，并通过 /tunnel/config 拉取上游标准 frpc 配置启动（不依赖定制版 -f 参数）。
- 其它来源保留作高级备选：self（自建 frps）/ openfrp（需指定 OpenFrpc 路径）/ custom（自定义配置）。
- 状态诚实：必须读到 frpc 日志 `start proxy success` 才报「已连接」，不假装在线；
  token 仅存于本地 data/tunnel.json（已被 .gitignore 忽略），API 永不回传明文 token，日志输出前做脱敏。
- 公网安全底线：离线模式(online-mode=false)且未开白名单(white-list=false)时默认拦截，
  只有用户明确点击「开启白名单并继续」（自动备份 server.properties）或明确「确认风险继续」才放行。
"""
import atexit
import base64
import collections
import ctypes
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .config import BASE, _atomic_write_text
from .props import read_props, write_props
from . import sakura_api

CFG_FILE = BASE / "data" / "tunnel.json"
WORK_DIR = BASE / "data" / "frp"
BUNDLED_FRPC = BASE / "tools" / "frp" / "frpc.exe"
CREATE_NO_WINDOW = 0x08000000

_LOCK = threading.RLock()
_MGR = None
_PROC = None
_GEN = 0
_STATE = "off"  # off | starting | running | stopping | error
_MESSAGE = "未开启异地联机"
_LAST_ERR = ""
_STARTED_AT = 0.0
_CFG_CACHE = None
_LOGS = collections.deque(maxlen=100)
_RUNTIME_PUBLIC = ""  # 若从日志解析到远端地址则缓存
_RUNTIME_SECRETS = set()  # 本次生成的 frpc 配置里出现的真实 frp 令牌（如樱花下发的 token），日志中一并脱敏

DEFAULT_CFG = {
    "enabled": False,
    "provider": "sakura",        # 默认樱花穿透 | self | openfrp | custom
    "server_addr": "",           # 自建 frps IP/域名（也可作为公网展示域名）
    "public_host": "",           # 公网展示域名/IP（第三方节点可在此填面板里的域名）
    "server_port": 7000,         # frps 服务端端口（仅 self）
    "remote_port": 25565,        # 公网访问端口（self/custom 显示用）
    "token": "",                 # self frps token 或 sakura token
    "user_token": "",            # OpenFrp UserToken
    "proxy_id": "",              # OpenFrp / Sakura 隧道 ID
    "map_udp": False,            # 额外映射 UDP（语音模组等）
    "udp_port": 24454,           # UDP 本地端口（默认 Simple Voice Chat）
    "udp_remote_port": 0,        # UDP 公网端口（0 则与 remote_port 相同）
    "frpc_path": "",             # 自定义 frpc.exe 路径（可选）
    "config_file": "",           # custom: 已有 frpc.toml/ini 路径
    "extra_args": "",            # custom 或附加命令行参数
    "allow_risky": False,        # 用户明确确认不加白名单直接暴露
    "pack_share_mux": True,      # 单地址协议分流（HTTP 整合包名片/MC 流量共用同一公网地址），默认开启不增界面选项
}

_PROVIDER_NAMES = {
    "self": "自建 frps 线路",
    "openfrp": "OpenFrp 开放联机",
    "sakura": "SakuraFrp 樱花穿透",
    "custom": "自定义 frpc 线路",
}


def init_tunnel(mgr):
    global _MGR
    with _LOCK:
        _MGR = mgr
        atexit.register(_atexit_stop)
    # 若上次明确开启了隧道，后端重启后延迟恢复（不阻塞启动）
    cfg = load_config()
    if cfg.get("enabled") and find_frpc(cfg) and _config_ready(cfg):
        def _auto():
            time.sleep(2.5)
            try:
                start_tunnel({}, force_from_saved=True)
            except Exception:
                pass
        threading.Thread(target=_auto, daemon=True).start()


def find_frpc(cfg=None):
    cfg = cfg if cfg is not None else load_config()
    custom = str(cfg.get("frpc_path") or "").strip()
    for p in [custom, str(BUNDLED_FRPC), shutil.which("frpc") or ""]:
        if p and Path(p).is_file():
            low = Path(p).name.lower()
            if p == custom or low.startswith("frpc") or low.startswith("openfrpc"):
                return str(Path(p).resolve())
    return ""


# 上游官方 fatedier/frp v0.61.1（Apache-2.0）Windows amd64 固定版本与固定 SHA256（防供应链篡改）
FRP_VERSION = "0.61.1"
FRP_ZIP_URL = f"https://github.com/fatedier/frp/releases/download/v{FRP_VERSION}/frp_{FRP_VERSION}_windows_amd64.zip"
FRP_ZIP_SHA256 = "e0094cd0baf03d5ff9ce9739199406871ad8788cf51e766f00ad3a9e7a836f3a"
FRP_EXE_SHA256 = "d9a8cf8bc61bd5c8d57a2a4801316a18291f76d45dc5fd8aaf425bd91b57159d"
_FRPC_DL_LOCK = threading.Lock()


class _FrpRedirectHandler:
    def __new__(cls):
        import urllib.request
        from urllib.parse import urlsplit

        class H(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                u = urlsplit(newurl)
                host = (u.hostname or "").lower()
                ok_host = host == "github.com" or host.endswith(".githubusercontent.com")
                if u.scheme.lower() != "https" or u.username or u.password or not ok_host:
                    raise ValueError(f"frpc 下载拒绝跳转到非官方域：{u.hostname}")
                return super().redirect_request(req, fp, code, msg, headers, newurl)
        return H()


def _download_frp_zip_bytes(opener=None):
    import hashlib
    import urllib.request
    if opener is None:
        rh = _FrpRedirectHandler()
        # 国内访问 GitHub 直连与系统代理双试（跳转校验器两种都带上）
        op_direct = urllib.request.build_opener(rh, urllib.request.ProxyHandler({}))
        op_proxy = urllib.request.build_opener(_FrpRedirectHandler())
        opener = (op_direct, op_proxy)
    max_zip = 40 * 1024 * 1024
    openers = opener if isinstance(opener, (list, tuple)) else (opener,)
    last_err = None
    raw = None
    for op in openers:
        try:
            req = urllib.request.Request(FRP_ZIP_URL, headers={"User-Agent": "PSL-MCServerClient"})
            chunks, total = [], 0
            with op.open(req, timeout=60) as resp:
                while True:
                    b = resp.read(256 * 1024)
                    if not b:
                        break
                    total += len(b)
                    if total > max_zip:
                        raise ValueError("frpc 压缩包超过体积上限")
                    chunks.append(b)
            raw = b"".join(chunks)
            break
        except ValueError:
            raise
        except Exception as e:
            last_err = e
    if raw is None:
        raise ValueError(f"下载失败：{last_err}")
    if hashlib.sha256(raw).hexdigest() != FRP_ZIP_SHA256:
        raise ValueError("frpc 官方压缩包 SHA256 校验失败，已拒绝使用")
    return raw


def ensure_bundled_frpc(opener=None):
    """确保项目内置的 tools/frp/frpc.exe 存在；源码克隆未带二进制时按需从官方 frp release 补齐并强校验 SHA256。"""
    import hashlib
    import io
    import zipfile
    p = BUNDLED_FRPC
    try:
        if p.is_file() and p.stat().st_size > 0:
            return str(p.resolve())
    except Exception:
        pass
    with _FRPC_DL_LOCK:
        try:
            if p.is_file() and p.stat().st_size > 0:
                return str(p.resolve())
        except Exception:
            pass
        if os.environ.get("MCSC_NO_FRPC_DOWNLOAD") == "1":
            raise ValueError("未找到 tools/frp/frpc.exe，且已通过环境变量 MCSC_NO_FRPC_DOWNLOAD 禁用自动下载。")
        try:
            raw = _download_frp_zip_bytes(opener=opener)
            exe_data = None
            lic_data = None
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                for info in zf.infolist():
                    pure = info.filename.replace("\\", "/")
                    if pure.startswith("/") or ".." in pure.split("/"):
                        continue
                    if pure.endswith("/frpc.exe") and info.file_size > 0:
                        if info.file_size > 40 * 1024 * 1024:
                            raise ValueError("frpc.exe 解压声明体积异常")
                        with zf.open(info) as src:
                            exe_data = src.read(40 * 1024 * 1024 + 1)
                    elif pure.endswith("/LICENSE") and info.file_size < 1024 * 1024:
                        with zf.open(info) as src:
                            lic_data = src.read(1024 * 1024)
            if not exe_data or len(exe_data) > 40 * 1024 * 1024:
                raise ValueError("官方压缩包内未找到有效 frpc.exe")
            if hashlib.sha256(exe_data).hexdigest() != FRP_EXE_SHA256:
                raise ValueError("frpc.exe SHA256 与官方固定哈希不一致，已拒绝使用")
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f"{p.name}.tmp-{os.getpid()}-{threading.get_ident()}")
            try:
                with open(tmp, "wb") as f:
                    f.write(exe_data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(str(tmp), str(p))
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
            lic_path = p.parent / "LICENSE-frp.txt"
            if lic_data and not lic_path.exists():
                try:
                    lic_path.write_bytes(lic_data)
                except Exception:
                    pass
            return str(p.resolve())
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(
                f"自动下载官方 frpc 失败：{e}。可手动从 https://github.com/fatedier/frp/releases/tag/v{FRP_VERSION} "
                f"下载 frp_{FRP_VERSION}_windows_amd64.zip，解压 frpc.exe 到 tools/frp/ 目录后重试。"
            )


# ---- 访问密钥落盘安全：Windows DPAPI（绑定当前 Windows 用户）加密 + 文件 ACL 收窄，绝不写明文 ----
_DPAPI_PREFIX = "dpapi:v1:"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi_protect(raw_bytes):
    if os.name != "nt" or not raw_bytes:
        return b""
    in_buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
    in_blob = _DataBlob(len(raw_bytes), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DataBlob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)):
        return b""
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(enc_bytes):
    if os.name != "nt" or not enc_bytes:
        return b""
    in_buf = ctypes.create_string_buffer(enc_bytes, len(enc_bytes))
    in_blob = _DataBlob(len(enc_bytes), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)):
        return b""
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def _encode_secret(plain):
    s = str(plain or "")
    if not s:
        return ""
    raw = _dpapi_protect(s.encode("utf-8"))
    if raw:
        return _DPAPI_PREFIX + base64.b64encode(raw).decode("ascii")
    # 加密不可用时不回退写明文（宁可下次启动让用户重输，也不把密钥裸写磁盘）
    return ""


def _decode_secret(val):
    s = str(val or "")
    if not s.startswith(_DPAPI_PREFIX):
        return s
    try:
        raw = base64.b64decode(s[len(_DPAPI_PREFIX):].encode("ascii"), validate=True)
        return _dpapi_unprotect(raw).decode("utf-8", errors="strict")
    except Exception:
        return ""


def _persist_config(cfg):
    """统一落盘入口：token / user_token 只以 DPAPI 密文写入，并收窄文件 ACL 到当前用户。"""
    out = {k: cfg.get(k) for k in DEFAULT_CFG if k not in ("token", "user_token")}
    out["token_enc"] = _encode_secret(cfg.get("token"))
    out["user_token_enc"] = _encode_secret(cfg.get("user_token"))
    CFG_FILE.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(CFG_FILE, json.dumps(out, ensure_ascii=False, indent=2))
    _harden_acl(CFG_FILE)


def load_config():
    global _CFG_CACHE
    with _LOCK:
        if _CFG_CACHE is not None:
            return dict(_CFG_CACHE)
        d = dict(DEFAULT_CFG)
        migrated = False
        try:
            if CFG_FILE.exists():
                raw = json.loads(CFG_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k in DEFAULT_CFG:
                        if k in ("token", "user_token"):
                            continue
                        if k in raw:
                            d[k] = raw[k]
                    for k in ("token", "user_token"):
                        if raw.get(k + "_enc"):
                            d[k] = _decode_secret(raw[k + "_enc"])
                        elif k in raw:
                            d[k] = str(raw[k] or "")
                            migrated = True  # 旧版含明文键（即使空串）也立即重写为加密格式
                    # 旧版默认是 self 且从未填过服务器地址、未开启：自动切到默认樱花穿透，减少小白选项困惑
                    if d.get("provider") == "self" and not str(d.get("server_addr") or "").strip() and not d.get("enabled"):
                        d["provider"] = "sakura"
                        migrated = True
        except Exception:
            pass
        _CFG_CACHE = dict(d)
        if migrated:
            try:
                _persist_config(d)
            except Exception:
                pass
        return d


def _public_cfg(cfg):
    """给前端的安全视图：不返回 token/user_token 明文，只告知是否已保存。"""
    return {
        "enabled": bool(cfg.get("enabled")),
        "provider": cfg.get("provider") if cfg.get("provider") in _PROVIDER_NAMES else "sakura",
        "provider_label": _PROVIDER_NAMES.get(cfg.get("provider"), "SakuraFrp 樱花穿透"),
        "server_addr": cfg.get("server_addr") or "",
        "public_host": cfg.get("public_host") or "",
        "server_port": int(cfg.get("server_port") or 7000),
        "remote_port": int(cfg.get("remote_port") or 25565),
        "proxy_id": cfg.get("proxy_id") or "",
        "map_udp": bool(cfg.get("map_udp")),
        "udp_port": int(cfg.get("udp_port") or 24454),
        "udp_remote_port": int(cfg.get("udp_remote_port") or 0),
        "frpc_path": cfg.get("frpc_path") or "",
        "config_file": cfg.get("config_file") or "",
        "extra_args": cfg.get("extra_args") or "",
        "has_token": bool(str(cfg.get("token") or "").strip()),
        "has_user_token": bool(str(cfg.get("user_token") or "").strip()),
        "allow_risky": bool(cfg.get("allow_risky")),
    }


def _collect_config_secrets(text):
    """从拉取到的 frpc 配置文本里收集真正的 frp 鉴权 token（与网页访问密钥不同），加入日志脱敏集合。"""
    for m in re.finditer(r'(?im)^\s*([\w.\-]*(?:token|password|secret)[\w.\-]*)\s*=\s*["\']?([^"\'\r\n#]+)', str(text or "")):
        v = m.group(2).strip()
        if len(v) >= 3 and v.lower() not in ("true", "false"):
            _RUNTIME_SECRETS.add(v)


def _redact(text, cfg=None):
    s = str(text or "")
    cfg = cfg or load_config()
    secrets = []
    for key in ("token", "user_token"):
        v = str(cfg.get(key) or "").strip()
        if v:
            secrets.append(v)
    for v in list(_RUNTIME_SECRETS):
        if v and len(v) >= 3:
            secrets.append(v)
    # 长串先替换，避免短子串把长密钥拆碎后露出尾巴
    for v in sorted(set(secrets), key=len, reverse=True):
        if len(v) >= 3:
            s = s.replace(v, "***")
    # 脱敏命令行常见写法、配置文件 token 行、URL 查询参数与 Bearer 头
    s = re.sub(r"(-(?:f|u|token)\s+)[^\s]+", r"\1***", s)
    s = re.sub(r'(?im)(token\s*=\s*["\']?)[^\s"\']+(["\']?)', r"\1***\2", s)
    s = re.sub(r"(?i)([?&](?:access_token|user_token|token|key)=)[^&\s]+", r"\1***", s)
    s = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._-]+", r"\1***", s)
    return s[:600]


def _clean_error(raw, cfg=None):
    safe = _redact(raw, cfg)
    s = safe.lower()
    if "token" in s and ("incorrect" in s or "invalid" in s or "auth" in s or "wrong" in s):
        return "令牌（Token）验证未通过，请核对接入令牌是否填对"
    if "authentication failed" in s or "auth" in s and "fail" in s:
        return "身份验证失败：令牌或用户凭证不正确"
    if "proxy id" in s and ("not" in s or "exist" in s):
        return "隧道 ID 不存在，请到穿透平台面板核对 PROXY_ID"
    if "already exists" in s or "in use" in s or "bind" in s and "fail" in s:
        return "公网远程端口被占用：该端口在服务器上已被其它隧道使用，请更换远程端口"
    if "timeout" in s or "timed out" in s or "i/o timeout" in s:
        return "连接穿透服务器超时：请检查网络/代理或更换可用节点"
    if "no such host" in s or "name or service not known" in s:
        return "穿透服务器域名解析失败：请核对服务器地址或节点域名"
    if "connection refused" in s:
        return "连接被服务器拒绝：请核对 frps 端口是否正确、服务器防火墙是否放行"
    if "session shutdown" in s or "login to the server failed" in s or "login to server failed" in s:
        return "未能登录到穿透服务器：请确认服务器上的 frps 已启动、端口与令牌一致"
    return (safe or "隧道未连接成功")[:160]


def _toml_str(s):
    s = str(s).replace("\\", "\\\\").replace('"', '\\"')
    # 转义换行与控制字符，防止字段中塞入换行伪造第二个 [[proxies]] 配置块（TOML 注入）
    s = s.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    return '"' + s + '"'


def _write_toml(cfg, local_port, mux_port=None):
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    path = WORK_DIR / f"tunnel-{os.getpid()}.toml"
    tcp_local = int(mux_port or local_port)
    lines = [
        f"serverAddr = {_toml_str(cfg['server_addr'])}",
        f"serverPort = {int(cfg.get('server_port') or 7000)}",
        'log.to = "console"',
        'log.level = "info"',
    ]
    tok = str(cfg.get("token") or "").strip()
    if tok:
        lines += ['auth.method = "token"', f"auth.token = {_toml_str(tok)}"]
    lines += [
        "",
        "[[proxies]]",
        f"name = {_toml_str('mc-java-' + str(local_port))}",
        'type = "tcp"',
        'localIP = "127.0.0.1"',
        f"localPort = {tcp_local}",
        f"remotePort = {int(cfg.get('remote_port') or local_port)}",
    ]
    if cfg.get("map_udp"):
        u_local = int(cfg.get("udp_port") or 24454)
        u_remote = int(cfg.get("udp_remote_port") or cfg.get("remote_port") or local_port)
        lines += [
            "",
            "[[proxies]]",
            f"name = {_toml_str('mc-udp-' + str(u_local))}",
            'type = "udp"',
            'localIP = "127.0.0.1"',
            f"localPort = {u_local}",
            f"remotePort = {u_remote}",
        ]
    _atomic_write_text(path, "\n".join(lines) + "\n")
    _harden_acl(path)
    return str(path)


def _harden_acl(path):
    # 尽量把临时配置文件权限收窄到当前用户（失败不阻塞）
    try:
        user = os.environ.get("USERNAME") or ""
        if user:
            subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=4, creationflags=CREATE_NO_WINDOW)
    except Exception:
        pass


def _remove_toml():
    for suffix in (".toml", ".ini"):
        try:
            p = WORK_DIR / f"tunnel-{os.getpid()}{suffix}"
            if p.exists():
                p.unlink()
        except Exception:
            pass


_FRPC_VER_CACHE = {}


def _frpc_version(frpc):
    if frpc not in _FRPC_VER_CACHE:
        ver = "0.61.1"
        try:
            r = subprocess.run([frpc, "-v"], capture_output=True, text=True, timeout=5, creationflags=CREATE_NO_WINDOW)
            v = (r.stdout or r.stderr or "").strip().splitlines()[0].strip()
            if re.match(r"^\d+\.\d+\.\d+", v):
                ver = v
        except Exception:
            pass
        _FRPC_VER_CACHE[frpc] = ver
    return _FRPC_VER_CACHE[frpc]


def _prepare_sakura_command(cfg, frpc, local_port, mux_port=None):
    """调用樱花官方 API 解析/新建隧道并拉取适配本机 frpc 的配置文件，用内置标准 frpc 启动。

    注意：云端隧道匹配仍按真实 MC 端口 local_port；仅本地落盘配置里的 TCP localPort 改指 mux 端口。
    """
    global _RUNTIME_PUBLIC
    tok = str(cfg.get("token") or "").strip()
    if not tok:
        raise ValueError("请先粘贴樱花「访问密钥」（在 natfrp.com 用户信息页一键复制，粘贴一次即可）")
    ver = _frpc_version(frpc)
    res = sakura_api.resolve_and_prepare(
        tok, local_port,
        preferred_id=str(cfg.get("proxy_id") or "").strip(),
        auto_create=True,
        frpc_version=ver,
    )
    text = res["config_text"]
    if mux_port:
        from .pack_mux import rewrite_local_port_for_mux
        text = rewrite_local_port_for_mux(text, int(mux_port))
    # 判断配置格式：toml 含 serverAddr = "..."，ini 含 [common] 与 server_addr =
    is_ini = ("[common]" in text) or (re.search(r"(?m)^\s*server_addr\s*=", text) and "serverAddr" not in text)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    path = WORK_DIR / f"tunnel-{os.getpid()}.{'ini' if is_ini else 'toml'}"
    _atomic_write_text(path, text if text.endswith("\n") else text + "\n")
    _harden_acl(path)
    _collect_config_secrets(text)
    if res.get("public_address"):
        _RUNTIME_PUBLIC = res["public_address"]

    # 记录解析到的隧道 ID，保证下次开启与这次一致（朋友拿到的公网地址不变）
    cfg["proxy_id"] = str(res["tunnel_id"])
    cfg["provider"] = "sakura"
    _CFG_CACHE.update(cfg)
    try:
        _persist_config(cfg)
    except Exception:
        pass
    return [frpc, "-c", str(path)]


def sakura_tunnels_list(body):
    """前端读取账号信息 + 已有隧道列表（不返回明文 token；body.token 为空时自动用已保存的加密密钥）。"""
    body = body if isinstance(body, dict) else {}
    cfg = load_config()
    token = str(body.get("token") or "").strip() or str(cfg.get("token") or "").strip()
    try:
        res = sakura_api.list_account_tunnels(token, _local_mc_port(_MGR))
        return {**res, "proxy_id": str(cfg.get("proxy_id") or "")}
    except sakura_api.SakuraApiError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": f"读取樱花隧道列表失败：{str(e)[:120]}"}


def sakura_login(body):
    """对齐樱花官方启动器「访问密钥 + 登录」：先调官方 API 验证密钥并拉取隧道，验证通过才 DPAPI 落盘。"""
    body = body if isinstance(body, dict) else {}
    cfg = load_config()
    token = str(body.get("token") or "").strip() or str(cfg.get("token") or "").strip()
    if not token:
        return {"ok": False, "error": "请先粘贴樱花「访问密钥」再点登录"}
    try:
        res = sakura_api.list_account_tunnels(token, _local_mc_port(_MGR))
    except sakura_api.SakuraApiError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": f"登录樱花失败：{str(e)[:120]}"}

    tuns = [t for t in (res.get("tunnels") or []) if t.get("type") == "tcp"]
    cur_pid = str(cfg.get("proxy_id") or "").strip()
    pid = cur_pid if cur_pid and any(str(t.get("id")) == cur_pid for t in tuns) else ""
    if not pid and tuns:
        ranked = sorted(
            tuns,
            key=lambda t: (
                0 if (t.get("matches_port") and not t.get("online"))
                else 1 if t.get("matches_port")
                else 2 if not t.get("online")
                else 3,
                str(t.get("name") or ""),
            ),
        )
        pid = str(ranked[0].get("id") or "")

    sr = save_config({"provider": "sakura", "token": token, "proxy_id": pid})
    if not sr.get("ok"):
        return sr
    return {**res, "proxy_id": pid, "saved": True, "provider": "sakura"}


def sakura_create_tunnel(body):
    """软件内直接新建 MC 专用 TCP 隧道（默认自动挑内地可用节点，也可指定 node_id），建好后记为当前选中隧道。"""
    body = body if isinstance(body, dict) else {}
    cfg = load_config()
    token = str(body.get("token") or "").strip() or str(cfg.get("token") or "").strip()
    if not token:
        return {"ok": False, "error": "请先登录樱花账号再新建隧道"}
    try:
        local_port = int(body.get("local_port") or _local_mc_port(_MGR))
        node_id = int(body.get("node_id") or 0)
    except Exception:
        return {"ok": False, "error": "端口或节点参数不正确"}
    name = str(body.get("name") or "").strip()[:40]

    try:
        res = sakura_api.create_tcp_tunnel(token, local_port, node_id=node_id, name=name)
    except sakura_api.SakuraApiError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": f"创建隧道失败：{str(e)[:120]}"}

    tid = str(res.get("tunnel_id") or "")
    save_config({"provider": "sakura", "proxy_id": tid})
    out = dict(res)
    out["proxy_id"] = tid
    lr = sakura_tunnels_list({})
    if lr.get("ok"):
        out["tunnels"] = lr.get("tunnels")
        out["account"] = lr.get("account")
        out["creatable_nodes"] = lr.get("creatable_nodes")
    return out


def _config_ready(cfg):
    p = cfg.get("provider") or "self"
    if p == "custom":
        return bool(str(cfg.get("config_file") or "").strip() or str(cfg.get("extra_args") or "").strip())
    if p == "openfrp":
        return bool(str(cfg.get("user_token") or "").strip() and str(cfg.get("proxy_id") or "").strip())
    if p == "sakura":
        # 只需要访问密钥即可；隧道 ID 由后端自动匹配/新建并落盘
        return bool(str(cfg.get("token") or "").strip())
    return bool(str(cfg.get("server_addr") or "").strip())


def _build_command(cfg, local_port, mux_port=None):
    frpc = find_frpc(cfg)
    if not frpc:
        try:
            frpc = ensure_bundled_frpc()
        except ValueError as e:
            raise ValueError(f"未找到穿透核心 frpc.exe：{e}")
    if not frpc:
        raise ValueError("未找到穿透核心 frpc.exe（请确认 tools/frp/frpc.exe 存在或在设置里指定路径）")
    provider = cfg.get("provider") or "self"
    if provider == "custom":
        if str(cfg.get("config_file") or "").strip():
            cf = Path(str(cfg["config_file"]).strip().strip('"'))
            if not cf.is_file():
                raise ValueError(f"自定义 frpc 配置文件不存在：{cf}")
            return [frpc, "-c", str(cf)]
        import shlex
        args = [frpc]
        if str(cfg.get("extra_args") or "").strip():
            args += shlex.split(str(cfg["extra_args"]), posix=False)
        if len(args) == 1:
            raise ValueError("自定义模式下请填写 frpc 配置文件路径或启动参数")
        return args

    if provider == "openfrp":
        ut = str(cfg.get("user_token") or "").strip()
        pid = str(cfg.get("proxy_id") or "").strip()
        if not ut or not pid:
            raise ValueError("请填写 OpenFrp 的 UserToken 和隧道 ID（PROXY_ID）")
        # -u/-p 是 OpenFrp 定制版 OpenFrpc 的参数；内置上游官方 frpc 只支持配置文件启动
        if str(cfg.get("frpc_path") or "").strip():
            return [frpc, "-u", ut, "-p", pid]
        raise ValueError("内置的是上游标准 frpc，不支持 OpenFrp 的 -u 快捷参数。建议直接用默认「樱花穿透」（全自动配置、无需另装），或在此指定 OpenFrpc.exe 路径。")

    if provider == "sakura":
        return _prepare_sakura_command(cfg, frpc, local_port, mux_port=mux_port)

    # self 自建 frps
    addr = str(cfg.get("server_addr") or "").strip()
    if not addr:
        raise ValueError("请填写你的云服务器地址（frps 公网 IP 或域名），并先在服务器上运行 frps")
    port = int(cfg.get("remote_port") or local_port or 25565)
    if port < 1 or port > 65535:
        raise ValueError("公网远程端口必须在 1–65535 之间")
    toml_path = _write_toml(cfg, local_port, mux_port=mux_port)
    return [frpc, "-c", toml_path]


def _local_mc_port(mgr):
    try:
        if mgr is not None:
            props = read_props(mgr.server_dir())
            p = int(props.get("server-port") or 0)
            if 1 <= p <= 65535:
                return p
    except Exception:
        pass
    return 25565


def save_config(body):
    global _CFG_CACHE
    body = body if isinstance(body, dict) else {}
    with _LOCK:
        cfg = load_config()
        incoming = body.get("config") if isinstance(body.get("config"), dict) else body
        provider = incoming.get("provider", cfg.get("provider"))
        if provider not in _PROVIDER_NAMES:
            return {"ok": False, "error": "未知的线路类型"}
        cfg["provider"] = provider
        for k in ("server_addr", "public_host", "proxy_id", "frpc_path", "config_file", "extra_args"):
            if k in incoming and incoming[k] is not None:
                cfg[k] = re.sub(r"[\r\n\x00-\x1f]", "", str(incoming[k])).strip()[:200]
        for k in ("server_port", "remote_port", "udp_port", "udp_remote_port"):
            if k in incoming and incoming[k] not in (None, ""):
                try:
                    v = int(incoming[k])
                    if v < 0 or v > 65535:
                        raise ValueError
                    cfg[k] = v
                except Exception:
                    return {"ok": False, "error": "端口号必须是 1–65535 的数字"}
        for k in ("map_udp", "allow_risky"):
            if k in incoming:
                cfg[k] = bool(incoming[k])
        # token 字段：空字符串表示「不修改已保存值」；显式传 clear_token=true 才清空
        for k in ("token", "user_token"):
            v = incoming.get(k)
            if v is not None and str(v).strip():
                cfg[k] = re.sub(r"[\r\n\x00-\x1f\s]", "", str(v))[:200]
            elif incoming.get("clear_" + k):
                cfg[k] = ""
        try:
            _persist_config(cfg)
        except Exception as e:
            return {"ok": False, "error": f"保存线路设置失败：{e}"}
        _CFG_CACHE = dict(cfg)
    return {"ok": True, "config": _public_cfg(cfg)}


def status():
    with _LOCK:
        cfg = load_config()
        st = _STATE
        pub = _public_address_locked(cfg)
        return {
            "ok": True,
            "state": st,
            "message": _MESSAGE,
            "error": _LAST_ERR if st == "error" else "",
            "public_address": pub if st == "running" else "",
            "provider_label": _PROVIDER_NAMES.get(cfg.get("provider"), "自建 frps 线路"),
            "has_frpc": bool(find_frpc(cfg)),
            "mc_running": bool(_MGR and _MGR.is_running()),
            "config": _public_cfg(cfg),
            "security": _security_snapshot_locked(),
            "recent_log": list(_LOGS)[-12:] if st in ("error", "starting") else [],
        }


def _security_snapshot_locked():
    info = {"local_port": 25565, "online_mode": True, "white_list": False,
            "outbound_only": True, "only_game_tcp": True}
    try:
        info["local_port"] = _local_mc_port(_MGR)
        if _MGR is not None:
            pr = read_props(_MGR.server_dir())
            info["online_mode"] = str(pr.get("online-mode", "true")).lower() != "false"
            info["white_list"] = str(pr.get("white-list", "false")).lower() == "true"
    except Exception:
        pass
    return info


def _public_address_locked(cfg):
    global _RUNTIME_PUBLIC
    provider = cfg.get("provider") or "self"
    rport = int(cfg.get("remote_port") or 0)
    host = str(cfg.get("public_host") or "").strip() or str(cfg.get("server_addr") or "").strip()
    if _RUNTIME_PUBLIC and provider != "self":
        return _RUNTIME_PUBLIC
    if host and rport > 0:
        if ":" in host and host.startswith("["):
            return f"{host}:{rport}"
        return f"{host}:{rport}"
    if provider == "custom" and _RUNTIME_PUBLIC:
        return _RUNTIME_PUBLIC
    return ""


def start_tunnel(body, force_from_saved=False):
    global _PROC, _GEN, _STATE, _MESSAGE, _LAST_ERR, _STARTED_AT, _RUNTIME_PUBLIC
    body = body if isinstance(body, dict) else {}
    with _LOCK:
        if body.get("config"):
            sr = save_config({"config": body["config"]})
            if not sr.get("ok"):
                return sr
        cfg = load_config()

        # 若已在运行/连接中，直接返回现状（幂等，不重复拉进程）
        if _PROC is not None and _PROC.poll() is None and _STATE in ("starting", "running"):
            return {"ok": True, "status": status(), "already": True}

        if not find_frpc(cfg):
            return {"ok": False, "error": "未找到穿透核心 frpc.exe"}

        # 公网暴露安全底线检查
        offline_no_wl = False
        try:
            if _MGR is not None:
                pr = read_props(_MGR.server_dir())
                offline = str(pr.get("online-mode", "true")).lower() != "true"
                wl = str(pr.get("white-list", "false")).lower() == "true"
                offline_no_wl = offline and not wl
        except Exception:
            offline_no_wl = False

        allow_risky = bool(body.get("allow_risky")) or (force_from_saved and cfg.get("allow_risky"))
        auto_wl = bool(body.get("auto_whitelist"))
        if offline_no_wl and not allow_risky and not auto_wl:
            return {
                "ok": False,
                "need_safety": True,
                "error": "当前服务器为离线模式且未开白名单，直接暴露公网会被陌生人扫端口闯入。",
            }

        safety_warning = ""
        if offline_no_wl and auto_wl and _MGR is not None:
            try:
                sdir = Path(_MGR.server_dir())
                props_path = sdir / "server.properties"
                if props_path.exists():
                    stamp = time.strftime("%Y%m%d-%H%M%S")
                    shutil.copy2(str(props_path), str(sdir / f"server.properties.bak-tunnel-{stamp}"))
                write_props(sdir, {"white-list": "true"})
                if _MGR.is_running():
                    try:
                        _MGR.command("whitelist reload")
                    except Exception:
                        pass
                    safety_warning = "已开启白名单并热重载；朋友名字可在「玩家」页加入白名单。"
            except Exception as e:
                return {"ok": False, "error": f"开启白名单失败，未启动公网隧道：{e}"}

        _RUNTIME_PUBLIC = ""
        _RUNTIME_SECRETS.clear()
        _LOGS.clear()
        local_port = _local_mc_port(_MGR)
        mux_port = None
        if cfg.get("pack_share_mux", True) and (cfg.get("provider") in ("sakura", "self")):
            try:
                from . import pack_mux as _pmx, pack_share as _psh
                mux_port = int(_pmx.ensure_mux(local_port, _MGR).port)
                _psh.prewarm(_MGR)
            except Exception:
                mux_port = None  # mux 异常时降级为纯游戏透传，绝不拖垮隧道开启
        try:
            cmd = _build_command(cfg, local_port, mux_port=mux_port)
        except Exception as e:
            # 参数校验类错误只返回给界面提示，不把整张卡片染成红色故障态，也不影响下次开机自启判断
            if _STATE not in ("running", "starting"):
                _STATE, _MESSAGE, _LAST_ERR = "off", "线路参数待完善", ""
            return {"ok": False, "error": str(e)}

        _GEN += 1
        gen = _GEN
        _STATE = "starting"
        _MESSAGE = "正在连接穿透线路…"
        _LAST_ERR = ""
        _STARTED_AT = time.time()
        cfg["enabled"] = True
        _CFG_CACHE.update(cfg)
        try:
            _persist_config(cfg)
        except Exception:
            pass

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=str(WORK_DIR if WORK_DIR.exists() else BASE),
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as e:
            _STATE, _MESSAGE, _LAST_ERR = "error", "启动隧道失败", _clean_error(str(e), cfg)
            cfg["enabled"] = False
            _remove_toml()
            try:
                _persist_config(cfg)
            except Exception:
                pass
            return {"ok": False, "error": f"无法启动 frpc 进程：{_redact(str(e), cfg)}"}

        _PROC = proc
        threading.Thread(target=_pump, args=(proc, gen), daemon=True).start()
        threading.Thread(target=_watch, args=(proc, gen), daemon=True).start()
        threading.Thread(target=_start_guard, args=(proc, gen), daemon=True).start()
        res = {"ok": True, "status": status()}
        if safety_warning:
            res["safety_warning"] = safety_warning
        return res


def _pump(proc, gen):
    global _STATE, _MESSAGE, _LAST_ERR, _RUNTIME_PUBLIC
    cfg = load_config()
    try:
        for raw in iter(proc.stdout.readline, b""):
            if not raw:
                break
            try:
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            except Exception:
                line = str(raw)
            clean = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", _redact(line, cfg))
            with _LOCK:
                if gen != _GEN:
                    continue
                _LOGS.append(clean)
                low = clean.lower()
                # 捕获日志里的远端地址（若第三方节点直接打印）
                if provider_is_third_party(cfg.get("provider")) and not _RUNTIME_PUBLIC:
                    m = re.search(r"((?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}|(?:\d{1,3}\.){3}\d{1,3}):(\d{2,5})", clean)
                    if m and ("remote" in low or "connect" in low or "success" in low or "地址" in clean):
                        host, rp = m.group(1), int(m.group(2))
                        if 1024 <= rp <= 65535 and host.lower() not in ("127.0.0.1", "localhost") and not host.startswith("0.0.0.0"):
                            _RUNTIME_PUBLIC = f"{host}:{rp}"
                if "start proxy success" in low or "proxy success" in low:
                    _STATE = "running"
                    _MESSAGE = "异地联机隧道已连接"
                    _LAST_ERR = ""
                elif any(k in low for k in ("login to server failed", "login to the server failed", "auth failed", "authentication failed")):
                    # 鉴权类硬错误立即停掉子进程，避免 frpc 拿错令牌无限重试并残留临时配置
                    _STATE = "error"
                    _LAST_ERR = _clean_error(clean, cfg)
                    _MESSAGE = "隧道连接未成功：" + _LAST_ERR
                    cfg["enabled"] = False
                    try:
                        _persist_config(cfg)
                    except Exception:
                        pass
                    try:
                        proc.terminate()
                    except Exception:
                        pass
    except Exception:
        pass


def provider_is_third_party(p):
    return p in ("openfrp", "sakura", "custom")


def _watch(proc, gen):
    global _STATE, _MESSAGE, _LAST_ERR, _PROC
    try:
        code = proc.wait()
    except Exception:
        code = -1
    with _LOCK:
        if gen != _GEN:
            return
        if _STATE == "error":
            # 已写入明确友好错误（如鉴权失败），保留原因不被退出码覆盖
            pass
        elif _STATE != "stopping":
            _STATE = "error" if code != 0 else "off"
            if code != 0:
                hint = ""
                for ln in reversed(list(_LOGS)):
                    if any(k in ln.lower() for k in ("error", "fail", "refused", "timeout", "auth", "token")):
                        hint = ln
                        break
                _LAST_ERR = _clean_error(hint) if hint else f"隧道进程意外退出（代码 {code}）"
                _MESSAGE = "隧道已断开：" + _LAST_ERR
            else:
                _MESSAGE = "异地联机已关闭"
        if _PROC is proc:
            _PROC = None
        _remove_toml()


def _start_guard(proc, gen):
    time.sleep(25)
    with _LOCK:
        if gen != _GEN or proc.poll() is not None:
            return
        if _STATE == "starting":
            _STATE = "error"
            _LAST_ERR = _LAST_ERR or "25 秒内未完成连接，请检查访问密钥与网络或更换线路（也可点「查看日志」看底层输出）"
            _MESSAGE = "隧道连接超时：" + _LAST_ERR
            cfg = load_config()
            cfg["enabled"] = False
            try:
                _persist_config(cfg)
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass


def _atexit_stop():
    try:
        stop_tunnel()
    except Exception:
        pass


def stop_tunnel():
    global _PROC, _STATE, _MESSAGE, _LAST_ERR, _GEN
    with _LOCK:
        _GEN += 1  # 使旧 reader/watch 线程失效
        proc = _PROC
        _PROC = None
        _STATE = "stopping" if (proc and proc.poll() is None) else "off"
        cfg = load_config()
        cfg["enabled"] = False
        _CFG_CACHE.update(cfg)
        try:
            _persist_config(cfg)
        except Exception:
            pass
    if proc and proc.poll() is None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except Exception:
                proc.kill()
        except Exception:
            pass
    _remove_toml()
    try:
        from . import pack_mux as _pmx
        _pmx.stop_mux()
    except Exception:
        pass
    with _LOCK:
        _STATE = "off"
        _MESSAGE = "异地联机已关闭"
        _LAST_ERR = ""
        _RUNTIME_PUBLIC = ""
        _RUNTIME_SECRETS.clear()
    return {"ok": True, "status": status()}


def _firewall_add_argv(port):
    # 规则仅限本地子网（LocalSubnet）：防公网/陌生热点直接扫入本机 MC 端口；参数列表传递避免带空格规则名被 split 拆碎
    return [
        "advfirewall", "firewall", "add", "rule",
        f"name=PSL MC {int(port)} TCP (LAN only)",
        "dir=in", "action=allow", "protocol=TCP", f"localport={int(port)}", "remoteip=LocalSubnet",
    ]


def _remove_legacy_firewall_rules(port):
    """清理本软件早期创建的未限定来源 IP 的宽放行规则（仅删本软件自己命名的规则）。"""
    for name in (f"MC KaiFuTai {int(port)} TCP", f"PSL MC {int(port)} TCP (LAN only)"):
        try:
            subprocess.run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={name}"],
                           capture_output=True, text=True, timeout=8, creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass


def allow_firewall(mgr):
    """用户主动点击时添加仅限本地子网的 Windows 防火墙入站规则（异地 frp 穿透走出站连接，本身不需要此规则）。"""
    port = _local_mc_port(mgr)
    try:
        _remove_legacy_firewall_rules(port)
        r = subprocess.run(["netsh"] + _firewall_add_argv(port), capture_output=True, text=True,
                           timeout=10, creationflags=CREATE_NO_WINDOW)
        if r.returncode == 0:
            return {"ok": True, "message": f"已放行本机局域网 TCP {port}（仅限同一局域网 LocalSubnet 设备，外网不可达）"}
        err = (r.stderr or r.stdout or "").strip()[:200]
        # 非管理员时给出 UAC 提权方式
        if ctypes.windll.shell32.IsUserAnAdmin() == 0:
            return {"ok": False, "need_admin": True,
                    "error": "修改 Windows 防火墙需要管理员权限（点「请求管理员放行」会弹出系统 UAC 确认框）。"}
        return {"ok": False, "error": f"防火墙规则添加失败：{err or '请手动在 Windows 防火墙放行端口'}"}
    except Exception as e:
        return {"ok": False, "error": f"防火墙检查失败：{e}"}


def elevate_firewall(mgr):
    """通过系统 UAC 弹窗请求管理员权限放行仅限局域网的端口规则（用户必须在 Windows 弹窗里亲自点「是」）。"""
    port = _local_mc_port(mgr)
    argv = _firewall_add_argv(port)
    parts = []
    for a in argv:
        parts.append(f'"{a}"' if " " in a else a)
    params = " ".join(parts)
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "netsh.exe", params, None, 0)
        if rc <= 32:
            return {"ok": False, "error": "已取消或无法弹出管理员确认（代码 " + str(rc) + "）"}
        return {"ok": True, "message": "已发送局域网防火墙放行请求；若你在系统弹窗点了「是」，规则即生效（仅限 LocalSubnet）"}
    except Exception as e:
        return {"ok": False, "error": f"提权放行失败：{e}"}
