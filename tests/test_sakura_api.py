# -*- coding: utf-8 -*-
"""sakura_api 隔离单元测试：用内存假 opener 验证 API 协议、自动选隧道/建隧道、配置解析与脱敏。

运行：python tests/test_sakura_api.py
"""
import io
import json
import sys
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import sakura_api  # noqa: E402


class FakeResponse:
    def __init__(self, body, status=200):
        self._body = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def open(self, req, timeout=12):
        url = req.full_url
        body = req.data.decode("utf-8") if req.data else None
        self.calls.append((req.get_method(), url, body, req.get_header("Authorization")))
        status, payload = self.handler(req.get_method(), url, body)
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        if status >= 400:
            raise urllib.error.HTTPError(url, status, "err", {}, io.BytesIO(text.encode("utf-8")))
        return FakeResponse(text, status)


def test_bad_token_real_shape():
    def handler(method, url, body):
        # 与真实探测一致：HTTP 500 + body {"code":401,"msg":"访问密钥无效"}
        return 500, {"code": 401, "msg": "访问密钥无效"}
    op = FakeOpener(handler)
    try:
        sakura_api.api_request("/tunnels", token="bad-secret-token-123", opener=op)
        raise AssertionError("must raise on invalid token")
    except sakura_api.SakuraApiError as e:
        assert "访问密钥无效" in str(e)
        # 错误字符串绝不回显密钥本身
        assert "bad-secret-token-123" not in str(e)


def test_match_existing_tunnel_and_config_parse():
    def handler(method, url, body):
        if url.endswith("/tunnels") and method == "GET":
            return 200, [
                {"id": 11, "name": "Web", "type": "tcp", "node": 5, "status": 0, "online": False, "local_ip": "127.0.0.1", "local_port": 8080, "remote": "10001"},
                {"id": 22, "name": "MinecraftServer", "type": "tcp", "node": 5, "status": 0, "online": True, "local_ip": "127.0.0.1", "local_port": 25565, "remote": "10002"},
                {"id": 33, "name": "MCKaiFuTai25565", "type": "tcp", "node": 5, "status": 0, "online": False, "local_ip": "127.0.0.1", "local_port": 25565, "remote": "10003"},
            ]
        if url.endswith("/tunnel/config") and method == "POST":
            assert json.loads(body)["frpc"] == "0.61.1"
            assert json.loads(body)["query"] == "33"
            return 200, 'serverAddr = "cn-test.natfrp.cloud"\nserverPort = 7000\n\n[[proxies]]\nname = "mc"\ntype = "tcp"\nlocalIP = "127.0.0.1"\nlocalPort = 25565\nremotePort = 10003\n'
        raise AssertionError(f"unexpected call {method} {url}")

    op = FakeOpener(handler)
    res = sakura_api.resolve_and_prepare("good-secret-token", 25565, opener=op)
    # 优先选本地端口匹配且当前未在线（online=false）的本软件隧道，避免 proxy conflict
    assert res["tunnel_id"] == "33" and res["created"] is False
    assert res["public_address"] == "cn-test.natfrp.cloud:10003"
    # 没有发起任何新建隧道 POST /tunnels
    assert not any(m == "POST" and u.endswith("/tunnels") for m, u, *_ in op.calls)


def test_auto_create_when_no_matching_tunnel():
    def handler(method, url, body):
        if url.endswith("/tunnels") and method == "GET":
            return 200, []
        if url.endswith("/user/info"):
            return 200, {"name": "Tester", "group": {"level": 0}, "traffic": [0, 2147483648], "speed": "10 Mbps"}
        if url.endswith("/nodes"):
            return 200, {
                "5": {"name": "满员节点", "host": "full.natfrp.cloud", "vip": 0, "flag": 8},              # flag 无 4 → 不可创建
                "6": {"name": "上海多线-普通", "host": "sh-multiline.natfrp.cloud", "vip": 0, "flag": 4 | 8 | 2048},  # 最佳候选
                "7": {"name": "VIP节点", "host": "vip.natfrp.cloud", "vip": 1, "flag": 4 | 8 | 2048},      # vip 超用户等级 → 跳过
                "8": {"name": "离线节点", "host": "off.natfrp.cloud", "vip": 0, "flag": 4 | 512},          # 离线 → 跳过
            }
        if url.endswith("/tunnels") and method == "POST":
            p = json.loads(body)
            assert p["node"] == 6 and p["type"] == "tcp" and p["local_port"] == 25565 and p["local_ip"] == "127.0.0.1"
            assert "token" not in p  # 密钥通过 Bearer Header 传，不塞进 body
            return 201, {"id": 8899, "name": p["name"], "remote": "23456"}
        if url.endswith("/tunnel/config"):
            return 200, 'serverAddr = "sh-multiline.natfrp.cloud"\nserverPort = 7000\n\n[[proxies]]\nname = "MCKaiFuTai25565"\ntype = "tcp"\nlocalPort = 25565\nremotePort = 23456\n'
        raise AssertionError(f"unexpected call {method} {url}")

    op = FakeOpener(handler)
    res = sakura_api.resolve_and_prepare("good-secret-token", 25565, opener=op)
    assert res["tunnel_id"] == "8899" and res["created"] is True
    assert res["public_address"] == "sh-multiline.natfrp.cloud:23456"
    # Bearer 头确实携带了密钥，但返回对象里不含密钥
    assert any(h == "Bearer good-secret-token" for _, _, _, h in op.calls if h)
    assert "good-secret-token" not in json.dumps(res, ensure_ascii=False)


def test_list_account_tunnels_summary():
    def handler(method, url, body):
        if url.endswith("/user/info"):
            return 200, {"name": "小白同学", "group": {"name": "普通用户", "level": 0}, "speed": "10 Mbps", "traffic": [0, 3221225472]}
        if url.endswith("/nodes"):
            return 200, {"9": {"name": "广州电信", "host": "gz-9.natfrp.cloud", "vip": 0, "flag": 12}}
        if url.endswith("/tunnels"):
            return 200, [
                {"id": 1, "name": "旧服", "type": "tcp", "node": 9, "status": 0, "online": False, "local_port": 25565, "remote": "31234"},
                {"id": 2, "name": "被封的", "type": "tcp", "node": 9, "status": 2, "online": False, "local_port": 25565, "remote": "31235"},
            ]
        raise AssertionError(url)

    r = sakura_api.list_account_tunnels("tok-abc", 25565, opener=FakeOpener(handler))
    assert r["ok"] is True
    assert r["account"]["name"] == "小白同学" and r["account"]["traffic_gb"] == 3.0
    assert len(r["tunnels"]) == 1  # 过滤掉 status=2 封禁隧道
    assert r["tunnels"][0]["public_address"] == "gz-9.natfrp.cloud:31234"
    assert r["tunnels"][0]["matches_port"] is True
    assert "tok-abc" not in json.dumps(r, ensure_ascii=False)


if __name__ == "__main__":
    test_bad_token_real_shape()
    test_match_existing_tunnel_and_config_parse()
    test_auto_create_when_no_matching_tunnel()
    test_list_account_tunnels_summary()
    print("SAKURA API ISOLATED TESTS PASSED")
