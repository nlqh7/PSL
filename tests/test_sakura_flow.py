# -*- coding: utf-8 -*-
"""樱花启动器式流程（登录 -> 隧道列表 -> 软件内建隧道 -> 开关）隔离测试。

仅用临时目录与内存假 opener/假 API，不连接真实樱花节点、不启动 frpc、不碰真实 tunnel.json、不碰真实服务器。
运行：python tests/test_sakura_flow.py
"""
import http.server
import json
import shutil
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import sakura_api, tunnel  # noqa: E402


FAKE_TOKEN = "sakura-flow-test-token-11223344"


def fake_api_router(nodes_extra=None, tunnels_extra=None, create_err=None):
    state = {
        "tunnels": list(tunnels_extra if tunnels_extra is not None else [
            {"id": 101, "name": "MC-25565", "type": "tcp", "node": 6, "status": 0, "online": False, "local_ip": "127.0.0.1", "local_port": 25565, "remote": "31234"},
            {"id": 102, "name": "占用中的", "type": "tcp", "node": 5, "status": 0, "online": True, "local_ip": "127.0.0.1", "local_port": 25565, "remote": "31235"},
            {"id": 103, "name": "RDP远程桌面", "type": "tcp", "node": 6, "status": 0, "online": False, "local_ip": "127.0.0.1", "local_port": 3389, "remote": "31236"},
            {"id": 104, "name": "网页穿透", "type": "http", "node": 6, "status": 0, "online": False, "local_ip": "127.0.0.1", "local_port": 8080, "remote": "80"},
        ]),
        "nodes": {
            "5": {"name": "上海电信", "host": "sh5.natfrp.cloud", "vip": 0, "flag": 4 | 8},
            "6": {"name": "镇江多线", "host": "zj6.natfrp.cloud", "vip": 0, "flag": 4 | 8 | 2048},
            "7": {"name": "VIP专属", "host": "vip7.natfrp.cloud", "vip": 2, "flag": 4 | 8},
            "8": {"name": "离线节点", "host": "off8.natfrp.cloud", "vip": 0, "flag": 4 | 512},
            "9": {"name": "满员不可建", "host": "full9.natfrp.cloud", "vip": 0, "flag": 8},
        },
    }
    if nodes_extra:
        state["nodes"].update(nodes_extra)

    def api_request(path, token=None, method="GET", payload=None, raw_text=False, timeout=12, opener=None):
        assert token == FAKE_TOKEN, f"应使用已保存或传入的访问密钥，收到: {token!r}"
        if path == "/user/info" and method == "GET":
            return {"name": "樱花测试君", "speed": "10 Mbps", "traffic": [0, 3221225472],
                    "group": {"name": "普通用户", "level": 0}, "sign": {"signed": True}}
        if path == "/nodes" and method == "GET":
            return state["nodes"]
        if path == "/tunnels" and method == "GET":
            return state["tunnels"]
        if path == "/tunnels" and method == "POST":
            if create_err:
                raise sakura_api.SakuraApiError(create_err)
            assert payload["type"] == "tcp" and payload["local_ip"] == "127.0.0.1" and payload["local_port"] == 25565
            assert "token" not in payload
            nid = int(payload["node"])
            tid = 900 + len(state["tunnels"])
            rport = str(41000 + tid % 500)
            row = {
                "id": tid, "name": payload["name"], "type": "tcp", "node": nid, "status": 0, "online": False,
                "local_ip": payload["local_ip"], "local_port": payload["local_port"], "remote": rport,
            }
            state["tunnels"].append(row)
            return {"id": tid, "name": row["name"], "remote": rport}
        raise AssertionError(f"unexpected api_request {method} {path}")

    return api_request, state


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_sakura_flow_"))
    old = (tunnel.CFG_FILE, tunnel.WORK_DIR, tunnel._CFG_CACHE, tunnel._MGR,
           tunnel._STATE, tunnel._MESSAGE, tunnel._LAST_ERR, tunnel._RUNTIME_PUBLIC)
    old_api = sakura_api.api_request
    httpd = None
    try:
        tdir = tmp / "appdata"
        tdir.mkdir(parents=True, exist_ok=True)
        tunnel.CFG_FILE = tdir / "tunnel.json"
        tunnel.WORK_DIR = tdir / "frp_work"
        tunnel._CFG_CACHE = None
        tunnel._MGR = None
        tunnel._STATE, tunnel._MESSAGE, tunnel._LAST_ERR = "off", "未开启异地联机", ""
        tunnel._RUNTIME_PUBLIC = ""

        api_fn, state = fake_api_router()
        sakura_api.api_request = api_fn

        # 1. 错误密钥登录：返回 ok=False，且绝不落盘覆盖已有配置
        bad_login = tunnel.sakura_login({"token": "wrong-token-000"})
        assert bad_login["ok"] is False and "密钥" in bad_login["error"], bad_login
        assert not tunnel.CFG_FILE.exists() or "wrong-token-000" not in tunnel.CFG_FILE.read_text(encoding="utf-8")
        print("[OK] 无效密钥登录拒绝且不写入坏密钥")

        # 2. 正确密钥登录：验证通过后 DPAPI 加密落盘，自动推荐端口匹配且未被占用的隧道
        lg = tunnel.sakura_login({"token": FAKE_TOKEN})
        assert lg["ok"] is True and lg["saved"] is True, lg
        assert lg["account"]["name"] == "樱花测试君" and lg["account"]["traffic_gb"] == 3.0
        assert lg["proxy_id"] == "101", f"应优先选中本地端口匹配且未在线的 101: {lg['proxy_id']}"
        disk = tunnel.CFG_FILE.read_text(encoding="utf-8")
        assert FAKE_TOKEN not in disk, "登录落盘绝不能包含明文 token"
        assert "dpapi:v1:" in disk
        assert tunnel.load_config()["token"] == FAKE_TOKEN
        assert "bad" not in json.dumps(lg) and FAKE_TOKEN not in json.dumps(lg, ensure_ascii=False)

        # creatable_nodes 过滤 VIP 超限(7)、离线(8)、满员不可建(9)
        cids = [n["id"] for n in lg["creatable_nodes"]]
        assert 6 in cids and 5 in cids and 7 not in cids and 8 not in cids and 9 not in cids, cids
        t101 = next(t for t in lg["tunnels"] if t["id"] == "101")
        assert t101["node_label"] == "#6 镇江多线" and t101["public_address"] == "zj6.natfrp.cloud:31234", t101
        print("[OK] 登录成功加密落盘、自动推荐隧道、可选节点权限过滤、node_label/public_address 正确")

        # 3. 不传 token 调 tunnels：自动回退使用已保存的加密密钥
        tl = tunnel.sakura_tunnels_list({})
        assert tl["ok"] is True and len(tl["tunnels"]) == 4 and tl["proxy_id"] == "101", tl
        print("[OK] 已登录状态空 token 自动复用本机加密密钥读取列表")

        # 4. 软件内建隧道：自动选节点（优先 #6 镇江多线）并选中新建 ID
        cr = tunnel.sakura_create_tunnel({"name": "PSL-MC", "node_id": 0})
        assert cr["ok"] is True and cr["proxy_id"] == cr["tunnel_id"], cr
        new_tid = cr["tunnel_id"]
        assert any(str(t["id"]) == new_tid for t in cr["tunnels"]), "建完后返回列表应包含新隧道"
        assert tunnel.load_config()["proxy_id"] == new_tid
        print(f"[OK] 自动选节点建隧道成功并选中（新隧道 ID={new_tid}）")

        # 5. 指定不可建节点：诚实返回原因，不乱建、不改原选中 proxy_id
        bad_cr = tunnel.sakura_create_tunnel({"node_id": 7})
        assert bad_cr["ok"] is False and ("不可创建" in bad_cr["error"] or "用户组" in bad_cr["error"]), bad_cr
        assert tunnel.load_config()["proxy_id"] == new_tid

        # 6. 樱花业务报错（未实名）原样透传友好提示，且 proxy_id 不变
        old_api2 = sakura_api.api_request
        fn_err, _ = fake_api_router(create_err="创建隧道失败：需要先完成实名认证")
        sakura_api.api_request = fn_err
        try:
            em = tunnel.sakura_create_tunnel({"node_id": 6, "name": "TestRealName"})
            assert em["ok"] is False and "实名" in em["error"], em
            assert tunnel.load_config()["proxy_id"] == new_tid
        finally:
            sakura_api.api_request = old_api2
        print("[OK] 不可建节点与实名限制错误友好透传且不污染已选隧道")

        # 7. stop_tunnel 落盘回归测试：停止后磁盘上绝不能出现明文 token（修复旧 json.dumps 直写漏洞）
        tunnel.save_config({"provider": "sakura", "token": FAKE_TOKEN})
        tunnel._STATE = "off"
        stp = tunnel.stop_tunnel()
        assert stp.get("ok") is True
        disk_stop = tunnel.CFG_FILE.read_text(encoding="utf-8")
        assert FAKE_TOKEN not in disk_stop, "stop_tunnel 后磁盘泄露了明文 token！"
        assert "token_enc" in json.loads(disk_stop) and "token" not in json.loads(disk_stop)
        assert tunnel.load_config()["token"] == FAKE_TOKEN
        print("[OK] stop_tunnel 后磁盘仍为 DPAPI 密文（明文泄露漏洞已修复并验证）")

        # 8. HTTP 路由端到端：/api/tunnel/sakura/login、/api/tunnel/sakura/create 带 WEB_TOKEN 联通
        from server import web as web_mod
        fake_mgr = type("FakeMgr", (), {
            "is_running": lambda self: False,
            "server_dir": lambda self: tmp / "srv",
        })()
        (tmp / "srv").mkdir(exist_ok=True)
        (tmp / "srv" / "server.properties").write_text("server-port=25565\nonline-mode=true\n", encoding="utf-8")
        web_mod.init_web(fake_mgr)
        tunnel._MGR = fake_mgr
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), web_mod.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def post(path, payload):
            req = urllib.request.Request(
                base + path, data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-MCSC-Token": web_mod.WEB_TOKEN},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                assert resp.status == 200
                return json.loads(resp.read().decode("utf-8"))

        r1 = post("/api/tunnel/sakura/login", {"token": FAKE_TOKEN})
        assert r1.get("ok") is True and r1.get("saved") is True, r1
        r2 = post("/api/tunnel/sakura/create", {"node_id": 6, "name": "HttpRouteMC"})
        assert r2.get("ok") is True and r2.get("proxy_id") == r2.get("tunnel_id"), r2
        print("[OK] HTTP 路由 /api/tunnel/sakura/login 与 /create 端到端联通通过")

        # 9. start_tunnel 真实 _build_command 链路：解析出的公网地址不被重置、TOML 中的 frp token 进入日志脱敏集
        import io
        import subprocess as _subp
        import time as _time
        FRP_TOKEN = "frp-sidecar-secret-9a8b7c6d5e4f"

        def api_with_cfg(path, token=None, method="GET", payload=None, raw_text=False, timeout=12, opener=None):
            if path == "/tunnel/config" and method == "POST":
                return (
                    'serverAddr = "zj6.natfrp.cloud"\nserverPort = 7000\n'
                    f'auth.method = "token"\nauth.token = "{FRP_TOKEN}"\n\n'
                    '[[proxies]]\nname = "MC-25565"\ntype = "tcp"\nlocalIP = "127.0.0.1"\nlocalPort = 25565\nremotePort = 31234\n'
                )
            return api_fn(path, token=token, method=method, payload=payload, raw_text=raw_text, timeout=timeout, opener=opener)

        class _FakeProc:
            def __init__(self, out_lines):
                self.stdout = io.BytesIO(("\n".join(out_lines) + "\n").encode("utf-8"))
                self._ev = threading.Event()

            def poll(self):
                return 0 if self._ev.is_set() else None

            def wait(self, timeout=None):
                self._ev.wait(timeout)
                return 0

            def terminate(self):
                self._ev.set()

        fake_frpc_bin = tmp / "fake-frpc-bin.exe"
        fake_frpc_bin.write_bytes(b"")
        orig_find_frpc, orig_ver = tunnel.find_frpc, tunnel._frpc_version
        orig_popen = _subp.Popen
        created_procs = []

        def fake_popen(cmd, *a, **kw):
            assert str(cmd[0]) == str(fake_frpc_bin), f"意外的 Popen 命令: {cmd}"
            p = _FakeProc([
                f"auth token loaded {FRP_TOKEN}",
                "[I] start proxy success",
            ])
            created_procs.append(p)
            return p

        try:
            tunnel.find_frpc = lambda cfg: str(fake_frpc_bin)
            tunnel._frpc_version = lambda p: "0.61.1"
            sakura_api.api_request = api_with_cfg
            tunnel._PROC = None
            tunnel._STATE = "off"
            tunnel._CFG_CACHE = None
            tunnel.save_config({"provider": "sakura", "token": FAKE_TOKEN, "proxy_id": "101", "enabled": False})
            _subp.Popen = fake_popen
            try:
                sr9 = tunnel.start_tunnel({}, force_from_saved=True)
            finally:
                _subp.Popen = orig_popen
            assert sr9.get("ok") is True, sr9
            assert sr9["status"]["state"] == "starting" and tunnel._RUNTIME_PUBLIC == "zj6.natfrp.cloud:31234", f"公网地址被启动流程清空: {sr9['status']}"
            _time.sleep(0.35)
            assert tunnel._STATE == "running", (tunnel._STATE, list(tunnel._LOGS))
            assert tunnel.status()["public_address"] == "zj6.natfrp.cloud:31234"
            assert FRP_TOKEN in tunnel._RUNTIME_SECRETS, "_RUNTIME_SECRETS 中的 frp token 被启动流程清掉"
            assert FRP_TOKEN not in "\n".join(tunnel._LOGS), f"frp 令牌未在日志中脱敏: {list(tunnel._LOGS)}"
            tunnel.stop_tunnel()
            print("[OK] start_tunnel 保留解析公网地址且 TOML frp 令牌全程脱敏（回归防退化）")
        finally:
            for p in created_procs:
                p.terminate()
            tunnel._PROC = None
            tunnel._STATE = "off"
            tunnel.find_frpc, tunnel._frpc_version = orig_find_frpc, orig_ver
            sakura_api.api_request = api_fn
        print("ALL SAKURA FLOW TESTS PASSED")
    finally:
        sakura_api.api_request = old_api
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        (tunnel.CFG_FILE, tunnel.WORK_DIR, tunnel._CFG_CACHE, tunnel._MGR,
         tunnel._STATE, tunnel._MESSAGE, tunnel._LAST_ERR, tunnel._RUNTIME_PUBLIC) = old
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
