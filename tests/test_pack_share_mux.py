# -*- coding: utf-8 -*-
"""整合包名片、单地址协议分流（Mux）与隧道 TOML 改写的隔离测试。

隔离红线：
- 导入 server 前将 LOCALAPPDATA 指向临时目录；pack_share.CACHE_FILE / tunnel.CFG_FILE / tunnel.WORK_DIR /
  friend_join.STATE_FILE 全部重定向到临时目录，绝不碰真实 data/、真实服目录与真实房主整合包目录。
- Mux 与 MC 假服务端均监听 127.0.0.1 随机空闲端口；测试结束在 finally 中关闭全部 socket/线程。
"""
from __future__ import annotations

import hashlib
import http.server
import copy
import io
import json
import os
import random
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="psl_pack_mux_test_"))
os.environ["LOCALAPPDATA"] = str(TMP / "LocalAppData")
os.environ["APPDATA"] = str(TMP / "AppDataRoaming")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from server import accounts, friend_join, friends, pack_mux, pack_share, tunnel, web  # noqa: E402

pack_share.CACHE_FILE = TMP / "cache" / "mod_hash_cache.json"
tunnel.CFG_FILE = TMP / "tunnel.json"
tunnel.WORK_DIR = TMP / "frp_work"
tunnel._CFG_CACHE = None
friend_join.STATE_FILE = TMP / "friend_instances.json"
friend_join.DEFAULT_GAME_ROOT = TMP / "friend_games"
friends.CFG_FILE = TMP / "friends.json"
accounts._STORE_CACHE = {"version": 1, "active_id": "", "accounts": []}


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


def _http_raw(port: int, req: str) -> tuple[int, dict, bytes]:
    s = socket.create_connection(("127.0.0.1", port), timeout=8)
    try:
        s.sendall(req.encode("iso-8859-1") if isinstance(req, str) else req)
        chunks = []
        while True:
            b = s.recv(65536)
            if not b:
                break
            chunks.append(b)
    finally:
        s.close()
    raw = b"".join(chunks)
    sep = raw.find(b"\r\n\r\n")
    assert sep != -1, f"非法 HTTP 响应（无头部分隔）: {raw[:200]!r}"
    head = raw[:sep].decode("iso-8859-1")
    body = raw[sep + 4:]
    lines = head.split("\r\n")
    status = int(lines[0].split(" ")[1])
    hdrs = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    return status, hdrs, body


def _varint(n: int) -> bytes:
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


def _read_varint_stream(s: socket.socket) -> int | None:
    num = 0
    for shift in range(0, 35, 7):
        b = s.recv(1)
        if not b:
            return None
        num |= (b[0] & 0x7F) << shift
        if not (b[0] & 0x80):
            return num
    raise ValueError("varint 过长")


def _read_exact(s: socket.socket, n: int) -> bytes | None:
    out = bytearray()
    while len(out) < n:
        b = s.recv(n - len(out))
        if not b:
            return None
        out.extend(b)
    return bytes(out)


class DummyMCSrv:
    """标准 MC Server List Ping 假服务端（精确按 VarInt 帧长读取，绝不猜字节偏移）。"""

    def __init__(self):
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(64)
        self.port = self.srv.getsockname()[1]
        self.stop_ev = threading.Event()
        self.socks = set()
        self.lock = threading.Lock()
        self.th = threading.Thread(target=self._accept, daemon=True)
        self.th.start()

    def _accept(self):
        while not self.stop_ev.is_set():
            try:
                c, _ = self.srv.accept()
            except OSError:
                break
            with self.lock:
                self.socks.add(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c: socket.socket):
        try:
            c.settimeout(10.0)
            # 帧 1：握手（packet_id 必须为 0）
            l1 = _read_varint_stream(c)
            if l1 is None or l1 > 4096:
                return
            f1 = _read_exact(c, l1)
            if not f1 or f1[0] != 0:
                return
            next_state = f1[-1]
            if next_state == 1:
                while not self.stop_ev.is_set():
                    ln = _read_varint_stream(c)
                    if ln is None:
                        break
                    fr = _read_exact(c, ln)
                    if not fr:
                        break
                    if fr[0] == 0x00:  # Status Request
                        c.sendall(_frame_ping_status())
                    elif fr[0] == 0x01 and len(fr) >= 9:  # Ping Request -> Pong Response
                        pong = b"\x01" + fr[1:9]
                        c.sendall(_varint(len(pong)) + pong)
        except Exception:
            pass
        finally:
            with self.lock:
                self.socks.discard(c)
            try:
                c.close()
            except Exception:
                pass

    def close(self):
        self.stop_ev.set()
        try:
            self.srv.close()
        except Exception:
            pass
        with self.lock:
            ss = list(self.socks)
        for s in ss:
            try:
                s.close()
            except Exception:
                pass


class RawEchoSrv:
    """纯字节流回声服务：收到的每个字节原样前缀标记后回发（验证 mux 对任意非 HTTP 字节流零篡改）。"""

    def __init__(self):
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(64)
        self.port = self.srv.getsockname()[1]
        self.stop_ev = threading.Event()
        self.socks = set()
        self.lock = threading.Lock()
        self.th = threading.Thread(target=self._accept, daemon=True)
        self.th.start()

    def _accept(self):
        while not self.stop_ev.is_set():
            try:
                c, _ = self.srv.accept()
            except OSError:
                break
            with self.lock:
                self.socks.add(c)
            threading.Thread(target=self._echo, args=(c,), daemon=True).start()

    def _echo(self, c: socket.socket):
        try:
            while not self.stop_ev.is_set():
                d = c.recv(65536)
                if not d:
                    break
                c.sendall(b"<BACK>" + d)
        except Exception:
            pass
        finally:
            with self.lock:
                self.socks.discard(c)
            try:
                c.close()
            except Exception:
                pass

    def close(self):
        self.stop_ev.set()
        try:
            self.srv.close()
        except Exception:
            pass
        with self.lock:
            ss = list(self.socks)
        for s in ss:
            try:
                s.close()
            except Exception:
                pass


def _frame_ping_status() -> bytes:
    payload_json = json.dumps({
        "version": {"name": "1.21.1", "protocol": 767},
        "players": {"max": 20, "online": 2, "sample": [{"name": "HostSteve", "id": "00000000-0000-0000-0000-000000000001"}]},
        "description": {"text": "PSL Mux Protocol Alive"},
    }).encode("utf-8")
    body = b"\x00" + _varint(len(payload_json)) + payload_json
    return _varint(len(body)) + body


# ---------------------------------------------------------------------------
# 1. CurseForge MurmurHash2 独立参考实现交叉校验
# ---------------------------------------------------------------------------

def test_murmur2_reference():
    def ref_murmur2_filtered(data: bytes) -> int:
        # 完全独立的参考实现（用 struct 解包 4 字节小端块，不复用被测代码语句）
        filt = bytes(b for b in data if b not in (9, 10, 13, 32))
        length = len(filt)
        h = (1 ^ length) & 0xFFFFFFFF
        m = 0x5BD1E995
        off = 0
        while off + 4 <= length:
            k = struct.unpack_from("<I", filt, off)[0]
            k = (k * m) & 0xFFFFFFFF
            k ^= k >> 24
            k = (k * m) & 0xFFFFFFFF
            h = ((h * m) & 0xFFFFFFFF) ^ k
            off += 4
        tail = filt[off:]
        if len(tail) == 3:
            h ^= (tail[2] << 16)
        if len(tail) >= 2:
            h ^= (tail[1] << 8)
        if len(tail) >= 1:
            h ^= tail[0]
            h = (h * m) & 0xFFFFFFFF
        h ^= (h >> 13)
        h = (h * m) & 0xFFFFFFFF
        h ^= (h >> 15)
        return h & 0xFFFFFFFF

    rng = random.Random(20261227)
    cases = [b"", b" ", b"\r\n\t  ", b"a", b"abcd", b"abcdef", b"hello world\nsecond line\t!"]
    for _ in range(40):
        n = rng.randint(0, 3000)
        raw = bytearray(rng.randrange(256) for _ in range(n))
        # 混入大量会被过滤的空白字节，专门测跨 4 字节边界过滤的偏移正确性
        for _ in range(n // 5):
            raw[rng.randrange(len(raw))] = rng.choice([9, 10, 13, 32])
        cases.append(bytes(raw))

    for c in cases:
        got = pack_share.murmur2_curseforge(c)
        exp = ref_murmur2_filtered(c)
        assert got == exp and isinstance(got, int) and 0 <= got <= 0xFFFFFFFF, (len(c), got, exp)

    # 空白忽略不变性：仅增删空格/换行不改变指纹
    assert pack_share.murmur2_curseforge(b"Hello World!") == pack_share.murmur2_curseforge(b"Hello\n\t World ! \r\n")
    # 非空白内容改变必须改变指纹
    assert pack_share.murmur2_curseforge(b"mod-a") != pack_share.murmur2_curseforge(b"mod-b")
    print(f"[OK] CurseForge MurmurHash2 算法与独立参考实现交叉一致（{len(cases)} 组用例 + 空白过滤不变性）")


# ---------------------------------------------------------------------------
# 2. 配置白名单打包与名片构建
# ---------------------------------------------------------------------------

def test_overrides_and_manifest():
    srv = TMP / "owner_server"
    cli_inst = TMP / "owner_client" / "versions" / "Create6.0"
    cm_mods = cli_inst / "mods"
    for d in (srv, cm_mods, cli_inst / "config" / "sub", cli_inst / "defaultconfigs",
              cli_inst / "kubejs" / "server_scripts", cli_inst / "kubejs" / "assets" / "demo",
              srv / "mods"):
        d.mkdir(parents=True, exist_ok=True)
    (srv / "server.properties").write_text("server-port=25565\nrcon.password=topsecret123\n", encoding="utf-8")

    # 4 个模组：modA(Modrinth 命中 required)、modB(Modrinth 未命中 → CurseForge 命中)、
    # modHost(两源皆未命中 → 房主直传)、modSrvOnly(Modrinth 明确 client_side=unsupported → 排除)
    mod_bytes = {
        "A": b"PSL-MOD-A-CONTENT",
        "B": b"PSL-MOD-B-CONTENT",
        "HostOnly": b"PSL-MOD-HOST-ONLY-CUSTOM-XXX",
        "SrvOnly": b"PSL-MOD-SERVER-ONLY-YYY",
    }
    for nm, raw in mod_bytes.items():
        (cm_mods / f"{nm}.jar").write_bytes(raw)
    # 配置白名单内文件
    (cli_inst / "config" / "create-server.toml").write_text("kinetics = true\n", encoding="utf-8")
    (cli_inst / "config" / "sub" / "more.json").write_text('{"a":1}', encoding="utf-8")
    (cli_inst / "defaultconfigs" / "forge-server.toml").write_text("x=1\n", encoding="utf-8")
    (cli_inst / "kubejs" / "assets" / "demo" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n1234")
    (cli_inst / "options.txt").write_text("fov:90\nrenderDistance:12\n", encoding="utf-8")
    # 必须被排除的文件
    (cli_inst / "config" / "rcon-settings.toml").write_text("password='abc'", encoding="utf-8")
    (cli_inst / "config" / "mytoken.toml").write_text("t='x'", encoding="utf-8")
    (cli_inst / "config" / "server.properties").write_text("server-port=1", encoding="utf-8")
    (cli_inst / "kubejs" / "server_scripts" / "evil.js").write_text("Java.type('java.lang.Runtime')", encoding="utf-8")
    (cli_inst / "kubejs" / "assets" / "demo" / "inject.js").write_text("evil()", encoding="utf-8")

    ov_bytes, ov_sha1, ov_cnt = pack_share.build_overrides_zip(cli_inst, include_options_txt=True)
    assert ov_bytes and ov_sha1 == hashlib.sha1(ov_bytes).hexdigest()
    with zipfile.ZipFile(io.BytesIO(ov_bytes)) as zf:
        names = set(zf.namelist())
        assert ov_cnt == len(names)
        for must in ("config/create-server.toml", "config/sub/more.json", "defaultconfigs/forge-server.toml",
                     "kubejs/assets/demo/logo.png", "options.txt"):
            assert must in names, f"配置缺少应有项：{must}，实际 {names}"
        joined = " ".join(names).lower()
        for bad in ("rcon", "token", "server.properties"):
            assert bad not in joined, f"敏感配置混入配置包：{bad} -> {names}"
        assert all(not n.lower().endswith(".js") for n in names), f"JS 脚本混入配置包：{names}"
    print(f"[OK] 配置白名单打包纯净（{ov_cnt} 项；JS 脚本 / token / rcon / server.properties 均被拒绝）")

    sha_a, sha_b, sha_host = _sha1(mod_bytes["A"]), _sha1(mod_bytes["B"]), _sha1(mod_bytes["HostOnly"])
    calls = {"mr": 0, "cf": 0}
    orig_mr, orig_cf = pack_share._lookup_modrinth, pack_share._lookup_curseforge_fp
    orig_ls, orig_li = pack_share.load_settings, pack_share._load_instances

    def fake_mr(sha1s):
        calls["mr"] += 1
        m = {
            sha_a: {"source": "modrinth", "project_id": "pA",
                    "urls": ["https://cdn.modrinth.com/data/pA/versions/1/A.jar", "https://mod.mcimirror.top/data/pA/versions/1/A.jar"],
                    "title": "Mod A", "client_side": "required"},
            _sha1(mod_bytes["SrvOnly"]): {"source": "modrinth", "project_id": "pS", "urls": ["https://cdn.modrinth.com/data/pS/1.jar"],
                                          "title": "ServerOnly", "client_side": "unsupported"},
        }
        # B、HostOnly 是 Modrinth 明确未命中（genuine_miss）
        gm = {sha_b, sha_host}
        return m, gm, False

    def fake_cf(pairs):
        calls["cf"] += 1
        out = {}
        for sha1, _fp in pairs:
            if sha1 == sha_b:
                out[sha1] = {"source": "curseforge",
                             "urls": ["https://edge.forgecdn.net/files/6475/856/B.jar",
                                      "https://mod.mcimirror.top/files/6475/856/B.jar"],
                             "title": "CurseB"}
        return out, False

    inst_ov = {
        "mc": "1.21.1", "loader": "NeoForge 21.1.192", "dir": str(srv),
        "client_mods_dir": str(cm_mods), "pack": "Create6.0 测试整合包",
    }
    try:
        pack_share.load_settings = lambda: {}
        pack_share._load_instances = lambda: {"active": "", "list": []}
        pack_share._lookup_modrinth, pack_share._lookup_curseforge_fp = fake_mr, fake_cf
        pack_share.refresh_public_cache_for_tests()
        if pack_share.CACHE_FILE.exists():
            pack_share.CACHE_FILE.unlink()

        r1 = pack_share.build_manifest(force=True, allow_network=True, inst_override=inst_ov)
        m1, tbl1 = r1["manifest"], r1["files_table"]
        assert m1["app"] == "psl-pack-share/1" and m1["mc"] == "1.21.1" and m1["loader_kind"] == "neoforge"
        assert m1["loader_version"] == "21.1.192" and m1["server_port_hint"] == 25565
        assert m1["instance_name"].startswith("psl-") and len(m1["manifest_id"]) == 16
        names_in = {f["name"] for f in m1["files"]}
        assert names_in == {"A.jar", "B.jar", "HostOnly.jar"}, f"客户端模组筛选错误：{names_in}"
        by_name = {f["name"]: f for f in m1["files"]}
        assert by_name["A.jar"]["source"] == "modrinth" and len(by_name["A.jar"]["urls"]) == 2  # 官方 + MCIM
        assert by_name["B.jar"]["source"] == "curseforge" and by_name["B.jar"]["urls"][0].startswith("https://edge.forgecdn.net")
        assert by_name["HostOnly.jar"]["source"] == "host" and by_name["HostOnly.jar"]["urls"] == []

        # 名片 JSON 序列化中绝不包含任何本地绝对路径、rcon 密码或 bytes 对象
        dump = json.dumps(m1, ensure_ascii=False)
        assert str(TMP) not in dump and "topsecret123" not in dump and "owner_client" not in dump
        assert m1["overrides"] and tbl1[m1["overrides"]["sha1"]]["kind"] == "bytes"
        assert tbl1[sha_host]["kind"] == "path" and Path(tbl1[sha_host]["path"]).read_bytes() == mod_bytes["HostOnly"]

        # 第二次无网构建：全部命中本地持久缓存，绝不调外部 API
        pack_share.refresh_public_cache_for_tests()
        before_calls = (calls["mr"], calls["cf"])
        r2 = pack_share.build_manifest(force=True, allow_network=False, inst_override=inst_ov)
        m2 = r2["manifest"]
        assert (calls["mr"], calls["cf"]) == before_calls, "allow_network=False 不应产生网络请求"
        assert m2["stats"]["public_cdn"] == 2 and m2["stats"]["host_only"] == 1
        assert m2["manifest_id"] == m1["manifest_id"], "相同内容名片 manifest_id 应稳定"
        assert pack_share.CACHE_FILE.is_file() and str(pack_share.CACHE_FILE).startswith(str(TMP))

        # 防回归：完整联网名片在槽中时，无网本地构建（host_info 轮询）绝不覆盖对外名片槽
        net_manifest = copy.deepcopy(m1)
        pack_share._MANIFEST_SLOT.update({"at": time.time(), "manifest": net_manifest, "files_table": tbl1, "network": True})
        pack_share.refresh_public_cache_for_tests()
        r_off = pack_share.build_manifest(force=True, allow_network=False, inst_override=inst_ov)
        assert r_off["ok"] and r_off["manifest"]["files"]
        assert pack_share.current_manifest()["manifest_id"] == net_manifest["manifest_id"]
        a_entry_serve = next(f for f in pack_share.current_manifest()["files"] if f["name"] == "A.jar")
        assert len(a_entry_serve["urls"]) == 2 and a_entry_serve["source"] == "modrinth", a_entry_serve
        print("[OK] 无网 host_info 轮询不覆盖对外 CDN 名片槽（朋友始终拿到完整公网源 URL）")
        print("[OK] 名片构建：Modrinth/MCIM、CurseForge 跨源、房主直传兜底、纯服务端剔除、持久缓存复用与零路径泄露全部通过")
    finally:
        pack_share._lookup_modrinth, pack_share._lookup_curseforge_fp = orig_mr, orig_cf
        pack_share.load_settings, pack_share._load_instances = orig_ls, orig_li
        pack_share.refresh_public_cache_for_tests()

    return m1, tbl1, mod_bytes, inst_ov, srv, cm_mods


# ---------------------------------------------------------------------------
# 3. 真实 TCP socket 上的单地址分流（MC Ping + 游戏字节流 + HTTP 分发共存）
# ---------------------------------------------------------------------------

def test_mux_real_protocol(manifest: dict, files_table: dict, mod_bytes: dict):
    mc_dummy = DummyMCSrv()
    raw_echo = RawEchoSrv()
    slot_old = dict(pack_share._MANIFEST_SLOT)

    m_copy = json.loads(json.dumps(manifest))
    # 附带 <script> 测试 HTML 页面转义
    m_html_test = dict(m_copy)
    m_html_test["name"] = m_copy["name"] + "<script>alert(1)</script>"

    pack_share._MANIFEST_SLOT.update({"at": time.time(), "manifest": m_html_test, "files_table": dict(files_table), "network": True})
    mx = pack_mux.PackMux(bind_host="127.0.0.1", port=0)
    mux_port = mx.start(local_mc_port=mc_dummy.port)
    assert mux_port > 0

    try:
        # 1) 原版 MC Server List Ping 打同一 mux 端口 -> 穿透到后端假 MC 服并正确解析
        pr = friends.ping_mc_server("127.0.0.1", mux_port, timeout=5)
        assert pr.get("online") is True and pr.get("players_online") == 2 and pr.get("version") == "1.21.1", pr
        assert "PSL Mux Protocol Alive" in pr.get("motd", ""), pr
        print("[OK] 同一端口标准 MC Server List Ping 直通后端（online=True，延迟 %sms）" % pr.get("latency_ms"))

        # 2) HTTP GET 名片 JSON
        st, hd, bd = _http_raw(mux_port, f"GET /.psl/manifest.json HTTP/1.1\r\nHost: 127.0.0.1:{mux_port}\r\nConnection: close\r\n\r\n")
        assert st == 200 and "application/json" in hd.get("content-type", "")
        assert "script" not in json.loads(bd.decode("utf-8"))["app"]  # JSON 原样语义
        parsed = json.loads(bd.decode("utf-8"))
        assert parsed["manifest_id"] == m_copy["manifest_id"]

        # 3) HTML 名片页转义验证与 CSP 头
        st, hd, bd = _http_raw(mux_port, f"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        assert st == 200 and "content-security-policy" in hd
        assert "<script>alert(1)</script>" not in bd.decode("utf-8")
        assert "&lt;script&gt;" in bd.decode("utf-8")

        # 4) 文件下载（内存 bytes、磁盘 path、Range 206、HEAD）
        ov_sha = m_copy["overrides"]["sha1"]
        st, hd, bd = _http_raw(mux_port, f"GET /.psl/files/{ov_sha} HTTP/1.1\r\nHost: x\r\n\r\n")
        assert st == 200 and bd == files_table[ov_sha]["data"], (st, len(bd))

        # 找一个房主直传（path）文件测 Range/HEAD
        path_ent = next(v for v in files_table.values() if v.get("kind") == "path")
        p_sha = next(k for k, v in files_table.items() if v is path_ent)
        full_b = Path(path_ent["path"]).read_bytes()
        st, hd, bd = _http_raw(mux_port, f"GET /.psl/files/{p_sha} HTTP/1.1\r\nHost: x\r\nRange: bytes=3-10\r\n\r\n")
        assert st == 206 and bd == full_b[3:11] and f"bytes 3-10/{len(full_b)}" in hd.get("content-range", "")
        st, hd, bd = _http_raw(mux_port, f"HEAD /.psl/files/{p_sha} HTTP/1.1\r\nHost: x\r\n\r\n")
        assert st == 200 and bd == b"" and int(hd["content-length"]) == len(full_b)
        st, _hd, _bd = _http_raw(mux_port, f"GET /.psl/files/{p_sha} HTTP/1.1\r\nHost: x\r\nRange: bytes=99999-\r\n\r\n")
        assert st == 416
        print("[OK] mux HTTP 名片 / 内存包 / 磁盘文件 / Range 206 / HEAD / 416 越界响应全部符合 HTTP 语义")

        # 5) 安全负样本：路径穿越、编码绕过、任意管理接口路径、非 GET 方法
        bad_targets = [
            "/../../server.properties", "/..\\server.properties", "/%2e%2e/server.properties",
            "/server.properties", "/.psl/manifest.json/..", "/api/state", "/api/friends",
            "//etc/passwd", "/mods/A.jar", "/.psl/files/notasha1",
        ]
        for t in bad_targets:
            st, _h, bd = _http_raw(mux_port, f"GET {t} HTTP/1.1\r\nHost: x\r\n\r\n")
            assert st in (400, 404), f"危险路径 {t} 返回了非拦截状态 {st}: {bd[:80]!r}"
        st, _h, _bd = _http_raw(mux_port, f"POST /.psl/manifest.json HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")
        assert st == 405
        # 未在 files_table 中的伪造 sha1 一律 404
        st, _h, _bd = _http_raw(mux_port, f"GET /.psl/files/{'a'*40} HTTP/1.1\r\nHost: x\r\n\r\n")
        assert st == 404
        print(f"[OK] mux 安全负样本全拦截（{len(bad_targets)} 种穿越/越权路径 + POST 405 + 伪造 sha1 404）")

        # 6) 并发混合：8 条长连接保持游戏流活动（走 RawEcho 字节级回声），同时发起 6 个 HTTP 名片请求
        mx2 = pack_mux.PackMux(bind_host="127.0.0.1", port=0)
        mux2_port = mx2.start(local_mc_port=raw_echo.port)
        long_socks = []
        try:
            for _ in range(8):
                s = socket.create_connection(("127.0.0.1", mux2_port), timeout=5)
                s.sendall(b"\x88\x7fHELLO-INIT")  # 非 HTTP 前缀首包
                init_got = s.recv(1024)
                assert init_got == b"<BACK>\x88\x7fHELLO-INIT", init_got
                long_socks.append(s)

            http_results = []
            def _do_http(i):
                st, _, bd = _http_raw(mux2_port, f"GET /.psl/manifest.json HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
                http_results.append((st, len(bd)))

            ts = [threading.Thread(target=_do_http, args=(i,)) for i in range(6)]
            for t in ts:
                t.start()
            for i, s in enumerate(long_socks):
                marker = f"pk-{i}-z".encode("ascii")
                s.sendall(marker)
                got = s.recv(1024)
                assert got == b"<BACK>" + marker, f"长连接 {i} 透传字节被改：{got!r}"
            for t in ts:
                t.join(timeout=8)
            assert len(http_results) == 6 and all(x[0] == 200 for x in http_results), http_results
            print("[OK] 8 条长连接 + 6 个并发 HTTP 请求同时工作互不干扰（长连接字节零篡改）")
        finally:
            for s in long_socks:
                try:
                    s.close()
                except Exception:
                    pass
            mx2.stop()

        # 7) stop() 彻底关闭监听与连接
        mx.stop()
        time.sleep(0.15)
        assert mx.status()["running"] is False
        try:
            s2 = socket.create_connection(("127.0.0.1", mux_port), timeout=1.0)
            s2.close()
            raise AssertionError("mux.stop() 后端口仍在监听！")
        except OSError:
            pass
        print("[OK] mux.stop() 立即关闭端口监听，无残留后台端口")
    finally:
        mx.stop()
        mc_dummy.close()
        raw_echo.close()
        pack_share._MANIFEST_SLOT.update(slot_old)


# ---------------------------------------------------------------------------
# 4. TOML / INI TCP 端口改写与隧道集成兼容（mux_port=None 与 True 分支）
# ---------------------------------------------------------------------------

def test_toml_rewrite_and_tunnel_integration():
    toml = (
        'serverAddr = "zj6.natfrp.cloud"\n'
        'serverPort = 7000\n\n'
        '[[proxies]]\n'
        'name = "MC-TCP"\n'
        'type = "tcp"\n'
        'localIP = "127.0.0.1"\n'
        'localPort = 25565  # MC\n'
        'remotePort = 41001\n\n'
        '[[proxies]]\n'
        'name = "MC-UDP"\n'
        'type = "udp"\n'
        'localPort = 25565\n'
        'remotePort = 41002\n'
    )
    out = pack_mux.rewrite_local_port_for_mux(toml, 43210)
    assert "localPort = 43210  # MC" in out and 'type = "udp"\nlocalPort = 25565' in out
    assert 'remotePort = 41001' in out  # 远端公网端口绝不能动

    ini = "[common]\nserver_addr = x\n[mc_tcp]\ntype = tcp\nlocal_ip = 127.0.0.1\nlocal_port = 25565\n[mc_udp]\ntype = udp\nlocal_port = 25565\n"
    out_i = pack_mux.rewrite_local_port_for_mux(ini, 43333)
    assert "local_port = 43333" in out_i and out_i.count("25565") == 1  # common/udp 不受影响

    # 隧道 _write_toml：mux_port=None 时保持原端口（向后兼容），mux_port 有值时本地指向 mux，remotePort 不变
    cfg = {"server_addr": "frp.example.com", "server_port": 7000, "token": "fake-tok-123", "remote_port": 41001}
    p_none = tunnel._write_toml(dict(cfg), 25565, mux_port=None)
    t_none = Path(p_none).read_text(encoding="utf-8")
    assert "localPort = 25565" in t_none and "remotePort = 41001" in t_none

    p_mux = tunnel._write_toml(dict(cfg, map_udp=True, udp_port=24454), 25565, mux_port=44555)
    t_mux = Path(p_mux).read_text(encoding="utf-8")
    assert "localPort = 44555" in t_mux and "localPort = 25565" not in t_mux, f"TCP localPort 未指向 mux：{t_mux}"
    assert "localPort = 24454" in t_mux and "remotePort = 41001" in t_mux  # UDP 保持原样
    try:
        Path(p_mux).unlink(missing_ok=True)
        Path(p_none).unlink(missing_ok=True)
    except Exception:
        pass
    print("[OK] frpc TOML/INI 端口改写只动 TCP localPort，远端 remotePort 与 UDP 不动；隧道 _write_toml mux/非 mux 行为精确")


# ---------------------------------------------------------------------------
# 5. web.py 路由与鉴权 + 真实 mux 对 friend_join.preview_join 闭环
# ---------------------------------------------------------------------------

def test_http_routes_and_cross_end_preview(manifest: dict, mod_bytes: dict, inst_ov: dict):
    from http.server import ThreadingHTTPServer

    # 让 pack_share.host_info 在无网隔离下工作（mock settings/instances 与 mgr）
    srv = Path(inst_ov["dir"])
    cm_mods = Path(inst_ov["client_mods_dir"])

    class _Mgr:
        def server_dir(self):
            return srv

    old_web_mgr = web.MGR
    old_ls, old_li = pack_share.load_settings, pack_share._load_instances
    pack_share.load_settings = lambda: {}
    pack_share._load_instances = lambda: {"active": "inst1", "list": [dict(inst_ov, id="inst1", name="测试服")]}

    # 起一个真实 mux 提供当前测试名片，让 preview_join 走完整 HTTP 客户端拉取！
    pack_share._MANIFEST_SLOT.update({"at": time.time(), "manifest": manifest, "files_table": {}, "network": True})
    mx = pack_mux.PackMux(bind_host="127.0.0.1", port=0)
    mux_port = mx.start(local_mc_port=25565)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    web.MGR = _Mgr()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def req(method, path, payload=None, auth=True):
        hdrs = {"Content-Type": "application/json"}
        if auth:
            hdrs["X-MCSC-Token"] = web.WEB_TOKEN
        r = urllib.request.Request(
            base + path, data=(json.dumps(payload).encode("utf-8") if payload is not None else None),
            headers=hdrs, method=method,
        )
        try:
            with opener.open(r, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw.decode("utf-8"))
            except Exception:
                return e.code, {}

    try:
        # 无 token 一律 401
        st, _ = req("GET", "/api/pack-share/host-info", auth=False)
        assert st == 401
        st, _ = req("POST", "/api/pack-share/preview", {"address": "127.0.0.1"}, auth=False)
        assert st == 401

        # host-info 不泄露路径
        st, hi = req("GET", "/api/pack-share/host-info")
        assert st == 200 and hi.get("ok") is True and hi.get("ready") is True, hi
        assert str(TMP) not in json.dumps(hi, ensure_ascii=False)
        assert hi["stats"]["mods_total"] == 3

        # 朋友预览：对一个普通关闭端口（无人提供名片）返回 has_pack_share=False 而非抛错
        s_tmp = socket.socket()
        s_tmp.bind(("127.0.0.1", 0))
        free_p = s_tmp.getsockname()[1]
        s_tmp.close()
        r_plain = friend_join.preview_join(None, {"address": f"127.0.0.1:{free_p}"})
        assert r_plain["ok"] is True and r_plain["has_pack_share"] is False

        # 朋友预览：对我们起的真实 mux 拉取名片成功（并把朋友本地实例目录放 1 个已匹配模组测去重）
        prev_resp = req("POST", "/api/pack-share/preview", {"address": f"127.0.0.1:{mux_port}"})
        assert prev_resp[0] == 200 and prev_resp[1].get("has_pack_share") is True, prev_resp
        pv = prev_resp[1]
        assert pv["mc"] == "1.21.1" and pv["stats"]["mods_total"] == 3
        assert pv["local"]["have_mods"] == 0 and pv["local"]["need_mods"] == 3
        # 往朋友实例目录放一个与房主 sha1 相同的 A.jar（即使文件名不同也算已具备！）
        f_mods = Path(pv["local"]["instance_dir"]) / "mods"
        f_mods.mkdir(parents=True, exist_ok=True)
        (f_mods / "renamed-local-A.jar").write_bytes(mod_bytes["A"])
        pv2 = friend_join.preview_join(None, {"address": f"localhost:{mux_port}"})
        assert pv2["ok"] and pv2["has_pack_share"] and pv2["local"]["have_mods"] == 1 and pv2["local"]["need_mods"] == 2, pv2
        assert "SECRET" not in json.dumps(pv2)
        print("[OK] /api/pack-share/* 鉴权、非分享地址安静降级、跨真实 mux HTTP 拉取名片与本地 SHA1 匹配全部通过")
    finally:
        web.MGR = old_web_mgr
        pack_share.load_settings, pack_share._load_instances = old_ls, old_li
        httpd.shutdown()
        httpd.server_close()
        mx.stop()


def main():
    m1, tbl1, mod_bytes, inst_ov, srv, cm_mods = None, None, None, None, None, None
    try:
        test_murmur2_reference()
        m1, tbl1, mod_bytes, inst_ov, srv, cm_mods = test_overrides_and_manifest()
        test_mux_real_protocol(m1, tbl1, mod_bytes)
        test_toml_rewrite_and_tunnel_integration()
        test_http_routes_and_cross_end_preview(m1, mod_bytes, inst_ov)
        print("\n[ALL PASS] test_pack_share_mux.py 全部测试通过")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
