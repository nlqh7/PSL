# -*- coding: utf-8 -*-
"""隔离单元测试：异地联机隧道参数/安全/脱敏 与 模组搜索别名规则。

仅用 Python 标准库；临时目录重定向 tunnel.CFG_FILE / WORK_DIR，
绝不读写真实 data/tunnel.json，绝不启动 frpc 子进程或连接外网。

运行：python tests/test_tunnel_and_search.py
"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import tunnel  # noqa: E402
from server import mods_dl  # noqa: E402


def test_tunnel_isolated():
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        old_cfg_file = tunnel.CFG_FILE
        old_work_dir = tunnel.WORK_DIR
        old_cache = tunnel._CFG_CACHE
        try:
            tunnel.CFG_FILE = tdir / "tunnel.json"
            tunnel.WORK_DIR = tdir / "frp_work"
            tunnel._CFG_CACHE = None

            # 1. 初始默认配置为樱花穿透但未填访问密钥 → 未就绪
            cfg0 = tunnel.load_config()
            assert cfg0["provider"] == "sakura", cfg0
            assert tunnel._config_ready(cfg0) is False

            # 2. 空参数启动只报错返回，不污染全局状态为 error
            r_start = tunnel.start_tunnel({"provider": "self", "server_addr": ""})
            assert r_start.get("ok") is False and r_start.get("error"), r_start
            st = tunnel.status()
            assert st["state"] != "error" and st["error"] == "", st
            # 失败参数校验也不应写出空配置文件
            assert not tunnel.CFG_FILE.exists()

            # 3. 各 provider 的就绪判断与命令生成
            c_self = dict(tunnel.DEFAULT_CFG, provider="self", server_addr="203.0.113.10", token="topsecret-frps-tok")
            assert tunnel._config_ready(c_self) is True
            cmd = tunnel._build_command(c_self, 25565)
            assert cmd[1] == "-c" and Path(cmd[2]).is_file(), cmd
            toml_text = Path(cmd[2]).read_text(encoding="utf-8")
            assert "topsecret-frps-tok" in toml_text and "25565" in toml_text

            c_of = dict(tunnel.DEFAULT_CFG, provider="openfrp", user_token="of-secret-token", proxy_id="12345")
            assert tunnel._config_ready(c_of) is True
            # 内置上游 frpc 不支持 -u/-p，未指定定制版 frpc_path 时诚实拒绝
            try:
                tunnel._build_command(c_of, 25565)
                raise AssertionError("openfrp without custom frpc_path must raise")
            except ValueError as e:
                assert "樱花穿透" in str(e)
            # 指定了定制版 OpenFrpc 路径时走 -u -p
            fake_frpc = tdir / "OpenFrpc.exe"
            fake_frpc.write_bytes(b"MZ")
            c_of3 = dict(c_of, frpc_path=str(fake_frpc))
            assert tunnel._build_command(c_of3, 25565)[1:] == ["-u", "of-secret-token", "-p", "12345"]

            # sakura：只需访问密钥即就绪；通过官方 API 拉配置走 -c，不走 -f
            c_sk_only_tok = dict(tunnel.DEFAULT_CFG, provider="sakura", token="sk-secret-token", proxy_id="")
            assert tunnel._config_ready(c_sk_only_tok) is True
            old_resolve = tunnel.sakura_api.resolve_and_prepare
            old_frpc_ver = tunnel._frpc_version
            try:
                tunnel._frpc_version = lambda p: "0.61.1"
                def fake_resolve(tok, lp, preferred_id="", auto_create=True, node_id=0, frpc_version="0.61.1"):
                    assert tok == "sk-secret-token" and lp == 25565
                    return {
                        "tunnel_id": "6789", "tunnel_name": "MCKaiFuTai25565",
                        "public_address": "cn-test-1.natfrp.cloud:23456",
                        "config_text": 'serverAddr = "cn-test-1.natfrp.cloud"\nserverPort = 7000\n\n[[proxies]]\nname = "mc"\ntype = "tcp"\nlocalPort = 25565\nremotePort = 23456\n',
                        "created": True,
                    }
                tunnel.sakura_api.resolve_and_prepare = fake_resolve
                cmd_sk = tunnel._build_command(c_sk_only_tok, 25565)
                assert cmd_sk[1] == "-c" and Path(cmd_sk[2]).is_file(), cmd_sk
                assert "cn-test-1.natfrp.cloud" in Path(cmd_sk[2]).read_text(encoding="utf-8")
                assert tunnel._RUNTIME_PUBLIC == "cn-test-1.natfrp.cloud:23456"
                # 命令行与日志脱敏不泄露 token
                assert "sk-secret-token" not in str(cmd_sk)
                assert "sk-secret-token" not in tunnel._redact('auth.token = "sk-secret-token"', c_sk_only_tok)
            finally:
                tunnel.sakura_api.resolve_and_prepare = old_resolve
                tunnel._frpc_version = old_frpc_ver
            tunnel._remove_toml()

            # custom 缺参数拒绝；合法参数通过
            c_cu_bad = dict(tunnel.DEFAULT_CFG, provider="custom")
            assert tunnel._config_ready(c_cu_bad) is False
            try:
                tunnel._build_command(c_cu_bad, 25565)
                raise AssertionError("custom empty args must raise")
            except ValueError:
                pass
            c_cu_ok = dict(tunnel.DEFAULT_CFG, provider="custom", extra_args="-c C:\\frpc\\custom.toml")
            assert tunnel._config_ready(c_cu_ok) is True

            # 端口越界拒绝
            try:
                tunnel._build_command(dict(c_self, remote_port=70000), 25565)
                raise AssertionError("out-of-range remote_port must raise")
            except ValueError:
                pass

            # 4. 保存配置后 status()/save_config() 返回 JSON 绝不带 token 明文
            sv = tunnel.save_config({
                "provider": "openfrp", "user_token": "of-super-secret-utoken",
                "proxy_id": "777", "server_addr": "node.example.com", "remote_port": 25565,
            })
            assert sv.get("ok"), sv
            raw = tunnel.load_config()
            assert raw["user_token"] == "of-super-secret-utoken"
            st_json = json.dumps(tunnel.status(), ensure_ascii=False)
            sv_json = json.dumps(sv, ensure_ascii=False)
            assert "of-super-secret-utoken" not in st_json, st_json
            assert "of-super-secret-utoken" not in sv_json, sv_json

            # 空 token 表示保留旧 token，不清空
            tunnel.save_config({"provider": "openfrp", "user_token": ""})
            assert tunnel.load_config()["user_token"] == "of-super-secret-utoken"
            tunnel.save_config({"provider": "openfrp", "clear_user_token": True})
            assert tunnel.load_config()["user_token"] == ""
        finally:
            tunnel.CFG_FILE = old_cfg_file
            tunnel.WORK_DIR = old_work_dir
            tunnel._CFG_CACHE = old_cache


def test_search_alias_rules():
    # 通用分类词不能被劫持成特定模组
    assert mods_dl._expand_query_alias("优化") == "优化"
    assert mods_dl._expand_query_alias("网络") == "网络"
    # 精确中文名/昵称映射
    assert mods_dl._expand_query_alias("锂") == "lithium"
    assert mods_dl._expand_query_alias("铁氧体") == "ferrite-core"
    assert mods_dl._expand_query_alias("机械动力") == "create"
    assert mods_dl._expand_query_alias("Lithium") == "lithium"
    # 本地穿透二进制已随项目内置存在
    assert tunnel.find_frpc({}) and Path(tunnel.find_frpc({})).is_file()


if __name__ == "__main__":
    test_tunnel_isolated()
    test_search_alias_rules()
    print("TUNNEL & SEARCH ALIAS TESTS PASSED")
