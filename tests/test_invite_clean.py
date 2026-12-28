# -*- coding: utf-8 -*-
"""邀请联机页重构后端专项测试（纯临时目录隔离，绝不启动真实服务器、不碰真实实例与真实 netsh）。

覆盖：
1. invite_diagnose 各真实分支：未运行 / 启动中 / 正常 / 白名单未含朋友 / server-ip=127.0.0.1 / 端口被非 Java 占用 / 公网穿透在线
2. 排序权重 err < warn < ok < info；健康时不重复刷「服务端运行」绿行；online-mode 以 info 如实说明而非假黄标；无本机双端模组伪一致性项
3. add_whitelist 运行中热重载（whitelist reload）、非本软件启动无法热重载如实提示、未运行下次生效、白名单未开启提示、非法 ID 拒绝、重复拦截不重发
4. clear_server_ip_binding 先备份 server.properties.bak-bind-*（字节哈希一致）再置空且不改其它键，同秒连续两次不覆盖备份
5. _host_only_vnic_ips 解析 ipconfig 识别 VMware/VirtualBox/WSL 网卡 IP 不误杀 WLAN；addresses() 不再硬排 172 段
6. 隔离随机端口 HTTP 服务实测 /api/invite/diagnose、/api/invite/clear-server-ip、/api/players/whitelist 真实路由联通

运行：python tests/test_invite_clean.py
"""
import hashlib
import http.server
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def build_iso(tmp: Path):
    iso = tmp / "app"
    shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
    srv = tmp / "srv_iso"
    (srv / "mods").mkdir(parents=True)
    (srv / "server.properties").write_text(
        "server-port=25565\nonline-mode=false\nwhite-list=true\nmotd=测试服 Motd\nserver-ip=\n",
        encoding="utf-8",
    )
    settings = {
        "http_port": 0, "server_dir": str(srv), "client_mods_dir": str(tmp / "client_mods"),
        "java_path": "java", "launch_arg_file": "args.txt", "auto_clean_before_start": False,
    }
    (iso / "settings.json").write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    inst = {
        "active": "default",
        "list": [{"id": "default", "name": "隔离联机实例", "dir": str(srv), "mc": "1.21.1", "loader": "NeoForge 21.1.192"}],
    }
    (iso / "instances.json").write_text(json.dumps(inst, ensure_ascii=False), encoding="utf-8")
    sys.path.insert(0, str(iso))
    for name in [k for k in list(sys.modules) if k == "server" or k.startswith("server.")]:
        del sys.modules[name]
    from server.manager import ServerManager
    from server import web as web_mod, tunnel as tunnel_mod
    mgr = ServerManager()
    assert Path(mgr.server_dir()).resolve() == srv.resolve(), mgr.server_dir()
    return mgr, srv, web_mod, tunnel_mod


def find_check(data, key):
    for c in data["checks"]:
        if c["key"] == key:
            return c
    return None


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_invite_test_"))
    httpd = None
    try:
        mgr, srv, web_mod, tunnel_mod = build_iso(tmp)
        from server.props import read_props, write_props

        # 1. 未运行 / 启动中分支
        mgr.status = "stopped"
        mgr.is_running = lambda: False
        mgr.port_info = lambda port=None: {"listening": False, "port": port or 25565, "pid": None, "process": "", "is_java": False, "is_self": False}
        mgr._host_vnic_cache = {"at": __import__("time").time(), "ips": set()}
        d = mgr.invite_diagnose("Steve_Friend")
        assert d["ok"] is True and d["running"] is False
        rc = find_check(d, "running")
        assert rc and rc["level"] == "err" and rc["action"]["target"] == "overview", rc
        assert find_check(d, "mods") is None, "伪双端模组一致性不应出现在邀请诊断"
        assert find_check(d, "loopback") is None
        weights = {"err": 0, "warn": 1, "ok": 2, "info": 3}
        lv = [weights[c["level"]] for c in d["checks"]]
        assert lv == sorted(lv), f"检查项未按严重度排序: {lv}"

        mgr.status = "starting"
        d_start = mgr.invite_diagnose("")
        assert find_check(d_start, "running")["level"] == "warn"
        print("[OK] 未运行/启动中分支与严重度排序通过")

        # 2. 运行中 + 白名单开启但朋友不在名单；online-mode 不刷黄标只以 info 说明
        cmd_calls = []
        mgr.status = "running"
        mgr.is_running = lambda: True
        mgr.command = lambda cmd, *a, **k: (cmd_calls.append(cmd), {"ok": True})[1]
        mgr.port_info = lambda port=None: {"listening": True, "port": port or 25565, "pid": 43210, "process": "java.exe", "is_java": True, "is_self": True}
        d = mgr.invite_diagnose("Steve_Friend")
        assert d["running"] is True and find_check(d, "port")["level"] == "ok"
        assert find_check(d, "running") is None, "运行时不应再额外塞一条「服务端正在运行」绿行"
        wlc = find_check(d, "whitelist")
        assert wlc["level"] == "err" and wlc["action"]["type"] == "add_wl" and wlc["action"]["name"] == "Steve_Friend", wlc
        # online-mode=false 当前在 whitelist 分支 detail 体现 info；单独测 online-mode=true 且 white-list=false 不得为 warn
        write_props(srv, {"white-list": "false", "online-mode": "true"})
        d_om = mgr.invite_diagnose("")
        wl_om = find_check(d_om, "whitelist")
        assert wl_om["level"] == "info" and "online-mode=true" in wl_om["detail"], wl_om
        assert d_om["summary"]["warn"] == 0 and d_om["summary"]["err"] == 0, d_om["summary"]
        write_props(srv, {"white-list": "true", "online-mode": "false"})
        print("[OK] 运行中白名单精准拦截与 online-mode 不刷黄标通过")

        # 2b. 加白名单热重载与各类边界提示
        before_cmds = len(cmd_calls)
        r = mgr.add_whitelist("Steve_Friend")
        assert r["ok"] is True and r.get("reloaded") is True and "已执行 whitelist reload" in r["msg"], r
        assert "whitelist reload" in cmd_calls[before_cmds:], cmd_calls
        wl = json.loads((srv / "whitelist.json").read_text(encoding="utf-8"))
        assert any(str(x.get("name", "")).lower() == "steve_friend" for x in wl), wl

        # 复检 → whitelist 变 ok 且无多余按钮
        d2 = mgr.invite_diagnose("Steve_Friend")
        w2 = find_check(d2, "whitelist")
        assert w2["level"] == "ok" and w2["action"] is None, w2

        # 重复加白（大小写不同）→ already 且不发指令
        before_cmds = len(cmd_calls)
        r2 = mgr.add_whitelist("steve_friend")
        assert r2.get("ok") is False and r2.get("already") is True
        assert len(cmd_calls) == before_cmds

        # 运行中但非本软件启动（command 返回失败）→ 如实提示重启生效
        mgr.command = lambda cmd, *a, **k: {"ok": False, "error": "当前后端不是启动方，无法发送控制台指令"}
        r_pid = mgr.add_whitelist("NotSelfPidUser")
        assert r_pid["ok"] is True and r_pid["reloaded"] is False and "重启服务器后生效" in r_pid["msg"], r_pid
        mgr.command = lambda cmd, *a, **k: (cmd_calls.append(cmd), {"ok": True})[1]

        # 停止时：white-list=true → 下次启动生效（不谎称 white-list 没开）
        mgr.status = "stopped"
        mgr.is_running = lambda: False
        before_cmds = len(cmd_calls)
        r3 = mgr.add_whitelist("Alex_2026")
        assert r3["ok"] is True and r3.get("reloaded") is False and "下次启动" in r3["msg"], r3
        assert len(cmd_calls) == before_cmds

        # white-list=false 时明确告知白名单未开启
        write_props(srv, {"white-list": "false"})
        r4 = mgr.add_whitelist("Third_Guy")
        assert r4["ok"] is True and "white-list=false" in r4["msg"], r4
        # 非法游戏 ID（中文/昵称）直接拒绝且不写坏 whitelist.json
        wl_before_bad = (srv / "whitelist.json").read_bytes()
        r_bad = mgr.add_whitelist("老张的昵称")
        assert r_bad["ok"] is False and "字母" in r_bad["error"], r_bad
        assert (srv / "whitelist.json").read_bytes() == wl_before_bad
        write_props(srv, {"white-list": "true"})
        print("[OK] 加白名单热重载/非本进程重载失败兜底/停止态/未开启/非法ID全部通过")

        # 3. server-ip=127.0.0.1 错绑分支 + 清空先备份、同秒连点不覆盖
        mgr.status = "running"
        mgr.is_running = lambda: True
        write_props(srv, {"server-ip": "127.0.0.1", "server-port": "25565"})
        hash_before = sha256_file(srv / "server.properties")
        d3 = mgr.invite_diagnose("Steve_Friend")
        c_ip = find_check(d3, "server_ip")
        assert c_ip and c_ip["level"] == "err" and c_ip["action"]["type"] == "clear_server_ip", c_ip

        cr = mgr.clear_server_ip_binding()
        assert cr["ok"] is True, cr
        baks = list(srv.glob("server.properties.bak-bind-*"))
        assert len(baks) == 1, f"备份文件数量异常: {baks}"
        assert sha256_file(baks[0]) == hash_before
        props_after = read_props(srv)
        assert props_after.get("server-ip", "") == ""
        assert props_after.get("server-port") == "25565"
        assert props_after.get("motd") == "测试服 Motd"
        assert find_check(mgr.invite_diagnose("Steve_Friend"), "server_ip") is None

        # 同一秒再写回再清空一次：新备份是新序号文件，第一次原始备份不被覆盖
        write_props(srv, {"server-ip": "127.0.0.1"})
        cr2 = mgr.clear_server_ip_binding()
        assert cr2["ok"] is True
        baks2 = list(srv.glob("server.properties.bak-bind-*"))
        assert len(baks2) == 2, f"同秒第二次备份不应覆盖第一次: {baks2}"
        print("[OK] server-ip 诊断与防覆盖备份先行清空通过")

        # 4. 端口被非 Java 程序占用 → err + 跳工具箱
        mgr.port_info = lambda port=None: {"listening": True, "port": port or 25565, "pid": 888, "process": "nginx.exe", "is_java": False, "is_self": False}
        d4 = mgr.invite_diagnose("")
        cp = find_check(d4, "port")
        assert cp["level"] == "err" and cp["action"]["target"] == "tools", cp
        mgr.port_info = lambda port=None: {"listening": False, "port": port or 25565, "pid": None, "process": "", "is_java": False, "is_self": False}
        assert find_check(mgr.invite_diagnose(""), "port")["level"] == "warn"  # running=True 但暂未监听到
        mgr.port_info = lambda port=None: {"listening": True, "port": port or 25565, "pid": 43210, "process": "java.exe", "is_java": True, "is_self": True}
        print("[OK] 端口被占/未监听分支通过")

        # 5. 公网穿透在线给公网地址
        orig_tun_status = tunnel_mod.status
        tunnel_mod.status = lambda: {"state": "running", "public_address": "frp-foo.com:32145"}
        try:
            d5 = mgr.invite_diagnose("Steve_Friend")
            assert d5["public_addr"] == "frp-foo.com:32145", d5["public_addr"]
            scope_c = find_check(d5, "addr_scope")
            assert "frp-foo.com:32145" in scope_c["detail"]
        finally:
            tunnel_mod.status = orig_tun_status
        print("[OK] 隧道公网地址检查项通过")

        # 6. ipconfig 虚拟网卡解析 + 172 段硬排除已移除
        sample_ipconfig = (
            "Windows IP 配置\n"
            "无线局域网适配器 WLAN:\n"
            "   IPv4 地址 . . . . . . . . . . . . : 192.168.31.42\n"
            "以太网适配器 VMware Network Adapter VMnet1:\n"
            "   IPv4 地址 . . . . . . . . . . . . : 192.168.56.1\n"
            "以太网适配器 VMware Network Adapter VMnet8:\n"
            "   IPv4 地址 . . . . . . . . . . . . : 192.168.137.1\n"
            "以太网适配器 vEthernet (WSL (Hyper-V firewall)):\n"
            "   IPv4 地址 . . . . . . . . . . . . : 172.25.16.1\n"
        )
        from types import SimpleNamespace
        orig_run = subprocess.run
        subprocess.run = lambda *a, **k: SimpleNamespace(stdout=sample_ipconfig, returncode=0)
        try:
            mgr._host_vnic_cache = None
            vips = mgr._host_only_vnic_ips()
        finally:
            subprocess.run = orig_run
        assert vips == {"192.168.56.1", "192.168.137.1", "172.25.16.1"}, vips
        assert "192.168.31.42" not in vips
        from server import manager as mgr_mod
        src = Path(mgr_mod.__file__).resolve().read_text(encoding="utf-8")
        addr_fn_src = src[src.index("    def addresses(self):"):src.index("    def _virtual_nic_map(self):")]
        assert '"172." not in' not in addr_fn_src, "addresses 仍残留 172 段一刀切排除"
        print("[OK] 虚拟网卡识别与 172 段不误杀检查通过")

        # 7. 隔离 HTTP 路由端到端（带真实 WEB_TOKEN）
        web_mod.init_web(mgr)
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), web_mod.Handler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"

        def post(path, payload):
            req = urllib.request.Request(
                base + path, data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-MCSC-Token": web_mod.WEB_TOKEN},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                return json.loads(resp.read().decode("utf-8"))

        h_d = post("/api/invite/diagnose", {"friend_id": "HttpFriend_1"})
        assert h_d.get("ok") is True and h_d.get("friend_id") == "HttpFriend_1", h_d

        h_w = post("/api/players/whitelist", {"name": "HttpFriend_1"})
        assert h_w.get("ok") is True and h_w.get("reloaded") is True, h_w

        write_props(srv, {"server-ip": "127.0.0.1"})
        h_c = post("/api/invite/clear-server-ip", {})
        assert h_c.get("ok") is True, h_c
        assert read_props(srv).get("server-ip", "") == ""
        assert len(list(srv.glob("server.properties.bak-bind-*"))) >= 3
        print("[OK] 三条 HTTP 路由端到端联通通过")
        print("ALL INVITE CLEAN TESTS PASSED")
    finally:
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
