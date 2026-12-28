"""PSL 账号登录服务：微软正版（设备码 OAuth → Xbox Live → XSTS → Minecraft）与第三方皮肤站（Yggdrasil / Authlib-Injector）。

安全边界：
- 账号信息持久化到 %LOCALAPPDATA%/MCKaiFuTai/accounts.json（不入库、不进 git）；其中 access/refresh token 与 clientToken 仅以 Windows 本机账户加密（DPAPI）密文落盘并收窄文件 ACL，绝不写明文，旧明文库首次读取时自动迁移加密。
- 明文密码只在内存中参与当次请求，绝不写文件、不写日志、不在错误信息中回显；access/refresh token 不返回给前端 DOM。
- 返回给前端的摘要只含 id / type / name / uuid / server_name / avatar 等公开字段。
"""
import base64
import io
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from pathlib import Path

# 开源库 mcauth3 内置公共设备码 Client ID（已实测 devicecode 接口 HTTP 200），支持前端高级选项覆盖
DEFAULT_MS_CLIENT_ID = "4a07b708-b86d-4365-a55f-f4f23ecb85ab"
MS_SCOPE = "XboxLive.signin offline_access"

MS_DEVICE_CODE_URL = "https://login.microsoftonline.com/consumers/oauth2/v2.0/devicecode"
MS_TOKEN_URL = "https://login.microsoftonline.com/consumers/oauth2/v2.0/token"
XBL_AUTH_URL = "https://user.auth.xboxlive.com/user/authenticate"
XSTS_URL = "https://xsts.auth.xboxlive.com/xsts/authorize"
MC_LOGIN_URL = "https://api.minecraftservices.com/authentication/login_with_xbox"
MC_PROFILE_URL = "https://api.minecraftservices.com/minecraft/profile"

LITTLESKIN_YGGDRASIL = "https://littleskin.cn/api/yggdrasil"

_LOCK = threading.RLock()
_STORE_CACHE = None
_FLOWS = {}  # flow_id -> dict(status, user_code, ..., cancel Event)
_AVATAR_CACHE = {}  # (kind, skin_key) -> data URI
_FLOW_TIMEOUT_KEEP_S = 300  # 流程结束记录保留 5 分钟供前端查询，防内存无限增长

_XERR_TEXT = {
    2148916233: "该微软账号尚未创建 Xbox 个人资料，请先在浏览器登录 xbox.com 免费创建后再试",
    2148916235: "该微软账号所在地区暂不支持 Xbox 服务",
    2148916238: "该 Xbox 账号受年龄分级限制，需由家长账号在 Xbox 家庭设置中授权",
    2148916262: "该 Xbox 账号已被封禁或暂时无法登录 Xbox 服务",
}


_SECRET_STORE_KEYS = ("access_token", "refresh_token", "client_token")


def _store_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "MCKaiFuTai" / "accounts.json"


def _load_store():
    global _STORE_CACHE
    with _LOCK:
        if _STORE_CACHE is not None:
            return _STORE_CACHE
        from .tunnel import _decode_secret, _harden_acl
        p = _store_path()
        data = {"version": 1, "active_id": "", "accounts": []}
        migrated = False
        try:
            if p.is_file():
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data["active_id"] = str(raw.get("active_id") or "")
                    for a in (raw.get("accounts") or []):
                        if not isinstance(a, dict) or not a.get("id"):
                            continue
                        # 内存只保留标准明文字段（调用方无感），*_enc 密文键绝不留在内存字典里
                        rec = {k: v for k, v in a.items() if k not in _SECRET_STORE_KEYS and not str(k).endswith("_enc")}
                        for sk in _SECRET_STORE_KEYS:
                            if a.get(sk + "_enc"):
                                rec[sk] = _decode_secret(a[sk + "_enc"])
                            else:
                                rec[sk] = str(a.get(sk) or "")
                            if sk in a:
                                migrated = True  # 旧版明文键（即使空串）也立即重写为加密格式
                        data["accounts"].append(rec)
        except Exception:
            pass
        _STORE_CACHE = data
        try:
            if migrated:
                _save_store()
            elif p.is_file():
                _harden_acl(p)
        except Exception:
            pass
        return _STORE_CACHE


def _save_store():
    from .tunnel import _encode_secret, _harden_acl
    from .config import _atomic_write_text
    with _LOCK:
        p = _store_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        disk = {"version": (_STORE_CACHE or {}).get("version", 1),
                "active_id": str((_STORE_CACHE or {}).get("active_id") or ""),
                "accounts": []}
        for a in (_STORE_CACHE or {}).get("accounts") or []:
            if not isinstance(a, dict):
                continue
            rec = {k: v for k, v in a.items() if k not in _SECRET_STORE_KEYS and not str(k).endswith("_enc")}
            for sk in _SECRET_STORE_KEYS:
                rec[sk + "_enc"] = _encode_secret(a.get(sk))
            disk["accounts"].append(rec)
        _atomic_write_text(p, json.dumps(disk, ensure_ascii=False, indent=2))
        _harden_acl(p)


def _is_private_host(host: str) -> bool:
    """解析域名 IP，拦截内网/环回/链路本地地址（防自定义认证服或皮肤 URL 触发 SSRF 打内网）；测试本机服务时由调用方显式放行环回。"""
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return True
    for info in infos:
        ip = str(info[4][0]).split("%")[0]
        if (ip.startswith(("10.", "127.", "169.254.", "192.168.", "0.", "255."))
                or ip.lower() == "::1" or ip.lower().startswith(("fe80:", "fc", "fd"))):
            return True
        if ip.startswith("172."):
            try:
                n = int(ip.split(".")[1])
                if 16 <= n <= 31:
                    return True
            except Exception:
                pass
    return False


def _clean_url(url: str, allow_loopback: bool = False) -> str:
    u = str(url or "").strip()[:300]
    p = urllib.parse.urlparse(u)
    if not p.hostname or p.username or p.password:
        raise ValueError("服务器地址格式无效")
    if p.scheme != "https" and not (allow_loopback and p.scheme == "http" and p.hostname in ("127.0.0.1", "localhost")):
        raise ValueError("认证服务器地址必须使用 https://（本机测试地址除外）")
    host = p.hostname.lower()
    if not (allow_loopback and host in ("127.0.0.1", "localhost")):
        try:
            socket.getaddrinfo(host, None)
        except Exception:
            raise ValueError("无法解析认证服务器域名，请检查地址拼写或网络连接")
        if _is_private_host(host):
            raise ValueError("认证服务器地址指向内网地址，已拒绝")
    path = (p.path or "").rstrip("/")
    return f"{p.scheme}://{p.netloc}{path}"


def _host_allowed(url: str, allowed_hosts):
    if not allowed_hosts:
        return True
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in allowed_hosts)


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts=None):
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _host_allowed(newurl, self.allowed_hosts):
            raise ValueError("接口重定向到未允许的域名，已中止")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http(method: str, url: str, *, json_body=None, form=None, bearer=None,
          timeout=15, allowed_hosts=None, proxy_first=False):
    """执行 HTTP JSON 请求，返回 (status:int, dict|None, raw_bytes)。直连与系统代理自动回退；HTTP 4xx/5xx 直接返回不重复代理请求。"""
    headers = {"User-Agent": "PSL/1.0 (Personal Server Launcher)", "Accept": "application/json"}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if bearer:
        headers["Authorization"] = "Bearer " + str(bearer)

    errs = []
    order = [True, False] if proxy_first else [False, True]
    for use_proxy in order:
        handler = urllib.request.ProxyHandler() if use_proxy else urllib.request.ProxyHandler({})
        opener = urllib.request.build_opener(handler, _CheckedRedirect(allowed_hosts))
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read(4 * 1024 * 1024)
                status = r.status
        except urllib.error.HTTPError as e:
            raw = e.read(4 * 1024 * 1024)
            status = e.code
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            errs.append(f"{'代理' if use_proxy else '直连'}：{getattr(e, 'reason', e)}")
            continue
        parsed = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception:
                parsed = None
        return status, parsed, raw
    raise RuntimeError("网络请求失败（已尝试直连与系统代理）：" + "；".join(errs)[:200])


def _friendly_ms_error(code: str, desc: str = "") -> str:
    mapping = {
        "invalid_client": "微软应用标识（Client ID）无效或已停用",
        "unauthorized_client": "该微软应用未开启设备码登录权限，可在高级选项中填入自己的 Client ID",
        "invalid_scope": "微软登录权限范围（scope）不被接受",
        "expired_token": "设备验证码已过期，请重新发起正版登录",
        "access_denied": "你已在浏览器中取消了本次微软授权",
    }
    if code in mapping:
        return mapping[code]
    return f"微软登录未完成（{code or '请求失败'}）{('：' + desc[:120]) if desc else ''}"


def _ms_exchange(ms_access: str, client_id: str) -> dict:
    """微软 access_token → Xbox Live → XSTS → Minecraft 登录 → 正版档案。"""
    st, j, _ = _http("POST", XBL_AUTH_URL, json_body={
        "Properties": {"AuthMethod": "RPS", "SiteName": "user.auth.xboxlive.com", "RpsTicket": "d=" + ms_access},
        "RelyingParty": "http://auth.xboxlive.com",
        "TokenType": "JWT",
    })
    if st != 200 or not j or not j.get("Token"):
        raise RuntimeError(f"Xbox Live 登录失败（HTTP {st}）")
    xbl_token = j["Token"]
    xui = (j.get("DisplayClaims", {}).get("xui") or [{}])
    uhs = xui[0].get("uhs") if xui else ""
    if not uhs:
        raise RuntimeError("Xbox Live 响应缺少用户哈希（uhs）")

    st, j, _ = _http("POST", XSTS_URL, json_body={
        "Properties": {"SandboxId": "RETAIL", "UserTokens": [xbl_token]},
        "RelyingParty": "rp://api.minecraftservices.com/",
        "TokenType": "JWT",
    })
    if st != 200 or not j or not j.get("Token"):
        xerr = int((j or {}).get("XErr") or 0) if isinstance(j, dict) else 0
        raise RuntimeError(_XERR_TEXT.get(xerr, f"XSTS 授权失败（HTTP {st}），可稍后重试或检查网络代理"))
    xsts_token = j["Token"]

    st, j, _ = _http("POST", MC_LOGIN_URL, json_body={
        "identityToken": f"XBL3.0 x={uhs};{xsts_token}",
    })
    if st != 200 or not j or not j.get("access_token"):
        raise RuntimeError(f"Minecraft 服务登录失败（HTTP {st}）：可能是微软应用未获批 Minecraft API 权限")
    mc_token = j["access_token"]

    st, prof, _ = _http("GET", MC_PROFILE_URL, bearer=mc_token)
    if st == 404 or (isinstance(prof, dict) and prof.get("error") == "NOT_FOUND"):
        raise RuntimeError("该微软账号尚未购买或未初始化 Minecraft Java 版（刚开通 XGP 需先登录一次官方启动器设置角色名）")
    if st != 200 or not prof or not prof.get("id") or not prof.get("name"):
        raise RuntimeError(f"读取正版玩家档案失败（HTTP {st}）")
    skins = prof.get("skins") or []
    active_skin = next((s for s in skins if s.get("state") == "ACTIVE"), skins[0] if skins else {})
    return {
        "access_token": mc_token,
        "mc_profile_id": prof["id"],
        "name": prof["name"],
        "uuid": str(prof["id"]).replace("-", ""),
        "skin_url": active_skin.get("url") or "",
        "skin_variant": active_skin.get("variant") or "CLASSIC",
        "client_id": client_id,
    }


def _avatar_from_skin(skin_url: str) -> str:
    """从皮肤贴图裁 8x8 面部并叠加帽层，生成 64x64 像素风头像 data URI（带内存缓存）。"""
    if not skin_url:
        return ""
    key = ("skin", skin_url)
    with _LOCK:
        if key in _AVATAR_CACHE:
            return _AVATAR_CACHE[key]
    try:
        if _is_private_host(urllib.parse.urlparse(skin_url).hostname or ""):
            return ""
        host = (urllib.parse.urlparse(skin_url).hostname or "").lower()
        is_loop = host in ("127.0.0.1", "localhost")
        u = skin_url if is_loop else skin_url.replace("http://", "https://", 1)
        if not u.startswith("https://") and not u.startswith("http://"):
            return ""

        class _SafeSkinRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                pu = urllib.parse.urlparse(newurl)
                phost = (pu.hostname or "").lower()
                if pu.username or pu.password or not phost or _is_private_host(phost):
                    return None
                plocal = phost in ("127.0.0.1", "localhost")
                if pu.scheme != "https" and not (pu.scheme == "http" and is_loop and plocal):
                    return None
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        req = urllib.request.Request(u, headers={"User-Agent": "PSL/1.0"})

        def _fetch(use_proxy):
            ph = urllib.request.ProxyHandler() if use_proxy else urllib.request.ProxyHandler({})
            op = urllib.request.build_opener(ph, _SafeSkinRedirect())
            with op.open(req, timeout=8) as r:
                data = r.read(2 * 1024 * 1024 + 1)
            if len(data) > 2 * 1024 * 1024:
                raise ValueError("头像文件过大")
            return data

        raw = None
        for up in ((False,) if is_loop else (False, True)):
            try:
                raw = _fetch(up)
                break
            except Exception:
                continue
        if raw is None:
            return ""
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = 4 * 1024 * 1024
        im0 = Image.open(io.BytesIO(raw))
        if im0.format not in ("PNG", "JPEG", "WEBP"):
            return ""
        if im0.width * im0.height > 4 * 1024 * 1024:
            return ""
        im = im0.convert("RGBA")
        if im.width < 64 or im.height < 32:
            return ""
        tile = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        face = im.crop((8, 8, 16, 16)).convert("RGBA")
        tile.alpha_composite(face, (0, 0))
        if im.height >= 64:
            hat = im.crop((40, 8, 48, 16)).convert("RGBA")
            tile.alpha_composite(hat, (0, 0))
        canvas = tile.resize((64, 64), Image.Resampling.NEAREST)
        buf = io.BytesIO()
        canvas.save(buf, format="PNG")
        out = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        with _LOCK:
            if len(_AVATAR_CACHE) > 200:
                _AVATAR_CACHE.clear()
            _AVATAR_CACHE[key] = out
        return out
    except Exception:
        return ""


def _summary(acc: dict, active_id: str) -> dict:
    uuid_clean = str(acc.get("uuid") or "").replace("-", "")
    dashed = ""
    if len(uuid_clean) == 32:
        dashed = f"{uuid_clean[:8]}-{uuid_clean[8:12]}-{uuid_clean[12:16]}-{uuid_clean[16:20]}-{uuid_clean[20:]}"
    return {
        "id": acc.get("id"),
        "type": acc.get("type"),
        "name": acc.get("name") or "",
        "uuid": uuid_clean,
        "uuid_dashed": dashed,
        "server_name": acc.get("server_name") or ("微软正版" if acc.get("type") == "microsoft" else "外置认证"),
        "avatar": _avatar_from_skin(acc.get("skin_url") or ""),
        "active": acc.get("id") == active_id,
        "refreshed_at": acc.get("refreshed_at") or 0,
    }


def list_accounts() -> dict:
    with _LOCK:
        s = _load_store()
        accs = list(s["accounts"])
        active_id = s.get("active_id") or ""
        if active_id and not any(a["id"] == active_id for a in accs):
            active_id = accs[0]["id"] if accs else ""
            s["active_id"] = active_id
            try:
                _save_store()
            except Exception:
                pass
        return {"ok": True, "accounts": [_summary(a, active_id) for a in accs], "active_id": active_id}


def _upsert_account(entry: dict, activate=True) -> dict:
    with _LOCK:
        s = _load_store()
        key = (entry.get("type"), entry.get("uuid"), entry.get("server_url") or "")
        existing = next((a for a in s["accounts"]
                         if (a.get("type"), a.get("uuid"), a.get("server_url") or "") == key), None)
        now = int(time.time())
        if existing:
            existing.update(entry)
            existing["refreshed_at"] = now
            saved = existing
        else:
            entry.setdefault("id", uuid.uuid4().hex[:12])
            entry["refreshed_at"] = now
            s["accounts"].append(entry)
            saved = entry
        if activate or not s.get("active_id"):
            s["active_id"] = saved["id"]
        _save_store()
        return _summary(saved, s.get("active_id") or "")


def start_microsoft_login(client_id: str = "") -> dict:
    cid = str(client_id or "").strip() or DEFAULT_MS_CLIENT_ID
    try:
        st, j, _ = _http("POST", MS_DEVICE_CODE_URL, form={"client_id": cid, "scope": MS_SCOPE})
    except Exception as e:
        return {"ok": False, "error": f"无法连接微软登录服务器：{e}"}
    if st != 200 or not j or not j.get("device_code"):
        code = (j or {}).get("error", "") if isinstance(j, dict) else ""
        desc = (j or {}).get("error_description", "") if isinstance(j, dict) else ""
        return {"ok": False, "error": _friendly_ms_error(code, desc) if code else f"获取微软设备码失败（HTTP {st}）"}

    flow_id = uuid.uuid4().hex[:16]
    now = time.time()
    with _LOCK:
        # 清理过期流程记录并取消其它尚在等待的旧流程（避免多个后台轮询线程并存）
        for k in list(_FLOWS.keys()):
            f = _FLOWS[k]
            if now - f.get("created_at", 0) > max(_FLOW_TIMEOUT_KEEP_S, float(f.get("expires_in", 900)) + 60):
                _FLOWS.pop(k, None)
            elif f.get("status") == "pending" and now - f.get("created_at", 0) > 30:
                f["cancel"].set()
        _FLOWS[flow_id] = {
            "status": "pending",
            "user_code": j.get("user_code") or "",
            "verification_uri": j.get("verification_uri") or "https://www.microsoft.com/link",
            "expires_in": int(j.get("expires_in") or 900),
            "created_at": now,
            "error": "",
            "account": None,
            "cancel": threading.Event(),
        }

    t = threading.Thread(target=_ms_poll_worker, args=(flow_id, j, cid), daemon=True)
    t.start()
    return {
        "ok": True,
        "flow_id": flow_id,
        "user_code": j.get("user_code") or "",
        "verification_uri": j.get("verification_uri") or "https://www.microsoft.com/link",
        "expires_in": int(j.get("expires_in") or 900),
        "interval": max(3, int(j.get("interval") or 5)),
    }


def _ms_poll_worker(flow_id: str, device: dict, cid: str):
    device_code = device.get("device_code")
    interval = max(3, int(device.get("interval") or 5))
    deadline = time.time() + int(device.get("expires_in") or 900)

    def finish(status: str, error: str = "", account: dict = None):
        with _LOCK:
            f = _FLOWS.get(flow_id)
            if not f:
                return
            f["status"] = status
            f["error"] = error
            f["account"] = account
            f["finished_at"] = time.time()

    try:
        time.sleep(min(interval, 8))
        while time.time() < deadline:
            with _LOCK:
                f = _FLOWS.get(flow_id)
                cancelled = not f or f["cancel"].is_set()
            if cancelled:
                finish("cancelled")
                return
            try:
                st, j, _ = _http("POST", MS_TOKEN_URL, form={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": cid,
                    "device_code": device_code,
                }, timeout=15)
            except Exception as e:
                finish("error", f"连接微软服务器失败：{e}")
                return
            if st == 200 and j and j.get("access_token"):
                ms_access = j["access_token"]
                ms_refresh = j.get("refresh_token") or ""
                try:
                    prof = _ms_exchange(ms_access, cid)
                except Exception as e:
                    finish("error", str(e))
                    return
                summary = _upsert_account({
                    "type": "microsoft",
                    "name": prof["name"],
                    "uuid": prof["uuid"],
                    "server_name": "微软正版",
                    "server_url": "",
                    "access_token": prof["access_token"],
                    "refresh_token": ms_refresh,
                    "client_id": cid,
                    "skin_url": prof.get("skin_url") or "",
                    "skin_variant": prof.get("skin_variant") or "CLASSIC",
                }, activate=True)
                finish("success", "", summary)
                return
            err_code = (j or {}).get("error", "") if isinstance(j, dict) else ""
            if err_code in ("authorization_pending",):
                pass
            elif err_code == "slow_down":
                interval += 5
            else:
                desc = (j or {}).get("error_description", "") if isinstance(j, dict) else ""
                finish("error", _friendly_ms_error(err_code, desc))
                return
            time.sleep(interval)
        finish("error", "设备验证码已超时（15 分钟），请重新发起正版登录")
    except Exception as e:
        finish("error", f"正版登录异常中断：{e}")


def microsoft_login_status(flow_id: str) -> dict:
    with _LOCK:
        f = _FLOWS.get(str(flow_id or ""))
        if not f:
            return {"ok": True, "status": "not_found", "error": "该登录请求已失效，请重新发起"}
        return {
            "ok": True,
            "status": f["status"],
            "user_code": f.get("user_code") or "",
            "verification_uri": f.get("verification_uri") or "",
            "error": f.get("error") or "",
            "account": f.get("account") if f["status"] == "success" else None,
        }


def cancel_microsoft_login(flow_id: str) -> dict:
    with _LOCK:
        f = _FLOWS.get(str(flow_id or ""))
        if f:
            f["cancel"].set()
            if f["status"] == "pending":
                f["status"] = "cancelled"
    return {"ok": True}


def _fetch_profile_texture_ygg(base: str, uuid_str: str) -> str:
    try:
        u = f"{base}/sessionserver/session/minecraft/profile/{uuid_str}?unsigned=false"
        st, j, _ = _http("GET", u)
        for prop in (j or {}).get("properties") or []:
            if prop.get("name") == "textures" and prop.get("value"):
                raw = base64.b64decode(prop["value"]).decode("utf-8")
                tex = json.loads(raw)
                return ((tex.get("textures") or {}).get("SKIN") or {}).get("url") or ""
    except Exception:
        pass
    return ""


def _resolve_auth_base(server_url: str):
    """支持用户粘贴站点根地址（如 https://littleskin.cn）或完整 Yggdrasil 地址（.../api/yggdrasil）。"""
    raw = str(server_url or "").strip()
    if not raw:
        raise ValueError("请填写第三方认证服务器地址")
    is_loop = ("127.0.0.1" in raw or "localhost" in raw)
    base = _clean_url(raw, allow_loopback=is_loop)
    candidates = [base]
    if "/yggdrasil" not in base.lower():
        candidates.append(base + "/api/yggdrasil")
    last_err = ""
    for cand in candidates:
        try:
            st, j, _ = _http("GET", cand, timeout=10)
            if st == 200 and isinstance(j, dict) and (j.get("meta") or j.get("links") or "implementationName" in j or "skinDomains" in j):
                meta = j.get("meta") or {}
                name = meta.get("serverName") or j.get("name") or urllib.parse.urlparse(cand).hostname or "外置认证"
                return cand, str(name)[:40]
            last_err = f"服务器地址未返回有效的 Yggdrasil 元数据（HTTP {st}）"
        except ValueError:
            raise
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(f"无法识别认证服务器：{last_err[:160]}。请确认地址（例如 {LITTLESKIN_YGGDRASIL}）")


def _friendly_ygg_error(status: int, payload: dict, detail: str = "") -> str:
    raw_msg = ""
    if isinstance(payload, dict):
        raw_msg = str(payload.get("errorMessage") or payload.get("error") or payload.get("message") or "")
    low = raw_msg.lower()
    full = raw_msg[:160] or detail[:120]
    if "too many" in low or "频繁" in raw_msg or status == 429:
        return "登录尝试过于频繁，皮肤站已临时限流，请几分钟后再试"
    if ("incorrect username or password" in low or "用户名或密码错误" in raw_msg
            or "invalid credentials" in low or "账号或密码错误" in raw_msg):
        return "皮肤站用户名或密码错误，请核对后重试"
    if "oauth" in low and ("disable" in low or "password" in low or "only" in low):
        return "该皮肤站关闭了密码接口（仅支持网页授权登录），请查看该站登录说明"
    if status in (400, 403) or any(k in low for k in ("credential", "password", "invalid", "auth", "密码", "账号")):
        if raw_msg and not any(k in low for k in ("java", "token", "refresh")):
            return f"第三方认证未通过：{raw_msg[:100]}"
        return "皮肤站账号或密码错误，请核对后重试"
    return f"认证服务器返回错误（HTTP {status}）{('：' + full) if full else ''}"


def yggdrasil_login(server_url: str, username: str, password: str) -> dict:
    username = str(username or "").strip()[:128]
    password = str(password or "")[:256]
    if not username or not password:
        return {"ok": False, "error": "请填写皮肤站用户名（或邮箱）与密码"}
    try:
        base, server_name = _resolve_auth_base(server_url)
    except Exception as e:
        return {"ok": False, "error": str(e)}

    client_token = uuid.uuid4().hex
    try:
        st, j, _ = _http("POST", base + "/authserver/authenticate", json_body={
            "agent": {"name": "Minecraft", "version": 1},
            "username": username,
            "password": password,
            "clientToken": client_token,
            "requestUser": True,
        }, timeout=18)
    except Exception as e:
        return {"ok": False, "error": f"连接认证服务器失败：{e}"}

    if st != 200 or not j or not j.get("accessToken"):
        return {"ok": False, "error": _friendly_ygg_error(st, j)}

    profile = j.get("selectedProfile")
    if not profile:
        avail = j.get("availableProfiles") or []
        profile = avail[0] if avail else None
    if not profile or not profile.get("id"):
        return {"ok": False, "error": "认证成功但该皮肤站账号下没有可用的 Minecraft 角色档案"}

    pid = str(profile["id"]).replace("-", "")
    pname = str(profile.get("name") or username.split("@")[0])
    acc_token = j["accessToken"]
    # Yggdrasil 规范约定返回客户端与请求一致的 clientToken；服务端未回显则用本地生成的
    c_token = j.get("clientToken") or client_token
    skin_url = _fetch_profile_texture_ygg(base, pid)

    summary = _upsert_account({
        "type": "yggdrasil",
        "name": pname,
        "uuid": pid,
        "server_name": server_name,
        "server_url": base,
        "access_token": acc_token,
        "client_token": c_token,
        "skin_url": skin_url,
    }, activate=True)
    return {"ok": True, "account": summary}


def select_account(account_id) -> dict:
    aid = str(account_id or "").strip()
    with _LOCK:
        s = _load_store()
        if aid and not any(a["id"] == aid for a in s["accounts"]):
            return {"ok": False, "error": "未找到该账号"}
        s["active_id"] = aid
        _save_store()
    return list_accounts()


def delete_account(account_id: str) -> dict:
    aid = str(account_id or "").strip()
    with _LOCK:
        s = _load_store()
        s["accounts"] = [a for a in s["accounts"] if a.get("id") != aid]
        if s.get("active_id") == aid:
            s["active_id"] = s["accounts"][0]["id"] if s["accounts"] else ""
        _save_store()
    return list_accounts()


def _with_accounts(extra: dict) -> dict:
    return {**list_accounts(), **extra}


def refresh_account(account_id: str) -> dict:
    aid = str(account_id or "").strip()
    with _LOCK:
        s = _load_store()
        acc = next((a for a in s["accounts"] if a.get("id") == aid), None)
        snapshot = dict(acc) if acc else None
    if not snapshot:
        return {"ok": False, "error": "未找到该账号"}

    if snapshot.get("type") == "microsoft":
        rt = snapshot.get("refresh_token")
        if not rt:
            return {"ok": False, "error": "缺少刷新令牌，请删除后重新登录该微软账号"}
        cid = snapshot.get("client_id") or DEFAULT_MS_CLIENT_ID
        try:
            st, j, _ = _http("POST", MS_TOKEN_URL, form={
                "grant_type": "refresh_token", "client_id": cid, "refresh_token": rt, "scope": MS_SCOPE,
            })
            if st != 200 or not j or not j.get("access_token"):
                code = (j or {}).get("error", "") if isinstance(j, dict) else ""
                return {"ok": False, "error": _friendly_ms_error(code, "") if code else "微软会话已过期，请重新登录"}
            prof = _ms_exchange(j["access_token"], cid)
            summary = _upsert_account({
                **snapshot,
                "name": prof["name"], "uuid": prof["uuid"],
                "access_token": prof["access_token"],
                "refresh_token": j.get("refresh_token") or rt,
                "skin_url": prof.get("skin_url") or snapshot.get("skin_url") or "",
            }, activate=False)
            return _with_accounts({"account": summary})
        except Exception as e:
            return {"ok": False, "error": f"续期正版会话失败：{e}"}

    # 第三方 Yggdrasil：先 validate，失效则 refresh
    base = snapshot.get("server_url") or ""
    tok = snapshot.get("access_token") or ""
    ctok = snapshot.get("client_token") or ""
    try:
        st, _, _ = _http("POST", base + "/authserver/validate", json_body={"accessToken": tok, "clientToken": ctok})
        if st == 200 or st == 204:
            with _LOCK:
                for a in _load_store()["accounts"]:
                    if a["id"] == aid:
                        a["refreshed_at"] = int(time.time())
                _save_store()
            cur = _summary(snapshot, _load_store().get("active_id") or "")
            return _with_accounts({"account": cur})
        st2, j2, _ = _http("POST", base + "/authserver/refresh", json_body={
            "accessToken": tok, "clientToken": ctok,
            "selectedProfile": {"id": snapshot.get("uuid"), "name": snapshot.get("name")},
        })
        if st2 == 200 and j2 and j2.get("accessToken"):
            summary = _upsert_account({**snapshot, "access_token": j2["accessToken"]}, activate=False)
            return _with_accounts({"account": summary})
        return {"ok": False, "error": "第三方登录凭证已失效，请重新输入账号密码登录"}
    except Exception as e:
        return {"ok": False, "error": f"校验第三方会话失败：{e}"}


def open_auth_url(url: str) -> dict:
    """在系统默认浏览器打开微软登录页或皮肤站页面（严格白名单防任意协议滥用）。"""
    u = str(url or "").strip()[:500]
    try:
        p = urllib.parse.urlparse(u)
    except Exception:
        return {"ok": False, "error": "链接格式无效"}
    if p.scheme != "https" or p.username or p.password or not p.hostname:
        return {"ok": False, "error": "只允许打开 https:// 安全链接"}
    host = p.hostname.lower()
    allowed = ("microsoft.com", "live.com", "xbox.com", "littleskin.cn")
    if not any(host == a or host.endswith("." + a) for a in allowed):
        # 用户自定义认证服的官网也允许打开（须为公网域名）
        if _is_private_host(host):
            return {"ok": False, "error": "不允许打开内网地址"}
    threading.Thread(target=lambda: webbrowser.open(u), daemon=True).start()
    return {"ok": True}
