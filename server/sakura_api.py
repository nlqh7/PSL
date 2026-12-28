# -*- coding: utf-8 -*-
"""SakuraFrp 官方 API v4 轻量客户端（标准库实现，供开服台内建樱花穿透使用）。

只使用官方公开的第三方启动器接口（https://api.natfrp.com/docs/）：
- Bearer 访问密钥鉴权（不是账号密码）；
- GET  /user/info       读取用户名/限速/流量/用户组等级；
- GET  /nodes           读取节点列表（host / vip / flag）；
- GET  /tunnels         读取用户已有隧道；
- POST /tunnels         为用户创建一条 TCP 隧道（仅当用户点击一键连接且本地端口无可用隧道时）；
- POST /tunnel/config   拉取适配本机内置上游 frpc 版本的 TOML/INI 配置。

注意：
- 网络请求直连（绕过系统代理，避免国内穿透 API 被海外代理线路绕远）；
- 任何返回值绝不包含访问密钥明文；错误信息优先提取官方 JSON body 里的 msg。
"""
import http.client
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.natfrp.com/v4"
USER_AGENT = "MC-KaiFuTai/1.0 (local-game-server-launcher)"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024  # 单次响应上限 4MB，防异常响应撑爆内存


class SakuraApiError(ValueError):
    """可直接展示给中文用户的樱花 API 错误。"""


def _friendly_msg(msg, code=None, status=None):
    s = str(msg or "").strip()
    low = s.lower()
    if "访问密钥无效" in s or (code == 401 and s) or "token" in low and "invalid" in low:
        return "访问密钥无效或已被重置，请到樱花「用户信息」页重新复制最新的访问密钥"
    if "频率" in s or "频繁" in s or code == 429 or status == 429:
        return "请求太频繁了，稍等十几秒再点一次即可"
    if "实名" in s or "认证" in s and ("未" in s or "需要" in s):
        return s + "（樱花新建隧道需要先完成实名认证，可到官网用户中心处理）"
    if "上限" in s or "数量已达" in s or "额度" in s:
        return s + "（可在樱花官网清理不用的旧隧道，或点「读取我的隧道」直接选一条已有的 TCP 隧道）"
    return s[:180] if s else f"樱花接口返回异常（HTTP {status or code or '未知'}）"


def _default_opener():
    # 绕过系统代理直连 natfrp API（用户开了全局代理时也不会绕到国外节点）
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class _IPv4FirstHTTPSConnection(http.client.HTTPSConnection):
    """优先 IPv4 直连的 HTTPSConnection。

    实测国内不少网络存在 IPv6 路由黑洞（IPv6 TCP 干等超时，IPv4 仅 20ms 即通），
    标准库默认按 getaddrinfo 顺序先连 IPv6 会导致每次请求卡 10 秒以上。
    """

    def connect(self):
        infos = socket.getaddrinfo(self.host, self.port or 443, 0, socket.SOCK_STREAM)
        infos.sort(key=lambda x: 0 if x[0] == socket.AF_INET else 1)
        per_timeout = min(self.timeout if isinstance(self.timeout, (int, float)) else 12, 4.0)
        last_err = None
        ctx = getattr(self, "_context", None) or ssl.create_default_context()
        for fam, stype, proto, _, sockaddr in infos:
            sock = socket.socket(fam, stype, proto)
            sock.settimeout(per_timeout)
            try:
                sock.connect(sockaddr)
            except OSError as e:
                sock.close()
                last_err = e
                continue
            try:
                self.sock = ctx.wrap_socket(sock, server_hostname=self.host)
                return
            except Exception as e:
                sock.close()
                last_err = e
        raise last_err or OSError("连接樱花 API 失败")


def _is_official_https_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or p.username or p.password:
        return False
    h = (p.hostname or "").lower().rstrip(".")
    return h == "natfrp.com" or h.endswith(".natfrp.com")


def _redirect_is_safe(cur_url, next_url):
    """重定向目标必须是 natfrp.com 官方域下的 HTTPS 地址，禁止降级 http 或跳外站泄露令牌。"""
    return _is_official_https_url(next_url)


def _http_direct(url, method, headers, data, timeout):
    """生产直连路径：IPv4 优先的 HTTPS 请求；仅跟随官方域 HTTPS 跳转，非 API 主域绝不携带 Bearer 密钥。"""
    if not _is_official_https_url(url):
        raise SakuraApiError("拒绝非官方 HTTPS 接口地址，已中止请求以保护访问密钥")
    api_host = (urllib.parse.urlsplit(API_BASE).hostname or "api.natfrp.com").lower()
    cur = url
    for _ in range(4):
        parts = urllib.parse.urlsplit(cur)
        host = (parts.hostname or "api.natfrp.com").lower()
        port = parts.port or 443
        path_q = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
        req_headers = dict(headers)
        # 跳转到官方静态/CDN 子域时剥离访问密钥（只保留基础请求头）
        if host != api_host:
            req_headers.pop("Authorization", None)
        conn = _IPv4FirstHTTPSConnection(host, port=port, timeout=timeout)
        try:
            conn.request(method, path_q, body=data, headers=req_headers)
            resp = conn.getresponse()
            body_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(body_bytes) > MAX_RESPONSE_BYTES:
                raise SakuraApiError("樱花接口响应体过大，已中止读取")
            status = resp.status
            loc = resp.getheader("Location")
        finally:
            conn.close()
        if status in (301, 302, 303, 307, 308) and loc:
            nxt = urllib.parse.urljoin(cur, loc)
            if not _redirect_is_safe(cur, nxt):
                raise SakuraApiError("樱花接口返回了不安全的跳转地址（非官方 HTTPS 域），已拦截以保护访问密钥")
            cur = nxt
            if status == 303 or (status in (301, 302) and method == "POST"):
                method = "GET"
                data = None
            continue
        return status, body_bytes.decode("utf-8", errors="replace")
    raise SakuraApiError("樱花接口重定向次数过多")


def api_request(path, token=None, method="GET", payload=None, raw_text=False, timeout=12, opener=None):
    url = API_BASE + path
    data = None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/plain, application/toml, application/json" if raw_text else "application/json",
    }
    if token:
        headers["Authorization"] = "Bearer " + str(token).strip()
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status = 200
    body = ""
    try:
        if opener is not None:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with opener.open(req, timeout=timeout) as r:
                status = r.status or 200
                body = r.read().decode("utf-8", errors="replace")
        else:
            status, body = _http_direct(url, method, headers, data, timeout)
    except urllib.error.HTTPError as e:
        status = e.code or 500
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
    except SakuraApiError:
        raise
    except Exception as e:
        reason = str(getattr(e, "reason", "") or e)
        if "timed out" in reason.lower():
            raise SakuraApiError("连接樱花 API 超时，请检查本机网络后重试")
        raise SakuraApiError(f"暂时连不上樱花 API（{reason[:60]}），请检查网络或代理设置后重试")

    text = body.strip()
    parsed = None
    if text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None

    if isinstance(parsed, dict) and ("msg" in parsed and ("code" in parsed or "error" in parsed) or "error" in parsed):
        msg = parsed.get("msg") or parsed.get("error")
        code = parsed.get("code")
        raise SakuraApiError(_friendly_msg(msg, code=code, status=status))
    if status >= 400:
        if isinstance(parsed, dict):
            raise SakuraApiError(_friendly_msg(parsed.get("msg") or parsed.get("message"), code=parsed.get("code"), status=status))
        raise SakuraApiError(f"樱花接口返回错误（HTTP {status}），请稍后重试")

    if raw_text:
        if not text or (parsed is not None and isinstance(parsed, (dict, list))):
            raise SakuraApiError("樱花接口未返回隧道配置文件，请稍后重试")
        return text

    return parsed


def _nodes_map(raw):
    """兼容 /nodes 返回 {id: node} 字典或 [{id, ...}] 列表两种形态。"""
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict):
                try:
                    nid = int(v.get("id") or v.get("node") or k)
                    out[nid] = v
                except Exception:
                    continue
    elif isinstance(raw, list):
        for v in raw:
            if isinstance(v, dict) and v.get("id") is not None:
                try:
                    out[int(v["id"])] = v
                except Exception:
                    pass
    return out


def _tunnel_public_addr(t, nmap):
    if not isinstance(t, dict) or t.get("type") != "tcp":
        return ""
    node_info = nmap.get(int(t.get("node") or -1), {}) if str(t.get("node") or "").lstrip("-").isdigit() else {}
    host = str(node_info.get("host") or "").strip()
    remote = str(t.get("remote") or "").strip()
    if ":" in remote and remote.rsplit(":", 1)[1].isdigit():
        return remote
    if host and remote.isdigit():
        return f"{host}:{remote}"
    return ""


def list_account_tunnels(token, local_port=25565, opener=None):
    """读取账号信息与已有隧道（供前端下拉选择，绝不回传 token）。"""
    token = str(token or "").strip()
    if not token:
        raise SakuraApiError("请先粘贴樱花「访问密钥」再读取隧道")
    info = api_request("/user/info", token=token, opener=opener) or {}
    if not isinstance(info, dict):
        raise SakuraApiError("未能读取樱花账号信息，请检查访问密钥是否正确")
    if info.get("ban"):
        raise SakuraApiError("该樱花账号处于冻结状态，请先到 natfrp.com 官网查看原因")
    nmap = _nodes_map(api_request("/nodes", token=token, opener=opener))
    raw_tunnels = api_request("/tunnels", token=token, opener=opener) or []
    if not isinstance(raw_tunnels, list):
        raw_tunnels = []

    grp = info.get("group") or {}
    try:
        user_level = int(grp.get("level") or 0)
    except Exception:
        user_level = 0
    traffic = info.get("traffic")
    traffic_gb = 0.0
    if isinstance(traffic, list) and len(traffic) >= 2:
        try:
            traffic_gb = round(max(0, float(traffic[1])) / 1073741824.0, 1)
        except Exception:
            traffic_gb = 0.0

    items = []
    for t in raw_tunnels:
        if not isinstance(t, dict) or t.get("id") is None:
            continue
        if int(t.get("status") or 0) != 0:  # 2 = 已封禁，不展示为可选
            continue
        lp = int(t.get("local_port") or 0)
        nid = int(t.get("node") or 0)
        node_info = nmap.get(nid, {})
        nname = str(node_info.get("name") or ("节点 " + str(nid)))
        nlabel = nname if nname.startswith("#") else f"#{nid} {nname}"
        items.append({
            "id": str(t["id"]),
            "name": str(t.get("name") or ("隧道 " + str(t["id"]))),
            "type": str(t.get("type") or ""),
            "node_id": nid,
            "node_name": nname,
            "node_label": nlabel,
            "local_ip": str(t.get("local_ip") or "127.0.0.1"),
            "local_port": lp,
            "online": bool(t.get("online")),
            "remote": str(t.get("remote") or ""),
            "public_address": _tunnel_public_addr(t, nmap),
            "matches_port": bool(t.get("type") == "tcp" and lp == int(local_port)),
        })

    return {
        "ok": True,
        "account": {
            "name": str(info.get("name") or ""),
            "speed": str(info.get("speed") or ""),
            "group_name": str(grp.get("name") or "普通用户"),
            "traffic_gb": traffic_gb,
            "signed": bool((info.get("sign") or {}).get("signed")),
        },
        "tunnels": items,
        "creatable_nodes": _creatable_nodes_list(nmap, user_level),
        "local_port": int(local_port),
    }


def _node_flags(n):
    try:
        flag = int(n.get("flag") or 0)
        vip = int(n.get("vip") or 0)
    except Exception:
        return None
    return flag, vip


def _creatable_nodes_list(nmap, user_level, limit=80):
    """列出当前账号等级允许创建、在线未满载的节点（供软件内「+ 新建隧道」选节点）。"""
    out = []
    for nid, n in (nmap or {}).items():
        fl = _node_flags(n)
        if not fl:
            continue
        flag, vip = fl
        if not (flag & 4) or (flag & 512) or vip > user_level:
            continue
        name = str(n.get("name") or f"节点 {nid}")
        mainland = bool(flag & 8)
        game_ok = bool(flag & 2048) or ("多线" in name)
        score = (0 if mainland else 1, 0 if game_ok else 1, name)
        label = name if name.startswith("#") else f"#{nid} {name}"
        out.append((score, {"id": int(nid), "name": name, "label": label, "mainland": mainland, "vip": vip}))
    out.sort(key=lambda x: x[0])
    return [item for _, item in out[:max(1, int(limit))]]


def create_tcp_tunnel(token, local_port=25565, node_id=0, name="", opener=None):
    """在软件内直接新建一条 MC 专用 TCP 隧道（本地固定 127.0.0.1，远程端口由樱花分配）。

    不拉取/返回配置文件，也不回传 token；返回 { ok, tunnel_id, tunnel_name, node_id, public_address }。
    """
    token = str(token or "").strip()
    if not token:
        raise SakuraApiError("请先粘贴樱花「访问密钥」")
    try:
        local_port = int(local_port)
    except Exception:
        raise SakuraApiError("本地端口不合法")
    if not (1 <= local_port <= 65535):
        raise SakuraApiError("本地端口必须在 1–65535 之间")

    clean_name = re.sub(r"[\r\n\x00-\x1f]", "", str(name or "")).strip()[:40]
    if not clean_name:
        clean_name = f"PSL-MC{local_port}"

    info = api_request("/user/info", token=token, opener=opener) or {}
    if not isinstance(info, dict):
        raise SakuraApiError("未能读取樱花账号信息，请检查访问密钥是否正确")
    if info.get("ban"):
        raise SakuraApiError("该樱花账号处于冻结状态，请先到 natfrp.com 官网查看原因")
    grp = info.get("group") or {}
    try:
        user_level = int(grp.get("level") or 0)
    except Exception:
        user_level = 0
    nmap = _nodes_map(api_request("/nodes", token=token, opener=opener))

    try:
        node_id = int(node_id or 0)
    except Exception:
        node_id = 0
    if node_id > 0:
        allowed = {c["id"] for c in _creatable_nodes_list(nmap, user_level, limit=10000)}
        if node_id not in allowed:
            raise SakuraApiError("所选节点当前不可创建（可能满载、离线或需要更高用户组/VIP），请换一个节点或选「自动选择」")
        node_order = [node_id]
    else:
        node_order = _pick_node_for_create(nmap, user_level, count=5)
        if not node_order:
            raise SakuraApiError("暂时没有你可用的空闲节点，请稍后再试，或点「去官网手动建」选择节点创建")

    last_err = None
    for nid in node_order:
        try:
            res = api_request("/tunnels", token=token, method="POST", opener=opener, payload={
                "name": clean_name,
                "type": "tcp",
                "node": int(nid),
                "local_ip": "127.0.0.1",
                "local_port": local_port,
                "note": "Created in PSL for Minecraft (TCP)",
            })
            if isinstance(res, dict) and res.get("id") is not None:
                pub = _tunnel_public_addr({"type": "tcp", "remote": res.get("remote") or "", "node": nid}, nmap)
                return {
                    "ok": True,
                    "tunnel_id": str(res["id"]),
                    "tunnel_name": str(res.get("name") or clean_name),
                    "node_id": int(nid),
                    "public_address": pub,
                }
            last_err = SakuraApiError("樱花未确认隧道创建成功，请稍后重试")
        except SakuraApiError as e:
            last_err = e
            # 指定单个节点时不跨节点乱建，直接把该节点的真实原因（实名/上限/满载等）告诉用户
            if int(node_id or 0) > 0:
                raise
            continue
    raise last_err or SakuraApiError("自动创建隧道失败，请稍后重试或到樱花官网手动创建")


def _pick_node_for_create(nmap, user_level, count=5):
    """挑选允许免费/当前用户等级创建、未离线、优先内地低延迟的节点。"""
    candidates = []
    for nid, n in nmap.items():
        try:
            flag = int(n.get("flag") or 0)
            vip = int(n.get("vip") or 0)
        except Exception:
            continue
        if not (flag & 4):        # 未允许创建（满载等）
            continue
        if flag & 512:            # 离线节点
            continue
        if vip > user_level:      # 需要更高用户组/VIP
            continue
        mainland = bool(flag & 8)
        game_ok = bool(flag & 2048) or ("多线" in str(n.get("name") or ""))
        # 熟人小群可落在普通内地节点；多线/允许公开游戏节点作为加分项但内地低延迟优先
        score = (0 if mainland else 1, 0 if game_ok else 1, str(n.get("name") or ""))
        candidates.append((score, nid))
    candidates.sort(key=lambda x: x[0])
    return [nid for _, nid in candidates[:max(1, count)]]


def resolve_and_prepare(token, local_port, preferred_id="", auto_create=True, node_id=0,
                        frpc_version="0.61.1", opener=None):
    """解析要用的隧道（优先指定 ID → 匹配本地端口的现有隧道 → 自动新建），并拉取可执行配置。

    返回 { tunnel_id, tunnel_name, public_address, config_text, created }，不返回 token。
    """
    token = str(token or "").strip()
    if not token:
        raise SakuraApiError("请先粘贴樱花「访问密钥」（在 natfrp.com 用户信息页一键复制）")
    local_port = int(local_port or 25565)

    raw_tunnels = api_request("/tunnels", token=token, opener=opener) or []
    if not isinstance(raw_tunnels, list):
        raw_tunnels = []

    valid = [t for t in raw_tunnels if isinstance(t, dict) and t.get("id") is not None
             and int(t.get("status") or 0) == 0 and t.get("type") == "tcp"]
    chosen = None

    # 1) 用户在界面明确选了某条已有隧道
    if str(preferred_id or "").strip():
        want = str(preferred_id).strip()
        for t in valid:
            if str(t["id"]) == want:
                chosen = t
                break
        # 若保存的旧 ID 已被用户删了，不报错，继续走自动匹配

    # 2) 自动匹配：本地端口一致且当前未被其他客户端占用（online=false 优先，避免 proxy conflict）
    if chosen is None:
        matched = [t for t in valid if int(t.get("local_port") or 0) == local_port]
        if matched:
            matched.sort(key=lambda t: (1 if t.get("online") else 0, 0 if str(t.get("name") or "").startswith("MCKaiFuTai") else 1))
            chosen = matched[0]

    created = False
    # 3) 没有可用隧道时，自动在可用节点上建一条 TCP 隧道
    if chosen is None:
        if not auto_create:
            raise SakuraApiError(f"你的樱花账号下还没有本地端口为 {local_port} 的 TCP 隧道，请在官网新建或勾选自动创建")
        info = api_request("/user/info", token=token, opener=opener) or {}
        grp = info.get("group") or {}
        try:
            user_level = int(grp.get("level") or 0)
        except Exception:
            user_level = 0
        nmap = _nodes_map(api_request("/nodes", token=token, opener=opener))

        if int(node_id or 0) > 0:
            node_order = [int(node_id)]
        else:
            node_order = _pick_node_for_create(nmap, user_level, count=5)
        if not node_order:
            raise SakuraApiError("暂时没有你可用的空闲节点，请稍后再试，或到樱花官网手动选一条隧道后在软件里点「读取我的隧道」选择")

        last_err = None
        for nid in node_order:
            try:
                res = api_request("/tunnels", token=token, method="POST", opener=opener, payload={
                    "name": f"MCKaiFuTai{local_port}",
                    "type": "tcp",
                    "node": int(nid),
                    "local_ip": "127.0.0.1",
                    "local_port": local_port,
                    "note": "Auto-created by MC KaiFuTai (game TCP)",
                })
                if isinstance(res, dict) and res.get("id") is not None:
                    chosen = {
                        "id": res["id"], "name": str(res.get("name") or f"MCKaiFuTai{local_port}"),
                        "local_port": local_port, "remote": str(res.get("remote") or ""), "node": int(nid),
                    }
                    created = True
                    break
                last_err = SakuraApiError("樱花未确认隧道创建成功，请稍后重试")
            except SakuraApiError as e:
                last_err = e
                continue
        if chosen is None:
            raise last_err or SakuraApiError("自动创建隧道失败，请到樱花官网手动建一条本地 25565 的 TCP 隧道后再试")

    tid = str(chosen["id"])
    cfg_text = api_request(
        "/tunnel/config", token=token, method="POST",
        payload={"query": tid, "frpc": str(frpc_version or "0.61.1")},
        raw_text=True, opener=opener,
    )

    # 解析公网地址：优先从返回的配置里拿 serverAddr + remotePort，最准确
    host = ""
    rport = ""
    if "\n" in cfg_text:
        try:
            import tomllib
            data = tomllib.loads(cfg_text)
            host = str(data.get("serverAddr") or data.get("server_addr") or "").strip()
            proxies = data.get("proxies") or []
            if isinstance(proxies, list) and proxies and isinstance(proxies[0], dict):
                rp = proxies[0].get("remotePort") or proxies[0].get("remote_port")
                if rp is not None and str(rp).isdigit():
                    rport = str(rp)
        except Exception:
            host = ""
            rport = ""
    if not host:
        m = re.search(r'(?m)^\s*(?:serverAddr|server_addr)\s*[=:]\s*"?([A-Za-z0-9.\-:]+)"?\s*$', cfg_text)
        if m:
            host = m.group(1).strip()
    if not rport:
        m = re.search(r'(?m)^\s*(?:remotePort|remote_port)\s*[=:]\s*"?(\d{1,5})"?', cfg_text)
        if m:
            rport = m.group(1)

    if not host:
        node_id_val = chosen.get("node")
        if node_id_val is not None:
            try:
                nmap2 = _nodes_map(api_request("/nodes", token=token, opener=opener))
                host = str(nmap2.get(int(node_id_val), {}).get("host") or "").strip()
            except Exception:
                host = ""
    # 公网地址只接受干净的域名/IP 与合法端口，防止异常配置文本拼入控制字符
    host = str(host or "").strip()
    rport = str(rport or "").strip()
    if host and not re.match(r"^[A-Za-z0-9.\-]+$", host):
        host = ""
    if rport and (not rport.isdigit() or not (1 <= int(rport) <= 65535)):
        rport = ""
    pub = f"{host}:{rport}" if host and rport else ""

    return {
        "tunnel_id": tid,
        "tunnel_name": str(chosen.get("name") or tid),
        "public_address": pub,
        "config_text": cfg_text,
        "created": created,
    }
