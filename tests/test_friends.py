# -*- coding: utf-8 -*-
"""好友系统（server/friends.py + web.py 路由）隔离测试。

隔离红线：
- 导入 server 前先把 LOCALAPPDATA 指到临时目录；friends.CFG_FILE / tunnel.CFG_FILE 全指临时文件；
- friends._active_account_name 固定 mock，绝不读取真实 accounts.json；
- 白名单用 FakeMgr 写临时 server_dir/whitelist.json，绝不碰真实服；
- MC 协议测试使用本地真实 TCP socket 假服务端，按标准 VarInt 帧收发握手与状态包。
"""
import base64
import http.client
import json
import os
import re
import socket
import socketserver
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="psl_friends_test_"))
os.environ["LOCALAPPDATA"] = str(TMP / "LocalAppData")
os.environ["APPDATA"] = str(TMP / "AppDataRoaming")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from server import friends, tunnel, web  # noqa: E402
from server.config import _atomic_write_text  # noqa: E402

friends.CFG_FILE = TMP / "data" / "friends.json"
tunnel.CFG_FILE = TMP / "data" / "tunnel.json"
tunnel.WORK_DIR = TMP / "data" / "frp"
friends._active_account_name = lambda: "SteveHost"  # 隔离真实账号文件

SRV_DIR = TMP / "fake-server"
SRV_DIR.mkdir(parents=True, exist_ok=True)
(SRV_DIR / "server.properties").write_text("server-port=25565\nwhite-list=true\nonline-mode=false\n", encoding="utf-8")


class FakeMgr:
    def __init__(self):
        self.lan_items = [{"ip": "192.168.31.20", "port": 25565, "scope": "lan", "primary": True}]
        self.running = False
        self.wl_calls = []

    def server_dir(self):
        return SRV_DIR

    def is_running(self):
        return self.running

    def addresses(self):
        return list(self.lan_items)

    def add_whitelist(self, name):
        name = (name or "").strip()
        self.wl_calls.append(name)
        if not re.match(r"^[A-Za-z0-9_]{1,16}$", name):
            return {"ok": False, "error": "游戏 ID 格式不对"}
        wl_p = SRV_DIR / "whitelist.json"
        wl = json.loads(wl_p.read_text(encoding="utf-8")) if wl_p.exists() else []
        if any(x["name"].lower() == name.lower() for x in wl):
            return {"ok": False, "already": True, "error": f"{name} 已在白名单中"}
        wl.append({"uuid": "00000000-0000-0000-0000-000000000001", "name": name})
        wl_p.write_text(json.dumps(wl), encoding="utf-8")
        return {"ok": True, "reloaded": False, "msg": f"{name} 已写入白名单文件"}


def reset_state():
    if friends.CFG_FILE.exists():
        friends.CFG_FILE.unlink()
    friends._PROBE_CACHE.clear()
    friends._MY_TUN_CACHE.update({"ts": 0.0, "token_fp": "", "items": []})


def expect_input_err(fn, kw=""):
    try:
        fn()
    except friends.FriendInputError as e:
        if kw:
            assert kw in str(e), f"错误提示 {e} 未包含 {kw}"
        return str(e)
    raise AssertionError(f"期望抛出 FriendInputError({kw})，但没抛")


# ---------------------------------------------------------------------------
# 1. 口令编码/解码、防篡改与整段文字智能识别
# ---------------------------------------------------------------------------

def test_codes_and_parsing():
    code = friends.make_code("阿杰（房主）", "Steve_01", "cn-zj.sakurafrp.com:41001", "public")
    assert code.startswith("PSLF1.") and code.count(".") == 2
    d = friends.decode_friend_code(code)
    assert d["name"] == "阿杰（房主）" and d["mc_id"] == "Steve_01"
    assert d["address"] == "cn-zj.sakurafrp.com:41001" and d["scope"] == "public"

    # 篡改 body 一个字符 -> CRC 拒绝
    body_start = len("PSLF1.")
    body_mid = body_start + 6
    tampered_char = "A" if code[body_mid] != "A" else "B"
    tampered = code[:body_mid] + tampered_char + code[body_mid + 1:]
    expect_input_err(lambda: friends.decode_friend_code(tampered), "校验")
    # 截断与非法前缀
    expect_input_err(lambda: friends.decode_friend_code(code[:-5]))
    expect_input_err(lambda: friends.decode_friend_code("PSLF1.notbase64!.12345678"))

    # 超大合法 CRC payload 仍受长度限制
    big_raw = b"x" * 3500
    big_code = "PSLF1." + base64.urlsafe_b64encode(big_raw).decode("ascii").rstrip("=") + "." + f"{friends.zlib.crc32(big_raw) & 0xffffffff:08x}"
    expect_input_err(lambda: friends.decode_friend_code(big_code), "太长")

    # 直接粘贴整段分享文案（包含人类可读地址与口令）应优先认口令
    share_text = f"来和我一起 MC！服务器地址：cn-zj.sakurafrp.com:41001\n粘贴这段话就能加我为好友：\n{code}\n期待一起玩！"
    p = friends.parse_friend_input(share_text)
    assert p["name"] == "阿杰（房主）" and p["mc_id"] == "Steve_01" and p["port"] == 41001

    # 手写地址解析
    p6 = friends.parse_friend_input("[2001:db8::1]:25565")
    assert p6["host"] == "2001:db8::1" and p6["address"] == "[2001:db8::1]:25565"
    assert friends.make_code("v6", "", p6["address"], "public")
    pl = friends.parse_friend_input("`192.168.1.8`")
    assert pl["port"] == 25565 and pl["scope"] == "lan"
    pcgn = friends.parse_friend_input("100.64.3.9:25565")
    assert pcgn["scope"] == "lan"
    pd = friends.parse_friend_input("mc.example.com")
    assert pd["port"] == 25565 and pd["scope"] == "public"

    # 整段无口令邀请文字：避开时间 12:30 与版本号 1.20.1，精准抓 IPv4:port
    messy = "来服玩！版本 1.20.1，今晚 12:30 集合。服务器地址是 203.0.113.10:41001，记得先加白名单。"
    pm = friends.parse_friend_input(messy)
    assert pm["address"] == "203.0.113.10:41001", pm

    # 非法地址全部拒绝
    for bad in ["0.0.0.0:25565", "http://abc.com:25565", "abc.com:abc", "abc.com:70000",
                "abc.com:0", "999.999.1.1:25565", "a b.com:25565", "[::1"]:
        expect_input_err(lambda b=bad: friends.parse_host_port(b))
    expect_input_err(lambda: friends.parse_friend_input("这句话里没有地址 12:30 1.20.1"), "没认出")
    print("[OK] 1 口令编解码防篡改、整段文字提取与非法地址拒绝通过")


# ---------------------------------------------------------------------------
# 2. 好友增删改、去重与持久化
# ---------------------------------------------------------------------------

def test_crud_and_persistence():
    reset_state()
    c1 = friends.make_code("阿杰", "SteveAJ", "cn-zj.sakurafrp.com:41001", "public")
    r1 = friends.add_friend({"text": c1})
    assert r1["ok"] and not r1["already"]
    # 同地址重复添加不同备注口令 -> 去重更新，不新增行
    c1_b = friends.make_code("阿杰本尊", "SteveAJ", "cn-zj.sakurafrp.com:41001", "public")
    r2 = friends.add_friend({"text": c1_b})
    assert r2["ok"] and r2["already"] and r2["updated"]
    assert r2["friend"]["name"] == "阿杰本尊"
    st = friends._load_store()
    assert len(st["friends"]) == 1 and st["friends"][0]["mc_id"] == "SteveAJ"

    # 手动地址添加再被口令补齐游戏 ID
    r3 = friends.add_friend({"text": "192.168.31.50:25565"})
    assert r3["ok"] and r3["friend"]["mc_id"] == ""
    c3 = friends.make_code("宿舍小李", "XiaoLi_MC", "192.168.31.50:25565", "lan")
    r4 = friends.add_friend({"text": c3})
    assert r4["already"] and r4["friend"]["mc_id"] == "XiaoLi_MC"
    assert r4["friend"]["name"] == "宿舍小李" and r4["friend"]["scope"] == "lan"
    assert len(friends._load_store()["friends"]) == 2

    # update 校验：中文游戏 ID / 空昵称拒绝，合法修改持久化
    fid = r3["friend"]["id"]
    bad_u = friends.update_friend({"id": fid, "name": "宿舍小李", "mc_id": "中文ID"})
    assert not bad_u["ok"]
    assert not friends.update_friend({"id": fid, "name": "  ", "mc_id": ""})["ok"]
    ok_u = friends.update_friend({"id": fid, "name": "小李同学", "mc_id": "Li_2026"})
    assert ok_u["ok"] and ok_u["friend"]["name"] == "小李同学" and ok_u["friend"]["mc_id"] == "Li_2026"

    reloaded = friends._load_store()["friends"]
    assert len(reloaded) == 2 and any(x["mc_id"] == "Li_2026" for x in reloaded)

    assert friends.remove_friend({"id": "not_exist"})["ok"] and not friends.remove_friend({"id": "not_exist"})["removed"]
    assert friends.remove_friend({"id": fid})["removed"]
    assert len(friends._load_store()["friends"]) == 1

    # 损坏的 JSON 文件不崩溃
    friends.CFG_FILE.write_text("{broken json", encoding="utf-8")
    assert friends._load_store()["friends"] == []
    friends.CFG_FILE.unlink()
    print("[OK] 2 增删改去重、名片补齐、持久化与损坏容错通过")


# ---------------------------------------------------------------------------
# 3. 真实 TCP Server List Ping 协议测试
# ---------------------------------------------------------------------------

def _varint(n):
    return friends._encode_varint(n)


def _read_varint_stream(sock):
    shift = 0
    val = 0
    while True:
        b = sock.recv(1)
        if not b:
            raise OSError("EOF reading varint")
        val |= (b[0] & 0x7F) << shift
        if not (b[0] & 0x80):
            return val
        shift += 7
        if shift >= 35:
            raise OSError("varint too long")


def _read_exact(sock, n):
    out = bytearray()
    while len(out) < n:
        chunk = sock.recv(n - len(out))
        if not chunk:
            raise OSError("EOF reading body")
        out.extend(chunk)
    return bytes(out)


def _decode_varint_buf(buf, pos):
    shift = 0
    val = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


class _FakeMcHandler(socketserver.BaseRequestHandler):
    def handle(self):
        srv = self.server
        with srv.lock:
            srv.hits += 1
        try:
            self.request.settimeout(2.0)
            # 读 handshake frame
            n = _read_varint_stream(self.request)
            buf = _read_exact(self.request, n)
            pid, pos = _decode_varint_buf(buf, 0)
            assert pid == 0, f"handshake packet id 应为 0，实际 {pid}"
            _proto, pos = _decode_varint_buf(buf, pos)
            hlen, pos = _decode_varint_buf(buf, pos)
            hname = buf[pos:pos + hlen].decode("utf-8")
            pos += hlen
            hport = struct.unpack(">H", buf[pos:pos + 2])[0]
            pos += 2
            nstate, pos = _decode_varint_buf(buf, pos)
            assert nstate == 1 and hport == srv.server_address[1], (nstate, hport)

            # 读 status request（可能和 handshake 一起到达）
            sr = self.request.recv(2)
            assert sr == b"\x01\x00", sr

            if srv.mode == "silent":
                time.sleep(5.0)
                return
            if srv.mode == "garbage":
                # 完整 3 字节包体但 packet id = 5（非状态响应），应判为 not_mc 而非长度截断
                self.request.sendall(b"\x03\x05xyz")
                time.sleep(0.05)
                return

            payload_obj = {
                "version": {"name": "NeoForge 1.20.1", "protocol": 763},
                "players": {"max": 20, "online": 3, "sample": [
                    {"id": "11111111-1111-1111-1111-111111111111", "name": "Steve"},
                    {"id": "22222222-2222-2222-2222-222222222222", "name": "Alex"},
                    {"id": "x", "name": "坏名字!!"},
                ]},
                "description": {"text": "§a欢迎 ", "extra": [{"text": "来一起玩", "color": "gold"}, {"text": "\n第二行"}]},
            }
            jb = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
            body = _varint(0) + _varint(len(jb)) + jb
            self.request.sendall(_varint(len(body)) + body)
            time.sleep(0.03)
        except Exception as e:
            srv.errors.append(str(e))


class _FakeMcServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_fake_mc(mode="ok"):
    srv = _FakeMcServer(("127.0.0.1", 0), _FakeMcHandler)
    srv.mode = mode
    srv.hits = 0
    srv.lock = threading.Lock()
    srv.errors = []
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def test_ping_and_probe():
    reset_state()
    srv = start_fake_mc("ok")
    port = srv.server_address[1]
    r = friends.ping_mc_server("127.0.0.1", port, timeout=2.0)
    assert r["online"] is True, r
    assert r["players_online"] == 3 and r["players_max"] == 20
    assert r["version"] == "NeoForge 1.20.1"
    assert r["motd"] == "欢迎 来一起玩 第二行", repr(r["motd"])
    assert r["sample"] == ["Steve", "Alex"], r["sample"]
    assert r["latency_ms"] >= 1

    # 4 个好友指向同一地址 -> 批量探测只 ping 一次（并发去重 + 缓存）
    for i in range(4):
        friends.add_friend({"text": f"127.0.0.1:{port}"})
        # 模拟不同备注同地址也会被去重；这里直接测多 fid 共享同一 key 的缓存逻辑：构造 4 个不同 host 表达同一 loopback
    # 用不同主机字符串指向同一 socket（localhost 与 127.0.0.1 是不同 key，这里直接手工构造 4 个不同 fid 同 host/port 的内存测试）
    groups_test = [
        {"id": f"fid_{i}", "host": "127.0.0.1", "port": port} for i in range(4)
    ]
    # 临时给 _PROBE_CACHE 清空并手动 mock _load_store 返回 4 个同地址条目
    orig_load = friends._load_store
    friends._load_store = lambda: {"version": 1, "my": {"nickname": "", "mc_id": ""},
                                   "friends": [{**g, "name": "测", "address": f"127.0.0.1:{port}", "scope": "lan"} for g in groups_test]}
    try:
        friends._PROBE_CACHE.clear()
        srv.hits = 0
        pr = friends.probe_friends(force=True)
        assert len(pr["states"]) == 4 and all(v["online"] for v in pr["states"].values())
        assert srv.hits == 1, f"同地址 4 个好友应只 ping 1 次，实际 {srv.hits}"
        pr2 = friends.probe_friends(force=False)
        assert srv.hits == 1, f"TTL 内不应重复探测，hits={srv.hits}"
        pr3 = friends.probe_friends(force=True)
        assert srv.hits == 2, f"force=True 应立即重探，hits={srv.hits}"
    finally:
        friends._load_store = orig_load
        friends._PROBE_CACHE.clear()

    # 关服后连接拒绝 -> online=False 不抛异常
    srv.shutdown()
    srv.server_close()
    time.sleep(0.05)
    r_off = friends.ping_mc_server("127.0.0.1", port, timeout=1.0)
    assert r_off["online"] is False and r_off["reason"]

    # 不回包黑洞 -> timeout 类型按时返回（<2s）
    black = start_fake_mc("silent")
    bport = black.server_address[1]
    t0 = time.monotonic()
    r_to = friends.ping_mc_server("127.0.0.1", bport, timeout=0.4)
    dt = time.monotonic() - t0
    assert r_to["online"] is False and r_to["err_kind"] == "timeout" and dt < 2.0, (r_to, dt)
    black.shutdown()
    black.server_close()

    # 乱字节端口 -> not_mc 不抛异常
    gb = start_fake_mc("garbage")
    r_gb = friends.ping_mc_server("127.0.0.1", gb.server_address[1], timeout=1.0)
    assert r_gb["online"] is False and r_gb["err_kind"] == "not_mc", r_gb
    gb.shutdown()
    gb.server_close()
    assert not srv.errors, srv.errors
    print("[OK] 3 真实 TCP MC 状态握手帧解析、MOTD/sample 清洗、并发去重、缓存与超时通过")


# ---------------------------------------------------------------------------
# 4. 我的名片三级地址来源
# ---------------------------------------------------------------------------

def test_my_card_sources():
    reset_state()
    mgr = FakeMgr()
    orig_ts = tunnel.status
    orig_cfg = tunnel.load_config
    orig_fetch = friends._fetch_sakura_tunnels_fast
    try:
        # 来源 1：隧道正在 running -> 运行中公网地址优先
        tunnel.status = lambda: {"state": "running", "public_address": "pub.example.com:41001", "security": {"local_port": 25565}}
        my1 = friends.my_card_payload(mgr, allow_network=False)
        assert my1["address"] == "pub.example.com:41001" and my1["scope"] == "public" and my1["tunnel_running"]
        assert my1["nickname"] == "SteveHost" and my1["mc_id"] == "SteveHost"
        d1 = friends.decode_friend_code(my1["code"])
        assert d1["address"] == "pub.example.com:41001"

        # 来源 2：隧道未开，但已登录樱花且已选 proxy_id -> 从云端取该隧道固定 public_address
        tunnel.status = lambda: {"state": "off", "public_address": "", "security": {"local_port": 25565}}
        tunnel.load_config = lambda: {"provider": "sakura", "token": "sk_fake_unit", "proxy_id": "101"}
        fetch_calls = []

        def fake_fetch(token, timeout=4.0):
            fetch_calls.append((token, timeout))
            return [{"id": "101", "name": "家园服", "public_address": "zj6.natfrp.cloud:41001", "online": False}]

        friends._fetch_sakura_tunnels_fast = fake_fetch
        friends._MY_TUN_CACHE.update({"ts": 0.0, "token_fp": "", "items": []})
        my2 = friends.my_card_payload(mgr, allow_network=True)
        assert my2["address"] == "zj6.natfrp.cloud:41001" and my2["scope"] == "public"
        assert not my2["tunnel_running"] and "开启上方隧道后朋友可进" in my2["source_label"]
        # allow_network=False 直接命中刚缓存的结果，不再打网络
        my2b = friends.my_card_payload(mgr, allow_network=False)
        assert my2b["address"] == "zj6.natfrp.cloud:41001" and len(fetch_calls) == 1, fetch_calls

        # 来源 3：未登录樱花 -> 局域网地址兜底并标注 lan
        tunnel.load_config = lambda: {"provider": "sakura", "token": "", "proxy_id": ""}
        my3 = friends.my_card_payload(mgr, allow_network=True)
        assert my3["address"] == "192.168.31.20:25565" and my3["scope"] == "lan"
        assert my3["code"]

        # 完全无地址（虚拟网卡也没有、隧道没开）-> 明确不给坏口令
        mgr.lan_items = []
        my4 = friends.my_card_payload(mgr, allow_network=False)
        assert my4["address"] == "" and my4["code"] == "" and my4["addr_ready"] is False

        # 保存我的名片资料：非法 ID 拒绝、合法写入后口令带新资料
        bad = friends.save_my_profile(mgr, {"nickname": "老王", "mc_id": "太长太长的中文ID"})
        assert not bad["ok"]
        good = friends.save_my_profile(mgr, {"nickname": "老王", "mc_id": "LaoWang_99"})
        assert good["ok"] and good["my"]["nickname"] == "老王"
        mgr.lan_items = [{"ip": "192.168.31.20", "port": 25565, "scope": "lan", "primary": True}]
        my5 = friends.my_card_payload(mgr, allow_network=False)
        d5 = friends.decode_friend_code(my5["code"])
        assert d5["name"] == "老王" and d5["mc_id"] == "LaoWang_99"
    finally:
        tunnel.status = orig_ts
        tunnel.load_config = orig_cfg
        friends._fetch_sakura_tunnels_fast = orig_fetch
        friends._MY_TUN_CACHE.update({"ts": 0.0, "token_fp": "", "items": []})
    print("[OK] 4 我的口令三级地址来源（运行公网 > 樱花固定地址 > 局域网）与名片资料通过")


# ---------------------------------------------------------------------------
# 5. 真实 HTTP 路由 + 鉴权 + 白名单隔离联通
# ---------------------------------------------------------------------------

def test_http_routes():
    from http.server import ThreadingHTTPServer
    import urllib.request
    import urllib.error

    reset_state()
    mgr = FakeMgr()
    orig_mgr = web.MGR
    web.MGR = mgr
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"

    def req(method, path, payload=None, auth=True):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["X-MCSC-Token"] = web.WEB_TOKEN
        r = urllib.request.Request(base + path, data=(json.dumps(payload).encode("utf-8") if payload is not None else None),
                                   headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    try:
        st, _ = req("GET", "/api/friends", auth=False)
        assert st == 401, st
        st, g0 = req("GET", "/api/friends")
        assert st == 200 and g0["ok"] and g0["friends"] == []

        code = friends.make_code("HTTP好友", "HttpPal_1", "127.0.0.1:25565", "lan")
        st, a1 = req("POST", "/api/friends/add", {"text": code})
        assert st == 200 and a1["ok"] and len(a1["snapshot"]["friends"]) == 1
        fid = a1["friend"]["id"]

        st, b1 = req("POST", "/api/friends/add", {"text": "坏口令内容"})
        assert st == 200 and not b1["ok"] and b1.get("error")

        st, u1 = req("POST", "/api/friends/update", {"id": fid, "name": "HTTP好友改", "mc_id": "HttpPal_2"})
        assert st == 200 and u1["ok"] and u1["snapshot"]["friends"][0]["name"] == "HTTP好友改"

        st, p1 = req("POST", "/api/friends/profile", {"nickname": "HTTP房主", "mc_id": "Owner_1"})
        assert st == 200 and p1["ok"] and p1["my"]["nickname"] == "HTTP房主"

        st, mc1 = req("POST", "/api/friends/my-code", {})
        assert st == 200 and mc1["ok"] and mc1["my"]["code"]

        st, pr1 = req("POST", "/api/friends/probe", {"force": True})
        assert st == 200 and pr1["ok"] and fid in pr1["states"] and pr1["states"][fid]["online"] is False

        # 现有白名单接口与好友 mc_id 配合
        st, wl = req("POST", "/api/players/whitelist", {"name": "HttpPal_2"})
        assert st == 200 and wl["ok"], wl
        assert mgr.wl_calls == ["HttpPal_2"]
        saved_wl = json.loads((SRV_DIR / "whitelist.json").read_text(encoding="utf-8"))
        assert any(x["name"] == "HttpPal_2" for x in saved_wl)

        st, rm = req("POST", "/api/friends/remove", {"id": fid})
        assert st == 200 and rm["removed"] and rm["snapshot"]["friends"] == []
    finally:
        web.MGR = orig_mgr
        httpd.shutdown()
        httpd.server_close()
    print("[OK] 5 HTTP 路由鉴权、增删改查与现有白名单路由端到端联通通过")


if __name__ == "__main__":
    test_codes_and_parsing()
    test_crud_and_persistence()
    test_ping_and_probe()
    test_my_card_sources()
    test_http_routes()
    print("ALL FRIENDS BACKEND TESTS PASSED")
