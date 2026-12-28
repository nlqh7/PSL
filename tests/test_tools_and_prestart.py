# -*- coding: utf-8 -*-
"""工具箱（Modrinth 搜索/分段下载/校验/不覆盖）与预启动自动清内存隔离测试。

- 模组测试：本机 127.0.0.1 临时 HTTP 模拟 Modrinth API 与 Range CDN，不访问外网、不下载真实模组。
- 内存清理测试：monkeypatch 替换 clean_memory，绝不在测试中触碰宿主机进程工作集。

运行：python tests/test_tools_and_prestart.py
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = (bytes(range(256)) * 10240) + b"mcmod-end"  # ~2.56MB，触发分段下载
SHA512 = hashlib.sha512(DATA).hexdigest()


class MockModrinth(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        u = self.path.split("?")[0]
        port = self.server.server_address[1]
        if u == "/v2/search":
            body = {"total_hits": 3, "hits": [
                {"project_id": "P1", "slug": "perf-mod", "title": "性能优化模组", "author": "tester",
                 "description": "服务端性能优化", "downloads": 123456, "server_side": "required"},
                {"project_id": "P2", "slug": "perf-mod-extra", "title": "性能优化扩展", "author": "tester",
                 "description": "扩展服务端优化", "downloads": 999, "server_side": "unsupported"},
                {"project_id": "P3", "slug": "unrelated-decor", "title": "村民装饰方块", "author": "tester",
                 "description": "不相关热门凑数项", "downloads": 999999, "server_side": "required"},
            ]}
            return self._json(200, body)
        if u == "/v2/project/P1/version":
            return self._json(200, [{
                "id": "V1", "version_number": "1.2.3", "name": "perf-mod 1.2.3", "version_type": "release",
                "date_published": "2026-12-01T00:00:00Z", "game_versions": ["1.21.1"], "loaders": ["neoforge"],
                "files": [{"filename": "perf-mod-1.2.3.jar", "size": len(DATA), "primary": True,
                           "hashes": {"sha512": SHA512}, "url": f"http://127.0.0.1:{port}/cdn/perf.jar"}],
            }])
        if u in ("/v2/version/V1", "/v2/version/BADHASH"):
            is_bad = u.endswith("BADHASH")
            fn = "bad-hash.jar" if is_bad else "perf-mod-1.2.3.jar"
            return self._json(200, {
                "id": "BADHASH" if is_bad else "V1", "version_number": "bad" if is_bad else "1.2.3",
                "files": [{"filename": fn, "size": len(DATA), "primary": True,
                           "hashes": {"sha512": ("0" * 128 if is_bad else SHA512)},
                           "url": f"http://127.0.0.1:{port}/cdn/perf.jar"}],
            })
        if u == "/cdn/perf.jar":
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                spec = rng[6:]
                a_s, b_s = spec.split("-", 1)
                a = int(a_s or 0)
                b = int(b_s) if b_s else len(DATA) - 1
                b = min(b, len(DATA) - 1)
                part = DATA[a:b + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {a}-{b}/{len(DATA)}")
                self.send_header("Content-Length", str(len(part)))
                self.end_headers()
                self.wfile.write(part)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(DATA)))
            self.end_headers()
            self.wfile.write(DATA)
            return
        self._json(404, {"error": "not found"})

    def _json(self, code, obj):
        b = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def wait_job(mods_dl, jid, timeout=12):
    t0 = time.time()
    while time.time() - t0 < timeout:
        for j in mods_dl.list_jobs(50):
            if j["id"] == jid and j["status"] in ("done", "error"):
                return j
        time.sleep(0.05)
    raise AssertionError(f"job {jid} timeout: {mods_dl.list_jobs(50)}")


def test_mod_download(tmp):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockModrinth)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    old_env = os.environ.get("MCSC_MODRINTH_API_BASE")
    try:
        os.environ["MCSC_MODRINTH_API_BASE"] = f"http://127.0.0.1:{port}/v2"
        iso = tmp / "mod_iso"
        shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
        sys.path.insert(0, str(iso))
        from server import mods_dl

        s = mods_dl.search_projects("优化", "1.21.1", "NeoForge 21")
        assert s.get("ok") and len(s["results"]) == 2, s
        assert [r["slug"] for r in s["results"]] == ["perf-mod", "perf-mod-extra"], s["results"]
        assert s["results"][1]["server_unsupported"] is True, s["results"]
        # 通用词「优化」不应被别名子串劫持成某个具体模组 slug
        assert s["search_query"] == "优化", s
        assert mods_dl._expand_query_alias("锂") == "lithium"
        assert mods_dl._expand_query_alias("铁氧体") == "ferrite-core"
        v = mods_dl.list_versions("P1", "1.21.1", "neoforge")
        assert v.get("ok") and v["versions"][0]["id"] == "V1", v
        assert v["versions"][0]["file"]["filename"] == "perf-mod-1.2.3.jar"

        mods_dir = tmp / "instance_mods"
        r1 = mods_dl.start_download("V1", mods_dir, "inst-t")
        assert r1.get("ok"), r1
        j1 = wait_job(mods_dl, r1["job"]["id"])
        assert j1["status"] == "done", j1
        assert j1["mode"] == "segmented", f"expected segmented download, got {j1}"
        out_file = mods_dir / "perf-mod-1.2.3.jar"
        assert out_file.read_bytes() == DATA, "downloaded jar bytes mismatch"
        assert not list(mods_dir.glob("*.part-*")), "part files left after success"

        # 同名已存在：拒绝覆盖，原文件保持
        r2 = mods_dl.start_download("V1", mods_dir, "inst-t")
        assert r2.get("ok"), r2
        j2 = wait_job(mods_dl, r2["job"]["id"])
        assert j2["status"] == "error" and "未覆盖" in j2["error"], j2
        assert out_file.read_bytes() == DATA

        # 哈希错误：失败且不留 jar / .part
        bad_dir = tmp / "bad_mods"
        r3 = mods_dl.start_download("BADHASH", bad_dir, "inst-t")
        j3 = wait_job(mods_dl, r3["job"]["id"])
        assert j3["status"] == "error" and "校验失败" in j3["error"], j3
        assert (not bad_dir.exists()) or (list(bad_dir.iterdir()) == []), list(bad_dir.iterdir()) if bad_dir.exists() else []

        # 非白名单 URL 拒绝（本地测试模式只允许回环；mock 白名单逻辑另断言外部主机拒绝）
        assert mods_dl._validate_download_url(f"http://127.0.0.1:{port}/cdn/perf.jar") is None
        bad_host_rejected = False
        try:
            mods_dl._validate_download_url("http://evil.example.com/a.jar")
        except ValueError:
            bad_host_rejected = True
        assert bad_host_rejected
        mods_dl._validate_download_url  # keep reference
        # 白名单非 localhost 分支校验（临时切换 API_BASE）
        orig_base = mods_dl.API_BASE
        try:
            mods_dl.API_BASE = "https://api.modrinth.com/v2"
            ok_cdn = False
            try:
                mods_dl._validate_download_url("https://cdn.modrinth.com/data/x/versions/y/a.jar")
                ok_cdn = True
            except Exception:
                pass
            assert ok_cdn
            evil_blocked = False
            try:
                mods_dl._validate_download_url("https://evil.example.com/a.jar")
            except ValueError:
                evil_blocked = True
            assert evil_blocked
        finally:
            mods_dl.API_BASE = orig_base
        print("MOD DOWNLOAD TOOL TESTS PASSED")
    finally:
        if old_env is None:
            os.environ.pop("MCSC_MODRINTH_API_BASE", None)
        else:
            os.environ["MCSC_MODRINTH_API_BASE"] = old_env
        srv.shutdown()
        srv.server_close()


def test_prestart_clean(tmp):
    iso = tmp / "pre_iso"
    shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
    srv = tmp / "pre_srv"
    (srv / "mods").mkdir(parents=True)
    (srv / "logs").mkdir()
    (srv / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    (srv / "server.properties").write_text("server-port=25565\n", encoding="utf-8")
    (srv / "args.txt").write_text("-p x\n", encoding="utf-8")
    fj = tmp / "fakejava_pre.bat"
    fj.write_text("@echo off\r\n:wait\r\nset \"line=\"\r\nset /p line=\r\nif /i \"%line%\"==\"stop\" exit /b 0\r\ngoto wait\r\n", encoding="utf-8")
    settings = {
        "http_port": 17992, "server_dir": str(srv), "client_mods_dir": "",
        "java_path": str(fj), "launch_arg_file": "args.txt",
        # 故意不写 auto_clean_before_start：验证 DEFAULT_SETTINGS 默认 True
    }
    (iso / "settings.json").write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    (iso / "instances.json").write_text(json.dumps({
        "active": "t", "list": [{
            "id": "t", "name": "pre-clean-test", "dir": str(srv), "mem_mode": "manual", "mem_gb": 2,
            "launch_arg_file": "args.txt", "backup_interval_min": 0, "backup_keep": 5,
        }],
    }, ensure_ascii=False), encoding="utf-8")
    sys.path.insert(0, str(iso))
    from server import manager as mmod
    from server import config as scfg
    assert Path(scfg.BASE).resolve() == iso.resolve(), f"wrong isolated BASE: {scfg.BASE}"
    assert Path(scfg.SETTINGS_FILE).resolve() == (iso / "settings.json").resolve()
    assert Path(mgr_path := str(srv)).resolve() == srv.resolve()

    calls = []

    def fake_clean():
        calls.append(1)
        return {"ok": True, "freed_mb": 512, "before_avail_gb": 4.0, "after_avail_gb": 4.5,
                "load_pct": 70, "processes": 20}

    orig = mmod.clean_memory
    mmod.clean_memory = fake_clean
    mgr = mmod.ServerManager()
    assert Path(mgr.server_dir()).resolve() == srv.resolve(), f"wrong server_dir: {mgr.server_dir()}"
    assert Path(mgr.settings()["java_path"]).resolve() == fj.resolve(), f"wrong java_path: {mgr.settings()['java_path']}"
    try:
        assert Path(mgr.server_dir()).resolve() == srv.resolve()
        r1 = mgr.start(mem_gb=2)
        assert r1.get("ok"), r1
        assert len(calls) == 1 and mgr.last_prestart_clean and mgr.last_prestart_clean["freed_mb"] == 512
        assert mgr.state()["prestart_clean"]["ok"] is True
        assert mgr.stop(timeout=5).get("ok") is True

        # 清理抛错不阻塞开服
        def bad_clean():
            raise OSError("cleaner boom")

        mmod.clean_memory = bad_clean
        assert Path(mgr.server_dir()).resolve() == srv.resolve() and Path(mgr.settings()["java_path"]).resolve() == fj.resolve()
        r2 = mgr.start(mem_gb=2)
        assert r2.get("ok") is True, r2
        assert mgr.last_prestart_clean and mgr.last_prestart_clean["ok"] is False
        assert "cleaner boom" in mgr.last_prestart_clean["error"]
        assert mgr.stop(timeout=5).get("ok") is True

        # 设置关闭后不调用清理
        s2 = dict(settings, auto_clean_before_start=False)
        (iso / "settings.json").write_text(json.dumps(s2, ensure_ascii=False), encoding="utf-8")
        mmod.clean_memory = fake_clean
        assert Path(mgr.server_dir()).resolve() == srv.resolve() and Path(mgr.settings()["java_path"]).resolve() == fj.resolve()
        n_calls = len(calls)
        r3 = mgr.start(mem_gb=2)
        assert r3.get("ok") is True, r3
        assert len(calls) == n_calls and mgr.last_prestart_clean is None
        assert mgr.stop(timeout=5).get("ok") is True
    finally:
        mmod.clean_memory = orig
        if mgr.proc is not None:
            try:
                mgr.proc.kill()
            except Exception:
                pass
    print("PRE-START MEMORY CLEAN TESTS PASSED")


def main():
    if "--prestart-only" in sys.argv:
        idx = sys.argv.index("--prestart-only")
        base = Path(sys.argv[idx + 1])
        test_prestart_clean(base)
        return
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_tools_"))
    try:
        test_mod_download(tmp / "a")
        # 预启动测试放到独立子进程，避免 sys.modules['server'] 缓存跨目录污染
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "--prestart-only", str(tmp / "b")], check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
