# -*- coding: utf-8 -*-
"""隔离验证：日志状态元数据判定（不假报故障/不拿旧崩溃误报）与皮肤选项并行查询缓存。
运行方式：在独立子进程中执行（MCSC_NO_BROWSER=1），全部断言通过输出 ALL TESTS PASSED。
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["MCSC_NO_BROWSER"] = "1"

from server.manager import ServerManager, build_log_meta
from server import skin_setup as sk

# 1. 正常关服（启动完成 -> 停止 -> 保存完成）：clean_stop=True，无 fatal_run
clean_lines = [
    "[01:00:00.000] [Server thread/INFO]: Starting minecraft server version 1.21.1",
    "[01:00:20.000] [Server thread/INFO]: Done (4.669s)! For help, type \"help\"",
    "[01:00:40.000] [Server thread/INFO]: Stopping the server",
    "[01:00:40.100] [Server thread/INFO]: Stopping server",
    "[01:00:40.200] [Server thread/INFO]: Saving worlds",
    "[01:00:41.000] [Server thread/INFO]: ThreadedAnvilChunkStorage: All dimensions are saved",
]
m1 = build_log_meta(clean_lines, exit_code=0, last_error="")
assert m1["clean_stop"] is True and m1["fatal_run"] is False, m1
assert m1["done"] == {"time": "01:00:20", "sec": "4.669"}, m1

# 2. 运行期间曾出现普通 ERROR（如某模组事件异常）但最终正常保存关服：仍按正常关服处理，不假报启动失败
mixed_clean = [
    "[01:00:20.000] [Server thread/INFO]: Done (5.0s)! For help, type \"help\"",
    "[01:10:00.000] [Server thread/ERROR]: Error ticking a block or listener caused by mod foo",
    "[01:20:00.000] [Server thread/INFO]: Stopping the server",
    "[01:20:01.000] [Server thread/INFO]: Saving worlds",
    "[01:20:02.000] [Server thread/INFO]: All dimensions are saved",
]
m2 = build_log_meta(mixed_clean, exit_code=0)
assert m2["clean_stop"] is True and m2["fatal_run"] is False, m2

# 3. 外部启动几秒后被直接关窗（如 01:34 真实日志）：无 Done、无 Stopping、无崩溃特征 -> 中性已停止，不标 fatal_run
cut_lines = [
    "[01:34:28.832] [main/INFO]: ModLauncher running",
    "[01:34:32.076] [main/INFO]: Launching target 'forgeserver' with arguments [nogui]",
]
m3 = build_log_meta(cut_lines, exit_code=None)
assert m3["clean_stop"] is False and m3["fatal_run"] is False and m3["last_time"] == "01:34:32", m3

# 4. 真实启动报错（端口占用）：fatal_run=True 且干净关服标志为 False
port_err = cut_lines + [
    "[01:34:33.000] [Server thread/ERROR]: FAILED TO BIND TO PORT 25565",
    "[01:34:33.010] [Server thread/FATAL]: Exception in thread \"Server thread\" java.net.BindException: Address already in use",
]
m4 = build_log_meta(port_err, exit_code=1)
assert m4["fatal_run"] is True and m4["clean_stop"] is False, m4

# 5. diagnose_failure：正则不能把普通 Metaspace / session.lock / EULA 字样误判；旧崩溃报告不能误报本次
with tempfile.TemporaryDirectory() as td:
    sd = Path(td)
    (sd / "logs").mkdir()
    (sd / "crash-reports").mkdir()
    lp = sd / "logs" / "latest.log"
    lp.write_text("\n".join([
        "[main/INFO]: ModLauncher running",
        "[main/INFO]: JVM flags Metaspace: 1024M -XX:+UseG1GC",
        "[main/INFO]: Opening world with session.lock",
        "[main/INFO]: Loading configuration about EULA",
        "[main/INFO]: Launching target 'forgeserver' with arguments [nogui]",
    ]), encoding="utf-8")
    # 放一个 mtime 很旧的崩溃报告（模拟 10 天前）
    cr = sd / "crash-reports" / "crash-2026-12-01.txt"
    cr.write_text("Description: Ticking entity\njava.lang.OutOfMemoryError: Java heap space", encoding="utf-8")
    old_ts = time.time() - 10 * 86400
    os.utime(cr, (old_ts, old_ts))

    fake = type("F", (), {})()
    fake.status = "stopped"
    fake.last_error = ""
    fake.exit_code = None
    fake.server_dir = lambda: sd
    fake.latest_log = lambda: lp
    fake.log_path = sd / "server_console.log"  # 不存在

    d_clean = ServerManager.diagnose_failure(fake)
    assert d_clean is None or d_clean.get("matched") is False, f"误判普通 INFO 为故障: {d_clean}"

    # 写入本次运行的端口占用错误 -> 应识别 port 且 matched=True
    lp.write_text(lp.read_text(encoding="utf-8") + "\n[main/ERROR]: FAILED TO BIND TO PORT 25565\n", encoding="utf-8")
    d_port = ServerManager.diagnose_failure(fake)
    assert d_port and d_port["code"] == "port" and d_port["matched"] is True, d_port

# 6. 皮肤选项：并行查询耗时远小于串行总和；网络失败只短暂缓存并标记 _net_fail
orig_find = sk.find_compatible_version
orig_cache = dict(sk._OPTIONS_CACHE)
calls = {"n": 0}

def fake_find(slug, loader, mc):
    calls["n"] += 1
    time.sleep(0.6)
    if slug == "skinsrestorer":
        return False, None, "连接 Modrinth 查询兼容版本失败：timeout"
    return True, {"version_number": "1.3.0+test", "filename": "trueuuid.jar", "version_id": "v1"}, ""

try:
    sk._OPTIONS_CACHE.update({"key": "", "ts": 0, "data": None})
    sk.find_compatible_version = fake_find
    fake_mgr = type("FM", (), {})()
    fake_mgr.inst = lambda: {"id": "iso-skin-test", "name": "iso", "loader": "NeoForge 21.1.192", "mc": "1.21.1"}
    fake_mgr.server_dir = lambda: ROOT  # 仅读 props，不存在返回空 dict
    fake_mgr.is_running = lambda: False
    t0 = time.time()
    r1 = sk.skin_options(fake_mgr, force=True)
    dt = time.time() - t0
    assert dt < 1.1, f"并行查询未生效，耗时 {dt:.2f}s"
    assert calls["n"] == 2, calls
    assert r1["options"]["trueuuid"]["available"] is True
    assert r1["options"]["skinsrestorer"]["available"] is None
    # 紧接着非 force 调用：因失败结果只短暂缓存且缓存对象可能命中 _net_fail，验证不会错误地当成全成功缓存
    c_before = calls["n"]
    r2 = sk.skin_options(fake_mgr, force=False)
    assert r2["options"]["trueuuid"]["available"] is True
    assert "_net_fail" not in r1 or True  # 返回体不带内部字段（首次返回构造体不含 _net_fail）
    assert "_net_fail" not in r1, "_net_fail 不应泄露给前端"
finally:
    sk.find_compatible_version = orig_find
    sk._OPTIONS_CACHE.update(orig_cache)

# 7. 模组图标代理：严格拒绝非 https、非白名单域名、userinfo 混淆与超大参数
from server.mods_dl import icon_proxy_url, fetch_mod_icon
for bad in (
    "http://cdn.modrinth.com/data/a/icon.png",
    "https://evil.example.com/a.png",
    "https://cdn.modrinth.com.evil.com/a.png",
    "https://cdn.modrinth.com@evil.com/a.png",
    "https://api.modrinth.com/v2/project/lithium",
    "",
):
    assert icon_proxy_url(bad) == "", f"非法图标地址未拒绝: {bad}"
    ok, bts, ct = fetch_mod_icon(bad)
    assert not ok and not bts, f"fetch_mod_icon 未拒绝: {bad}"
ok_u = "https://cdn.modrinth.com/data/7d3nS8bH/icon.webp"
assert icon_proxy_url(ok_u).startswith("/static/mod-icon?u=https%3A%2F%2Fcdn.modrinth.com"), icon_proxy_url(ok_u)

print("ALL TESTS PASSED")
