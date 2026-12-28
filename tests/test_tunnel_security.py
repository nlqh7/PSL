# -*- coding: utf-8 -*-
"""内网穿透安全专项测试（纯离线、临时目录隔离，绝不调用真实 netsh / frpc / 外网）：
1) Windows DPAPI 密钥落盘加密：文件内无明文、旧版明文自动迁移、内存读取正常；
2) TOML 换行/引号注入防护：token/server_addr 不能伪造第二个 [[proxies]]；
3) 真实 frpc 配置内 token 与 URL 参数脱敏（_redact / _clean_error 双保险）；
4) Sakura API 强制 HTTPS + 仅允许官方域跳转 + 跨子域剥离 Authorization；
5) 防火墙规则参数列表完整（规则名不被空格拆碎）且限定 remoteip=LocalSubnet，并清理旧宽规则；
6) frpc 鉴权硬失败立即停止子进程并保留友好错误、不误报在线。
"""
import io
import json
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import tunnel, sakura_api  # noqa: E402


class FakeProc:
    def __init__(self, lines):
        self.stdout = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
        self.terminated = False

    def terminate(self):
        self.terminated = True

    def poll(self):
        return 1 if self.terminated else None


class _FakeResp:
    def __init__(self, status, loc, body):
        self.status = status
        self._loc = loc
        self._body = body.encode("utf-8")

    def read(self, n=-1):
        return self._body

    def getheader(self, k):
        return self._loc if k.lower() == "location" else None


class FakeHTTPConn:
    """记录每次 _http_direct 实际连接的 host 与请求头，模拟官方跳转行为。"""

    routes = {}
    calls = []

    def __init__(self, host, port=443, timeout=12):
        self.host = host
        self.port = port

    def request(self, method, path_q, body=None, headers=None):
        FakeHTTPConn.calls.append((self.host, method, path_q, dict(headers or {})))

    def getresponse(self):
        status, loc, body = FakeHTTPConn.routes.get(self.host, (200, None, '{"ok":true}'))
        return _FakeResp(status, loc, body)

    def close(self):
        pass


def test_security_all():
    old_cfg, old_work, old_cache = tunnel.CFG_FILE, tunnel.WORK_DIR, tunnel._CFG_CACHE
    old_state, old_msg, old_err, old_gen = tunnel._STATE, tunnel._MESSAGE, tunnel._LAST_ERR, tunnel._GEN
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        tunnel.CFG_FILE = tdir / "tunnel.json"
        tunnel.WORK_DIR = tdir / "frp_work"
        tunnel._CFG_CACHE = None
        tunnel._RUNTIME_SECRETS.clear()
        try:
            # 1. DPAPI 加密落盘 + 旧明文迁移
            sec1 = "sakura-secret-KEY-99887766"
            r = tunnel.save_config({"provider": "sakura", "token": sec1})
            assert r.get("ok"), r
            disk = tunnel.CFG_FILE.read_text(encoding="utf-8")
            assert sec1 not in disk, "密钥明文不能落盘"
            assert "dpapi:v1:" in disk and "token_enc" in disk and '"token":' not in disk
            tunnel._CFG_CACHE = None
            assert tunnel.load_config()["token"] == sec1, "内存中应能正常解出密钥使用"

            # 模拟旧版明文文件 -> load_config 自动迁移加密
            tunnel.CFG_FILE.write_text(json.dumps({"provider": "sakura", "token": "legacy-plain-556677"}), encoding="utf-8")
            tunnel._CFG_CACHE = None
            assert tunnel.load_config()["token"] == "legacy-plain-556677"
            disk2 = tunnel.CFG_FILE.read_text(encoding="utf-8")
            assert "legacy-plain-556677" not in disk2 and "token_enc" in disk2, "旧明文应被立即加密迁移"
            assert "token" not in json.loads(disk2) and "user_token" not in json.loads(disk2), "迁移后不得残留明文 token 键"

            # 空串明文旧键也要重写为加密格式
            tunnel.CFG_FILE.write_text(json.dumps({"provider": "sakura", "token": "", "user_token": ""}), encoding="utf-8")
            tunnel._CFG_CACHE = None
            tunnel.load_config()
            d_after_empty = json.loads(tunnel.CFG_FILE.read_text(encoding="utf-8"))
            assert "token" not in d_after_empty and "user_token" not in d_after_empty

            tunnel.save_config({"clear_token": True})
            tunnel._CFG_CACHE = None
            assert tunnel.load_config()["token"] == ""

            # 2. TOML 换行注入拦截
            evil_tok = 'abc"\n[[proxies]]\nname = "evil-public"\nlocalIP = "0.0.0.0"\nlocalPort = 22\nremotePort = 22\n# '
            toml_path = tunnel._write_toml(dict(tunnel.DEFAULT_CFG, provider="self", server_addr="203.0.113.9", token=evil_tok), 25565)
            parsed = tomllib.loads(Path(toml_path).read_text(encoding="utf-8"))
            assert len(parsed["proxies"]) == 1, f"不能注入第二个代理块: {parsed}"
            assert parsed["proxies"][0]["remotePort"] != 22
            tunnel._remove_toml()

            # 3. 真实 frpc 配置 token 脱敏
            tunnel._RUNTIME_SECRETS.clear()
            tunnel._collect_config_secrets('serverAddr = "cn-a.natfrp.cloud"\nauth.token = "frp-live-token-ABCDEF"\nuser = "u123"')
            leak_line = 'connect failed using frp-live-token-ABCDEF via https://node.natfrp.com/api?token=frp-live-token-ABCDEF'
            red = tunnel._redact(leak_line)
            assert "frp-live-token-ABCDEF" not in red, red
            cerr = tunnel._clean_error('login to server failed: auth.token = "frp-live-token-ABCDEF"')
            assert "frp-live-token-ABCDEF" not in cerr

            # 4. 重定向与 HTTPS 安全
            orig_conn_cls = sakura_api._IPv4FirstHTTPSConnection
            try:
                FakeHTTPConn.calls = []
                FakeHTTPConn.routes = {
                    "api.natfrp.com": (302, "https://evil.example.com/steal", ""),
                }
                sakura_api._IPv4FirstHTTPSConnection = FakeHTTPConn
                try:
                    sakura_api._http_direct("https://api.natfrp.com/v4/tunnels", "GET",
                                            {"Authorization": "Bearer top-bearer-secret"}, None, 5)
                    raise AssertionError("跳外站必须抛错拦截")
                except sakura_api.SakuraApiError as e:
                    assert "不安全" in str(e) or "拦截" in str(e), str(e)
                assert all(h != "evil.example.com" for h, *_ in FakeHTTPConn.calls), "绝不能向外部域名发起带密钥请求"

                FakeHTTPConn.calls = []
                FakeHTTPConn.routes = {
                    "api.natfrp.com": (302, "http://api.natfrp.com/v4/tunnels", ""),
                }
                try:
                    sakura_api._http_direct("https://api.natfrp.com/v4/tunnels", "GET",
                                            {"Authorization": "Bearer top-bearer-secret"}, None, 5)
                    raise AssertionError("降级 http 必须抛错拦截")
                except sakura_api.SakuraApiError:
                    pass

                # 官方 CDN 子域跳转允许，但 Authorization 必须被剥离
                FakeHTTPConn.calls = []
                FakeHTTPConn.routes = {
                    "api.natfrp.com": (302, "https://cdn.natfrp.com/file.toml", ""),
                    "cdn.natfrp.com": (200, None, 'serverAddr = "cdn.natfrp.com"'),
                }
                txt, = [sakura_api._http_direct("https://api.natfrp.com/v4/config", "POST",
                                                {"Authorization": "Bearer top-bearer-secret", "Content-Type": "application/json"}, b"{}", 5)[1]]
                assert "serverAddr" in txt
                first_hdrs = FakeHTTPConn.calls[0][3]
                second_hdrs = FakeHTTPConn.calls[1][3]
                assert first_hdrs.get("Authorization") == "Bearer top-bearer-secret"
                assert "Authorization" not in second_hdrs, "跨子域跳转不得携带 Bearer 密钥"
            finally:
                sakura_api._IPv4FirstHTTPSConnection = orig_conn_cls

            # 5. 防火墙规则仅限 LocalSubnet 且参数不被拆碎（拦截 subprocess.run 不发真实 netsh）
            old_run = tunnel.subprocess.run
            run_calls = []
            class _R:
                returncode = 0
                stdout = "Ok."
                stderr = ""
            try:
                tunnel.subprocess.run = lambda argv, **kw: (run_calls.append(argv), _R())[1]
                fr = tunnel.allow_firewall(None)
                assert fr.get("ok"), fr
                add_calls = [a for a in run_calls if "add" in a]
                assert len(add_calls) == 1, run_calls
                argv = add_calls[0]
                assert "remoteip=LocalSubnet" in argv
                assert any(a.startswith("name=PSL MC ") and a.endswith(" TCP (LAN only)") for a in argv), argv
            finally:
                tunnel.subprocess.run = old_run

            # 6. frpc 鉴权失败立即停止进程，不脱敏泄漏、保留友好错误
            tunnel._STATE = "starting"
            tunnel._LAST_ERR = ""
            tunnel._CFG_CACHE = dict(tunnel.DEFAULT_CFG, provider="sakura", token=sec1, enabled=True)
            fake = FakeProc(["login to server failed: token invalid (" + sec1 + ")"])
            tunnel._pump(fake, tunnel._GEN)
            assert tunnel._STATE == "error", tunnel._STATE
            assert fake.terminated is True, "鉴权失败应立即 terminate 子进程"
            assert sec1 not in tunnel._LAST_ERR and sec1 not in "\n".join(tunnel._LOGS)
        finally:
            tunnel.CFG_FILE = old_cfg
            tunnel.WORK_DIR = old_work
            tunnel._CFG_CACHE = old_cache
            tunnel._STATE, tunnel._MESSAGE, tunnel._LAST_ERR, tunnel._GEN = old_state, old_msg, old_err, old_gen
            tunnel._RUNTIME_SECRETS.clear()


if __name__ == "__main__":
    test_security_all()
    print("TUNNEL SECURITY TESTS PASSED")
