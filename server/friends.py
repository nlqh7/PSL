# -*- coding: utf-8 -*-
"""零自有服务器的好友系统（路线 A）。

能力边界（诚实设计，不伪装成 QQ 式云服务）：
- 好友关系与备注只保存在本机 data/friends.json，不上传任何第三方服务器。
- 「加好友」通过好友口令（PSLF1.xxx.crc）或直接地址/群聊邀请文字互换，解决 NAT 后双方不知道对方公网入口的问题。
  （MC 服主从日志里看到的隧道连接源 IP 是本地回环/节点 IP，拿不到好友真实公网入口，因此必须靠口令互加。）
- 「好友在不在、开没开服、几个人在线」借用好友自己的樱花隧道 + MC 原生 Server List Ping（TCP 状态查询）
  实时探测：不需要 MC 服务端开启 enable-query，也不需要任何公网中间服务器。
- 口令只包含昵称、可选游戏 ID 与连接地址，绝不含樱花密钥或任何密码。

分层职责：本模块只管数据、协议与探测逻辑，不含 HTTP 路由（路由薄封装在 server/web.py）。
"""
from __future__ import annotations

import base64
import concurrent.futures
import hmac
import ipaddress
import json
import re
import socket
import struct
import threading
import time
import uuid
import zlib
from pathlib import Path

from .config import BASE, _atomic_write_text
from .props import read_props
from . import sakura_api, tunnel

CFG_FILE = BASE / "data" / "friends.json"

CODE_PREFIX = "PSLF1"
MAX_FRIENDS = 60
MAX_INPUT_LEN = 8192
MAX_CODE_LEN = 4096
MAX_PING_BYTES = 256 * 1024  # 256KB，防超大包撑内存
DEFAULT_MC_PORT = 25565
PROBE_CACHE_TTL = 12.0
PROBE_TIMEOUT = 3.0
MY_TUN_CACHE_TTL = 180.0

_MC_ID_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
_CODE_SEARCH_RE = re.compile(r"PSLF1\.[A-Za-z0-9_-]+\.[0-9a-fA-F]{8}", re.IGNORECASE)
_ADDR_IN_TEXT_RE = re.compile(
    r"\[[0-9A-Fa-f:.]+\](?::\d{1,5})?"
    r"|(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?::\d{1,5})?"
    r"|\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}(?::\d{1,5})?"
)

_STORE_LOCK = threading.RLock()
_PROBE_CACHE = {}          # "host|port" -> (ts, result_dict)
_PROBE_RUN_LOCK = threading.Lock()
_MY_TUN_CACHE = {"ts": 0.0, "token_fp": "", "items": []}
_MY_TUN_LOCK = threading.Lock()
_MY_FETCH_THREADING = False


class FriendInputError(ValueError):
    """可直接展示给用户的中文输入错误。"""


# ---------------------------------------------------------------------------
# 基础清洗与地址校验
# ---------------------------------------------------------------------------

def clean_name(v, fallback: str = "") -> str:
    s = str(v or "")
    s = "".join(ch for ch in s if ch.isprintable() and ch not in ("\r", "\n", "\t"))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:24] if s else fallback


def clean_mc_id(v, *, strict: bool = True) -> str:
    s = str(v or "").strip()
    if not s:
        return ""
    if _MC_ID_RE.match(s):
        return s
    if strict:
        raise FriendInputError("游戏 ID 只能由字母、数字和下划线组成（1–16 位），填 MC 启动器里的名字，别填中文昵称")
    return ""


def _is_valid_host(host: str) -> bool:
    h = (host or "").strip()
    if not h or len(h) > 253:
        return False
    if ":" in h:
        try:
            ip = ipaddress.IPv6Address(h)
            return not ip.is_unspecified and not ip.is_multicast
        except Exception:
            return False
    try:
        ip = ipaddress.IPv4Address(h)
        return not ip.is_unspecified and not ip.is_multicast
    except Exception:
        pass
    if re.match(r"^\d+(\.\d+){3}$", h):
        return False  # 形似 IPv4 但段值超限，拒绝当域名混过去
    return bool(_DOMAIN_RE.match(h))


def parse_host_port(s, default_port: int = DEFAULT_MC_PORT):
    """解析 host[:port]（支持域名、IPv4、[IPv6]），严格拒绝 http://、路径、空格与控制字符。返回 (host, port)。"""
    raw = str(s or "").strip().strip("`'\"").strip()
    if not raw:
        raise FriendInputError("地址不能为空")
    if len(raw) > 300 or any(ch.isspace() for ch in raw) or any(ord(ch) < 32 for ch in raw):
        raise FriendInputError("地址里不能有空白或换行，请检查是否多粘了文字")
    if "://" in raw or "/" in raw or "@" in raw or "\\" in raw:
        raise FriendInputError("请填服务器地址（IP:端口）或好友口令，不要带 http:// 或网页路径")
    host = ""
    port = int(default_port or DEFAULT_MC_PORT)
    if raw.startswith("["):
        m = re.fullmatch(r"\[([0-9A-Fa-f:.]+)\](?::(\d{1,5}))?", raw)
        if not m:
            raise FriendInputError("IPv6 地址格式不正确（正确写法如 [::1]:25565）")
        host = m.group(1)
        if m.group(2):
            port = int(m.group(2))
    else:
        if raw.count(":") > 1:
            raise FriendInputError("IPv6 地址请用方括号包起来再写端口，例如 [地址]:25565")
        if ":" in raw:
            host, p = raw.rsplit(":", 1)
            if not p.isdigit():
                raise FriendInputError(f"端口号「{p}」不是数字，请检查地址")
            port = int(p)
        else:
            host = raw
    if not port or port < 1 or port > 65535:
        raise FriendInputError("端口必须在 1–65535 之间")
    if not _is_valid_host(host):
        raise FriendInputError(f"服务器地址「{host}」格式不正确，请核对后再填")
    return host, int(port)


def format_addr(host: str, port: int) -> str:
    return f"[{host}]:{int(port)}" if ":" in host else f"{host}:{int(port)}"


# ---------------------------------------------------------------------------
# 好友口令编解码（PSLF1.<base64url>.<crc32hex>，纯名片不含任何密码）
# ---------------------------------------------------------------------------

def make_code(name: str, mc_id: str, address: str, scope: str = "public") -> str:
    host, port = parse_host_port(address)
    payload = {
        "v": 1,
        "n": clean_name(name, "好友"),
        "a": format_addr(host, port),
        "s": "lan" if scope == "lan" else "public",
    }
    mid = clean_mc_id(mc_id, strict=False)
    if mid:
        payload["m"] = mid
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    crc = f"{zlib.crc32(raw) & 0xffffffff:08x}"
    return f"{CODE_PREFIX}.{body}.{crc}"


def decode_friend_code(code: str) -> dict:
    s = str(code or "").strip()
    if not s or len(s) > MAX_CODE_LEN:
        raise FriendInputError("好友口令为空或太长，请让对方重新点「复制我的口令」")
    parts = s.split(".")
    if len(parts) != 3 or parts[0].upper() != CODE_PREFIX:
        raise FriendInputError("好友口令格式不完整，正确格式以 PSLF1. 开头")
    body, crc = parts[1], parts[2].lower()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", body) or not re.fullmatch(r"[0-9a-f]{8}", crc):
        raise FriendInputError("好友口令含有非法字符或已截断，请完整复制后再发一次")
    try:
        raw = base64.b64decode(body + "=" * (-len(body) % 4), altchars=b"-_", validate=True)
    except Exception:
        raise FriendInputError("好友口令编码损坏，可能复制时漏了字符，请重新复制完整口令")
    if not raw or len(raw) > 3072:
        raise FriendInputError("好友口令长度异常")
    if not hmac.compare_digest(f"{zlib.crc32(raw) & 0xffffffff:08x}", crc):
        raise FriendInputError("口令校验没通过（复制时漏字或多了字），请让对方重新复制一次完整口令")
    try:
        d = json.loads(raw.decode("utf-8"))
    except Exception:
        raise FriendInputError("好友口令内容无法读取，请让对方重新生成口令")
    if not isinstance(d, dict) or d.get("v") != 1:
        raise FriendInputError("好友口令版本不受支持，请更新 PSL 后重试")
    host, port = parse_host_port(str(d.get("a") or ""))
    scope = "lan" if d.get("s") == "lan" else "public"
    return {
        "name": clean_name(d.get("n"), ""),
        "mc_id": clean_mc_id(d.get("m") or "", strict=True),
        "host": host,
        "port": port,
        "address": format_addr(host, port),
        "scope": scope,
    }


def parse_friend_input(text: str) -> dict:
    """统一入口：支持好友口令、纯 host:port，或整段群聊邀请文字（自动提取其中的口令/地址）。"""
    s = str(text or "").strip()
    if not s:
        raise FriendInputError("请粘贴朋友发给你的好友口令或服务器地址")
    if len(s) > MAX_INPUT_LEN:
        raise FriendInputError("粘贴的内容太长了，请只复制口令或地址那一行")
    m = _CODE_SEARCH_RE.search(s)
    if m:
        return decode_friend_code(m.group(0))
    if s[:5].upper() == CODE_PREFIX:
        raise FriendInputError("好友口令不完整或校验没通过，请让对方重新点「复制我的口令」发你")

    clean = s.strip("`'\"").strip()
    try:
        host, port = parse_host_port(clean)
        return {"name": "", "mc_id": "", "host": host, "port": port,
                "address": format_addr(host, port), "scope": _guess_scope(host)}
    except FriendInputError:
        pass

    # 从整段邀请文案里按顺序找第一个合法地址（要求 IPv4 四段、IPv6 括号或带点的域名，避开「12:30」等时间串）
    for cand in _ADDR_IN_TEXT_RE.findall(s):
        try:
            host, port = parse_host_port(cand)
        except FriendInputError:
            continue
        return {"name": "", "mc_id": "", "host": host, "port": port,
                "address": format_addr(host, port), "scope": _guess_scope(host)}
    raise FriendInputError("没认出好友口令或服务器地址，让对方点「复制我的口令」发给你最省事")


def _guess_scope(host: str) -> str:
    h = (host or "").lower()
    if h == "localhost" or h.endswith(".local") or h.endswith(".lan"):
        return "lan"
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return "public"
    # 100.64.0.0/10 CGNAT（Tailscale/ZeroTier 常见）算局域网/组网段
    if isinstance(ip, ipaddress.IPv4Address) and re.match(r"^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.", h):
        return "lan"
    if ip.is_private or ip.is_loopback or ip.is_link_local:
        return "lan" if not ip.is_global else "public"
    return "public"


# ---------------------------------------------------------------------------
# 本地存储（原子写入 + 并发锁）
# ---------------------------------------------------------------------------

def _default_store() -> dict:
    return {"version": 1, "my": {"nickname": "", "mc_id": ""}, "friends": []}


def _sanitize_friend_item(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    try:
        host, port = parse_host_port(str(raw.get("host") or ""), int(raw.get("port") or DEFAULT_MC_PORT))
    except Exception:
        return None
    fid = str(raw.get("id") or "")[:32]
    if not fid:
        fid = "f_" + uuid.uuid4().hex[:10]
    scope = "lan" if raw.get("scope") == "lan" else "public"
    return {
        "id": fid,
        "name": clean_name(raw.get("name"), "") or host[:24],
        "mc_id": clean_mc_id(raw.get("mc_id") or "", strict=False),
        "host": host,
        "port": int(port),
        "address": format_addr(host, int(port)),
        "scope": scope,
        "added_at": float(raw.get("added_at") or time.time()),
    }


def _load_store() -> dict:
    with _STORE_LOCK:
        if not CFG_FILE.exists():
            return _default_store()
        try:
            d = json.loads(Path(CFG_FILE).read_text(encoding="utf-8"))
        except Exception:
            return _default_store()
        if not isinstance(d, dict):
            return _default_store()
        my = d.get("my") if isinstance(d.get("my"), dict) else {}
        out = _default_store()
        out["my"] = {
            "nickname": clean_name(my.get("nickname"), ""),
            "mc_id": clean_mc_id(my.get("mc_id") or "", strict=False),
        }
        seen_ids = set()
        seen_addr = set()
        for item in (d.get("friends") or []):
            f = _sanitize_friend_item(item)
            if not f:
                continue
            key = (f["host"].lower(), f["port"])
            if f["id"] in seen_ids or key in seen_addr:
                continue
            seen_ids.add(f["id"])
            seen_addr.add(key)
            out["friends"].append(f)
            if len(out["friends"]) >= MAX_FRIENDS:
                break
        return out


def _save_store(st: dict) -> None:
    with _STORE_LOCK:
        Path(CFG_FILE).parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(Path(CFG_FILE), json.dumps(st, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# MC 原生 Server List Ping（TCP 状态查询，无需 enable-query）
# ---------------------------------------------------------------------------

def _encode_varint(n: int) -> bytes:
    n &= 0xFFFFFFFF if n < 0 else n
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _read_varint_stream(sock) -> int:
    num = 0
    shift = 0
    for _ in range(5):
        b = sock.recv(1)
        if not b:
            raise ConnectionError("连接被关闭")
        val = b[0]
        num |= (val & 0x7F) << shift
        if not (val & 0x80):
            return num
        shift += 7
    raise ValueError("VarInt 超长")


def _read_exact(sock, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("连接被提前关闭")
        buf.extend(chunk)
    return bytes(buf)


def _decode_varint_buf(buf: bytes, pos: int):
    num = 0
    shift = 0
    for i in range(5):
        if pos + i >= len(buf):
            raise ValueError("VarInt 截断")
        val = buf[pos + i]
        num |= (val & 0x7F) << shift
        if not (val & 0x80):
            return num, pos + i + 1
        shift += 7
    raise ValueError("VarInt 超长")


def _chat_to_text(obj) -> str:
    if obj is None:
        return ""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, list):
        return "".join(_chat_to_text(x) for x in obj)
    if isinstance(obj, dict):
        s = str(obj.get("text") or "")
        if not s and obj.get("translate"):
            s = str(obj.get("translate"))
        extra = obj.get("extra")
        if extra:
            s += _chat_to_text(extra)
        return s
    return str(obj)


def _clean_motd(desc) -> str:
    s = _chat_to_text(desc)
    s = re.sub(r"§.", "", s)
    s = re.sub(r"[\r\n\t]+", " ", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s[:80]


def _ping_err_reason(kind: str) -> str:
    return {
        "dns": "域名解析失败（检查地址有没有抄错）",
        "timeout": "连接超时（对方隧道可能没开、端口不对，或 MC 服务端未启动）",
        "refused": "连接被拒绝（对方服务端没在监听，或隧道没开启）",
        "not_mc": "端口能连上但不是标准 MC 状态（可能填错了端口）",
    }.get(kind, "暂时连不上（对方未开服或当前网络不通）")


def ping_mc_server(host: str, port: int, timeout: float = PROBE_TIMEOUT) -> dict:
    """执行一次标准 MC Java 状态握手（Handshake nextState=1 + StatusRequest 0x00），解析 StatusResponse JSON。"""
    t0 = time.monotonic()
    try:
        port = int(port)
        sock = socket.create_connection((host, int(port)), timeout=timeout)
        try:
            sock.settimeout(timeout)
            hb = host.encode("utf-8")
            hs_body = (
                _encode_varint(0x00)
                + _encode_varint(-1)  # protocol version -1：状态查询阶段服务端不校验客户端游戏版本
                + _encode_varint(len(hb)) + hb
                + struct.pack(">H", int(port))
                + _encode_varint(1)   # next state = 1 (STATUS)
            )
            sock.sendall(_encode_varint(len(hs_body)) + hs_body + b"\x01\x00")
            pkt_len = _read_varint_stream(sock)
            if pkt_len <= 0 or pkt_len > MAX_PING_BYTES:
                raise ValueError(f"非法状态包长度 {pkt_len}")
            buf = _read_exact(sock, pkt_len)
            pid, pos = _decode_varint_buf(buf, 0)
            if pid != 0:
                raise ValueError(f"非状态响应包 id={pid}")
            jlen, pos = _decode_varint_buf(buf, pos)
            if jlen <= 0 or pos + jlen > len(buf):
                raise ValueError("JSON 长度越界")
            data = json.loads(buf[pos:pos + jlen].decode("utf-8", errors="replace"))
            if not isinstance(data, dict):
                raise ValueError("状态响应不是对象")
        finally:
            sock.close()

        latency = max(1, int(round((time.monotonic() - t0) * 1000)))
        players = data.get("players") if isinstance(data.get("players"), dict) else {}
        ver = data.get("version") if isinstance(data.get("version"), dict) else {}
        sample = []
        for it in (players.get("sample") or [])[:5] if isinstance(players.get("sample"), list) else []:
            if isinstance(it, dict):
                nm = clean_mc_id(it.get("name") or "", strict=False)
                if nm:
                    sample.append(nm)
        try:
            pon = int(players.get("online") or 0)
        except Exception:
            pon = 0
        try:
            pmax = int(players.get("max") or 0)
        except Exception:
            pmax = 0
        return {
            "online": True,
            "latency_ms": latency,
            "players_online": max(0, pon),
            "players_max": max(0, pmax),
            "version": str(ver.get("name") or "")[:60],
            "motd": _clean_motd(data.get("description")),
            "sample": sample,
            "reason": "",
            "checked_at": time.time(),
        }
    except socket.gaierror:
        kind = "dns"
    except (socket.timeout, TimeoutError):
        kind = "timeout"
    except ConnectionRefusedError:
        kind = "refused"
    except (ValueError, KeyError, json.JSONDecodeError):
        kind = "not_mc"
    except Exception:
        kind = "offline"
    return {
        "online": False,
        "latency_ms": max(1, int(round((time.monotonic() - t0) * 1000))),
        "players_online": 0,
        "players_max": 0,
        "version": "",
        "motd": "",
        "sample": [],
        "err_kind": kind,
        "reason": _ping_err_reason(kind),
        "checked_at": time.time(),
    }


def probe_friends(force: bool = False, timeout: float = PROBE_TIMEOUT, cache_ttl: float = PROBE_CACHE_TTL) -> dict:
    """并发探测所有好友（同一 host:port 只探一次；短 TTL 缓存 + 非阻塞防重入，手动强制刷新与轮询不叠加）。"""
    st = _load_store()
    groups = {}
    for f in st["friends"]:
        key = f"{f['host'].lower()}|{f['port']}"
        groups.setdefault(key, {"host": f["host"], "port": f["port"], "fids": []})["fids"].append(f["id"])

    now = time.monotonic()
    todo = []
    for key, g in groups.items():
        cached = _PROBE_CACHE.get(key)
        if force or not cached or (now - cached[0]) > cache_ttl:
            todo.append((key, g))

    acquired = False
    if todo:
        acquired = _PROBE_RUN_LOCK.acquire(blocking=False)
        if not acquired:
            return _states_response(st["friends"], probing=True)

    try:
        if todo:
            results = {}
            workers = max(1, min(8, len(todo)))
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="psl-friend-ping")
            try:
                fut_map = {pool.submit(ping_mc_server, g["host"], g["port"], timeout): (key, g) for key, g in todo}
                done, not_done = concurrent.futures.wait(fut_map.keys(), timeout=timeout + 2.5)
                for fut in done:
                    key, _g = fut_map[fut]
                    try:
                        res = fut.result(timeout=0.2)
                    except Exception:
                        res = {"online": False, "err_kind": "offline", "reason": _ping_err_reason("offline"),
                               "latency_ms": 0, "players_online": 0, "players_max": 0, "version": "", "motd": "", "sample": [],
                               "checked_at": time.time()}
                    results[key] = res
                for fut in not_done:
                    key, _g = fut_map[fut]
                    results[key] = {
                        "online": False, "err_kind": "timeout", "reason": _ping_err_reason("timeout"),
                        "latency_ms": int(timeout * 1000), "players_online": 0, "players_max": 0,
                        "version": "", "motd": "", "sample": [], "checked_at": time.time(),
                    }
                    fut.cancel()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            stamp = time.monotonic()
            for key, res in results.items():
                _PROBE_CACHE[key] = (stamp, res)
    finally:
        if acquired:
            _PROBE_RUN_LOCK.release()

    return _states_response(st["friends"], probing=False)


def _states_response(friends: list, probing: bool = False) -> dict:
    states = {}
    now = time.monotonic()
    for f in friends:
        key = f"{f['host'].lower()}|{f['port']}"
        cached = _PROBE_CACHE.get(key)
        if cached:
            st = dict(cached[1])
            st["cached"] = (now - cached[0]) >= 1.0
            states[f["id"]] = st
        else:
            states[f["id"]] = {"online": None, "pending": True, "checked_at": 0}
    return {"ok": True, "states": states, "checked_at": time.time(), "probing": bool(probing)}


def cached_states_for(friends: list) -> dict:
    return _states_response(friends, probing=False)["states"]


# ---------------------------------------------------------------------------
# 好友增删改与我的名片
# ---------------------------------------------------------------------------

def _active_account_name() -> str:
    """读取当前 PSL 激活账号的游戏名作为默认昵称（测试环境可 mock 此函数避免碰真实账号文件）。"""
    try:
        from . import accounts
        d = accounts.list_accounts() or {}
        accs = d.get("accounts") or []
        aid = d.get("active_id") or ""
        for a in accs:
            if a.get("id") == aid and a.get("name"):
                return str(a.get("name"))
        if accs and accs[0].get("name"):
            return str(accs[0].get("name"))
    except Exception:
        pass
    return ""


def add_friend(body: dict) -> dict:
    body = body if isinstance(body, dict) else {}
    try:
        parsed = parse_friend_input(body.get("text") or "")
    except FriendInputError as e:
        return {"ok": False, "error": str(e)}
    override_name = clean_name(body.get("name"), "")
    final_name = override_name or parsed["name"] or parsed["host"][:24]
    final_mc = parsed.get("mc_id") or ""

    with _STORE_LOCK:
        st = _load_store()
        key = (parsed["host"].lower(), parsed["port"])
        for f in st["friends"]:
            if (f["host"].lower(), f["port"]) == key:
                # 同地址去重：若新口令带了昵称/游戏 ID 则顺手更新名片，不新增重复行
                changed = False
                if parsed["name"] and f["name"] != parsed["name"]:
                    f["name"] = parsed["name"]
                    changed = True
                if override_name and f["name"] != override_name:
                    f["name"] = override_name
                    changed = True
                if final_mc and f["mc_id"] != final_mc:
                    f["mc_id"] = final_mc
                    changed = True
                if parsed.get("scope") and f["scope"] != parsed["scope"]:
                    f["scope"] = parsed["scope"]
                    changed = True
                if changed:
                    _save_store(st)
                return {"ok": True, "already": True, "updated": changed, "friend": dict(f),
                        "message": f"「{f['name']}」已在好友列表里" + ("，已更新名片信息" if changed else "")}

        if len(st["friends"]) >= MAX_FRIENDS:
            return {"ok": False, "error": f"好友最多添加 {MAX_FRIENDS} 位，先移除不再联系的好友吧"}
        fid = "f_" + uuid.uuid4().hex[:10]
        item = {
            "id": fid,
            "name": clean_name(final_name, parsed["host"][:24]),
            "mc_id": final_mc,
            "host": parsed["host"],
            "port": int(parsed["port"]),
            "scope": parsed.get("scope") or "public",
            "added_at": time.time(),
        }
        item["address"] = format_addr(item["host"], item["port"])
        st["friends"].append(item)
        _save_store(st)
    return {"ok": True, "already": False, "friend": dict(item), "message": f"已添加好友「{item['name']}」"}


def update_friend(body: dict) -> dict:
    body = body if isinstance(body, dict) else {}
    fid = str(body.get("id") or "")
    name = clean_name(body.get("name"), "")
    if not name:
        return {"ok": False, "error": "备注昵称不能为空"}
    try:
        mc_id = clean_mc_id(body.get("mc_id") or "", strict=True)
    except FriendInputError as e:
        return {"ok": False, "error": str(e)}
    with _STORE_LOCK:
        st = _load_store()
        for f in st["friends"]:
            if f["id"] == fid:
                f["name"] = name
                f["mc_id"] = mc_id
                _save_store(st)
                return {"ok": True, "friend": dict(f), "message": "好友信息已保存"}
    return {"ok": False, "error": "找不到这位好友，可能已经被移除了"}


def remove_friend(body: dict) -> dict:
    fid = str((body or {}).get("id") or "")
    with _STORE_LOCK:
        st = _load_store()
        new_list = [f for f in st["friends"] if f["id"] != fid]
        if len(new_list) == len(st["friends"]):
            return {"ok": True, "removed": False}
        st["friends"] = new_list
        _save_store(st)
    return {"ok": True, "removed": True, "message": "已从好友列表移除（不会影响对方的好友列表）"}


def _lan_fallback(mgr):
    try:
        items = mgr.addresses() or []
    except Exception:
        items = []
    if isinstance(items, dict):
        items = items.get("addresses") or items.get("list") or []
    lan = [a for a in items if isinstance(a, dict) and a.get("ip")
           and a.get("scope") != "virtual"
           and not str(a["ip"]).startswith("127.") and not str(a["ip"]).startswith("169.254.")]
    primary = next((a for a in lan if a.get("primary")), lan[0] if lan else None)
    if not primary:
        return "", ""
    port = int(primary.get("port") or DEFAULT_MC_PORT)
    return f"{primary['ip']}:{port}", "局域网地址（只适合连同一个 Wi-Fi 的朋友）"


def _resolve_my_address(mgr, allow_network: bool = False):
    """三级优先级返回 (addr, scope, source_label, tunnel_running)：
    1) 当前正在运行的隧道公网地址；
    2) 已选樱花隧道在云端的固定公网地址（隧道没开也能先发给朋友保存）；
    3) 局域网地址（明确标注仅同 Wi-Fi 可用）。
    """
    try:
        ts = tunnel.status() or {}
    except Exception:
        ts = {}
    if ts.get("state") == "running" and ts.get("public_address"):
        return str(ts["public_address"]), "public", "隧道已开启，朋友现在就能连", True

    try:
        cfg = tunnel.load_config() or {}
    except Exception:
        cfg = {}
    provider = str(cfg.get("provider") or "sakura")
    token = str(cfg.get("token") or "").strip()
    proxy_id = str(cfg.get("proxy_id") or "").strip()
    local_port = int((ts.get("security") or {}).get("local_port") or DEFAULT_MC_PORT)

    if provider == "sakura" and token and proxy_id:
        items = _get_cached_sakura_tunnels(token, local_port, allow_network=allow_network)
        match = next((t for t in items if str(t.get("id")) == proxy_id and t.get("public_address")), None)
        if match:
            running_hint = "隧道已开启，朋友现在就能连" if match.get("online") else "已取到樱花固定地址（开启上方隧道后朋友可进）"
            return str(match["public_address"]), "public", running_hint, bool(match.get("online"))

    lan_addr, lan_label = _lan_fallback(mgr)
    if lan_addr:
        return lan_addr, "lan", lan_label, False
    return "", "", "尚未找到可用的连接地址", False


def _get_cached_sakura_tunnels(token: str, local_port: int, allow_network: bool = False) -> list:
    fp = f"{zlib.crc32(token.encode('utf-8')) & 0xffffffff:08x}"
    with _MY_TUN_LOCK:
        fresh = (_MY_TUN_CACHE["token_fp"] == fp
                 and time.monotonic() - _MY_TUN_CACHE["ts"] < MY_TUN_CACHE_TTL)
        if fresh or not allow_network:
            return list(_MY_TUN_CACHE["items"]) if _MY_TUN_CACHE["token_fp"] == fp else []

    items = _fetch_sakura_tunnels_fast(token, timeout=4.0)
    if items is not None:
        with _MY_TUN_LOCK:
            _MY_TUN_CACHE.update({"ts": time.monotonic(), "token_fp": fp, "items": items})
        return items
    with _MY_TUN_LOCK:
        return list(_MY_TUN_CACHE["items"]) if _MY_TUN_CACHE["token_fp"] == fp else []


def _fetch_sakura_tunnels_fast(token: str, timeout: float = 4.0):
    """并发拉 /nodes 与 /tunnels（跳过不需要的 /user/info，各 4s 超时，整体最坏 ~4.5s），失败返回 None。"""
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="psl-my-tun") as pool:
            f_nodes = pool.submit(sakura_api.api_request, "/nodes", token=token, timeout=timeout)
            f_tuns = pool.submit(sakura_api.api_request, "/tunnels", token=token, timeout=timeout)
            nmap = sakura_api._nodes_map(f_nodes.result(timeout=timeout + 1.5))
            raw_t = f_tuns.result(timeout=timeout + 1.5)
        if not isinstance(raw_t, list):
            return []
        out = []
        for t in raw_t:
            if not isinstance(t, dict) or t.get("id") is None:
                continue
            try:
                if int(t.get("status") or 0) != 0 or str(t.get("type") or "") != "tcp":
                    continue
            except Exception:
                continue
            out.append({
                "id": str(t["id"]),
                "name": str(t.get("name") or ("隧道 " + str(t["id"]))),
                "public_address": sakura_api._tunnel_public_addr(t, nmap),
                "online": bool(t.get("online")),
            })
        return out
    except Exception:
        return None


def _local_security(mgr) -> dict:
    white_list = False
    server_running = False
    try:
        pr = read_props(mgr.server_dir()) or {}
        white_list = str(pr.get("white-list", "false")).lower() == "true"
    except Exception:
        pass
    try:
        server_running = bool(mgr.is_running())
    except Exception:
        pass
    return {"white_list": white_list, "server_running": server_running}


def my_card_payload(mgr, allow_network: bool = False) -> dict:
    with _STORE_LOCK:
        st = _load_store()
    my = st["my"]
    acc_name = clean_name(_active_account_name(), "")
    nickname = my.get("nickname") or acc_name or "我的服务器"
    mc_id = my.get("mc_id") or (acc_name if clean_mc_id(acc_name, strict=False) else "")
    addr, scope, label, tun_running = _resolve_my_address(mgr, allow_network=allow_network)
    code = ""
    if addr:
        try:
            code = make_code(nickname, mc_id, addr, scope)
        except Exception:
            code = ""
    return {
        "nickname": nickname,
        "nickname_custom": bool(my.get("nickname")),
        "mc_id": mc_id,
        "address": addr,
        "scope": scope,
        "source_label": label,
        "tunnel_running": bool(tun_running or scope == "public" and label.startswith("隧道已开启")),
        "code": code,
        "addr_ready": bool(code),
    }


def snapshot(mgr) -> dict:
    with _STORE_LOCK:
        st = _load_store()
    friends = [dict(f) for f in st["friends"]]
    return {
        "ok": True,
        "friends": friends,
        "my": my_card_payload(mgr, allow_network=False),
        **_local_security(mgr),
        "states": cached_states_for(friends),
        "max_friends": MAX_FRIENDS,
        "probe_ttl": int(PROBE_CACHE_TTL),
    }


def save_my_profile(mgr, body: dict) -> dict:
    body = body if isinstance(body, dict) else {}
    nickname = clean_name(body.get("nickname"), "")
    try:
        mc_id = clean_mc_id(body.get("mc_id") or "", strict=True)
    except FriendInputError as e:
        return {"ok": False, "error": str(e)}
    with _STORE_LOCK:
        st = _load_store()
        st["my"] = {"nickname": nickname, "mc_id": mc_id}
        _save_store(st)
    # 改完昵称立即作废地址无关项重新生成口令（地址用最新缓存，不强制打樱花 API 以保秒回）
    my = my_card_payload(mgr, allow_network=False)
    return {"ok": True, "my": my, "message": "我的名片已保存，之后复制口令就会带上新昵称"}
