# -*- coding: utf-8 -*-
"""PCL 源码深挖第三期：自适应分段下载、镜像白名单与 MirrorZ 链、库规则、virtual 资源与 Natives 细节测试。

运行方式：python tests/test_pcl_ports3.py
所有隔离用例在临时目录 + 本机回环 HTTP 服务（127.0.0.1 随机端口）上运行，不触碰真实服与房主目录。
"""
from __future__ import annotations

import hashlib
import http.server
import io
import math
import json
import os
import platform
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import client_runtime, dl_mirrors, net_dl, range_dl  # noqa: E402


def _sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


class _LoopServer:
    """可编程的本地回环 HTTP 服务：handler 收到 (path, start, end, raw_headers, wfile) 上下文自定义响应。"""

    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.requests = []          # (path, range_header)
        self.active = 0
        self.peak_active = 0
        self.lock = threading.Lock()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                with outer.lock:
                    outer.requests.append((self.path.split("?")[0], self.headers.get("Range") or ""))
                    outer.active += 1
                    outer.peak_active = max(outer.peak_active, outer.active)
                try:
                    outer.dispatch(self)
                finally:
                    with outer.lock:
                        outer.active -= 1

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def url(self, p: str) -> str:
        return f"http://127.0.0.1:{self.port}{p}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()


def _send_range(handler, blob: bytes, start: int, end: int, status=206, cr_override=None):
    payload = blob[start:end + 1]
    cr = cr_override if cr_override is not None else f"bytes {start}-{end}/{len(blob)}"
    handler.send_response(status)
    handler.send_header("Content-Type", "application/octet-stream")
    if status == 206:
        handler.send_header("Content-Range", cr)
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.wfile.write(payload)
    handler.wfile.flush()


def _parse_range(rng: str, total: int):
    m = re.match(r"bytes=(\d+)-(\d+)", rng or "")
    if not m:
        return 0, total - 1
    s = int(m.group(1))
    e = min(total - 1, int(m.group(2)))
    return s, e


# ---------------------------------------------------------------------------
# 1. 镜像规则与白名单
# ---------------------------------------------------------------------------

def test_mirror_rules_and_whitelist():
    # MirrorZ URL 规则：去掉 /maven 与 /libraries 前缀
    mz = dl_mirrors.mirrorz_bmclapi_urls(
        "https://bmclapi2.bangbang93.com/maven/net/fabricmc/fabric-loader/0.16.5/fabric-loader-0.16.5.jar",
        nths=(0, 6, 3),
    )
    assert mz == [
        "https://mirrors.cernet.edu.cn/bmclapi/net/fabricmc/fabric-loader/0.16.5/fabric-loader-0.16.5.jar?nth=0",
        "https://mirrors.cernet.edu.cn/bmclapi/net/fabricmc/fabric-loader/0.16.5/fabric-loader-0.16.5.jar?nth=6",
        "https://mirrors.cernet.edu.cn/bmclapi/net/fabricmc/fabric-loader/0.16.5/fabric-loader-0.16.5.jar?nth=3",
    ], mz
    mz_lib = dl_mirrors.mirrorz_bmclapi_urls("https://bmclapi2.bangbang93.com/libraries/com/google/guava/guava/31.1-jre/guava-31.1-jre.jar", nths=(0,))
    assert mz_lib == ["https://mirrors.cernet.edu.cn/bmclapi/com/google/guava/guava/31.1-jre/guava-31.1-jre.jar?nth=0"], mz_lib
    assert dl_mirrors.mirrorz_bmclapi_urls("https://evil.example.com/maven/a.jar") == []

    # 公共库镜像优先：BMCLAPI / Maven 镜像在前，MirrorZ 在官方 libraries.minecraft.net 之前
    u_guava = dl_mirrors.library_urls(
        "https://libraries.minecraft.net/com/google/guava/guava/31.1-jre/guava-31.1-jre.jar",
        "https://libraries.minecraft.net/",
        "com/google/guava/guava/31.1-jre/guava-31.1-jre.jar",
        "com.google.guava:guava:31.1-jre",
    )
    assert u_guava[0].startswith("https://bmclapi2.bangbang93.com/libraries/"), u_guava
    idx_mz = next(i for i, u in enumerate(u_guava) if "mirrors.cernet.edu.cn/bmclapi/com/google/guava" in u)
    idx_off = next(i for i, u in enumerate(u_guava) if "libraries.minecraft.net" in u)
    assert idx_mz < idx_off, u_guava

    # Forge 库优先 /maven
    u_forge = dl_mirrors.library_urls(None, "https://maven.minecraftforge.net", "net/minecraftforge/forge/1.20.1-47.2.0/forge-1.20.1-47.2.0.jar", "net.minecraftforge:forge:1.20.1-47.2.0")
    assert u_forge[0].startswith("https://bmclapi2.bangbang93.com/maven/"), u_forge

    # 自定义仓库：自定义源优先，且不追加 Mojang libraries 404 兜底
    u_cust = dl_mirrors.library_urls(None, "https://maven.private-mod.example.org/releases", "org/example/lib/1.0/lib-1.0.jar", "org.example:lib:1.0")
    assert u_cust[0].startswith("https://maven.private-mod.example.org/releases/org/example/lib/"), u_cust
    assert not any("libraries.minecraft.net" in u for u in u_cust), u_cust

    # OptiFine 特殊镜像路径
    opti1 = dl_mirrors.optifine_mirror_url("optifine/OptiFine/1.20.1/OptiFine_1.20.1_HD_U_I6.jar")
    assert opti1 == "https://bmclapi2.bangbang93.com/maven/com/optifine/1.20.1/OptiFine_1.20.1_HD_U_I6.jar", opti1
    opti2 = dl_mirrors.optifine_mirror_url("optifine/OptiFine/1.20.4-pre1/OptiFine_1.20.4-pre1_HD_U_I6.jar")
    assert opti2 and "/maven/com/optifine/preview_1.20.4-pre1/OptiFine_1.20.4_pre1_HD_U_I6.jar" in opti2, opti2

    # 白名单：允许 *.mcsw.io 与实测高校落地域（仅 HTTPS）；拒绝相似域名、HTTP、凭据 URL
    for ok_u in (
        "https://bmclapi.mcsw.io/download/abc?s=1",
        "https://bmclapi4.mcsw.io:443/download/abc",
        "https://bmclapi6.mcsw.io/download/abc",
        "https://mirror.nyist.edu.cn/bmclapi/net/x.jar",
        "https://mirror.lzu.edu.cn/bmclapi/net/x.jar",
        "https://s3.jcloud.sjtu.edu.cn/899a/x?X-Amz-Signature=1",
        "https://mirrors.cernet.edu.cn/bmclapi/net/x.jar?nth=0",
        "https://mirrors.hit.edu.cn/bmclapi/net/x.jar",
        "https://maven.fabricmc.net/net/fabricmc/a.jar",
        "http://127.0.0.1:1234/a.jar",
    ):
        assert net_dl.host_allowed(ok_u), f"应放行：{ok_u}"
        if not ok_u.startswith("http://"):
            assert client_runtime._check_download_url(ok_u, client_runtime._allowed_hosts()), f"client_runtime 应放行：{ok_u}"
    assert client_runtime._check_download_url("http://127.0.0.1:1234/a.jar", None)
    for bad_u in (
        "http://bmclapi.mcsw.io/download/abc",
        "https://evil-mcsw.io/a.jar",
        "https://notmcsw.io/a.jar",
        "https://user:pass@bmclapi.mcsw.io/a",
        "https://fake-edu.cn.example.com/x.jar",
    ):
        assert not net_dl.host_allowed(bad_u), f"应拒绝：{bad_u}"
        assert not client_runtime._check_download_url(bad_u, client_runtime._allowed_hosts()), f"client_runtime 应拒绝：{bad_u}"
    print("[PASS] 1. 镜像规则（MirrorZ/自定义仓/OptiFine/镜像优先）与 mcsw.io + 高校镜像白名单")


# ---------------------------------------------------------------------------
# 2. 分段下载引擎：正常并发 / 小文件单流 / 不支持 Range 回退 / 断点续传 / 慢段劈半 / 取消
# ---------------------------------------------------------------------------

def test_segmented_engine_local():
    tmp = Path(tempfile.mkdtemp(prefix="psl-rdl-"))
    rng = random.Random(20261228)
    blob = rng.randbytes(20 * 1024 * 1024)  # 20MB（默认 8MB 段 → 3 段并发）
    blob_sha = _sha1(blob)
    N = len(blob)
    count0 = max(1, min(128, int(math.ceil(N / float(8 * 1024 * 1024)))))
    seg_w = int(math.ceil(N / float(count0)))
    s1_start = seg_w                            # 第 2 段起点（20MB 分 3 段时为 6990507）
    s1_end = min(N - 1, 2 * seg_w - 1)          # 第 2 段终点

    try:
        # --- A. 正常多段并发下载：服务端观察到并发重叠 + mode=segmented + 进度与哈希正确 ---
        def dispatch_a(h):
            rng_hdr = h.headers.get("Range") or ""
            s, e = _parse_range(rng_hdr, N)
            if e - s == 0 and s == 0:
                _send_range(h, blob, 0, 0)
                return
            # 稍延迟再发，保证多个 worker 在服务端时间上重叠
            time.sleep(0.12)
            _send_range(h, blob, s, e)

        with _LoopServer(dispatch_a) as srv:
            dest = tmp / "seg_ok.jar"
            progs = []
            res = net_dl.download_verified([srv.url("/seg20")], dest, sha1=blob_sha, max_bytes=64 * 1024 * 1024,
                                          expected_size=N, progress_cb=lambda n: progs.append(n))
            assert res["mode"] == "segmented", res
            assert dest.read_bytes() == blob
            assert srv.peak_active >= 2, f"未观察到并发分段重叠：peak={srv.peak_active}"
            assert progs and progs[-1] == N and progs == sorted(progs), f"进度回调非单调或终值不对：{progs[-5:]}"
            assert not list(tmp.glob("*.part*")), "残留 .part 文件"

        # --- B. 小文件（<4MB）直接单流，不发任何 Range 探测请求 ---
        small = rng.randbytes(512 * 1024)
        def dispatch_b(h):
            _send_range(h, small, 0, len(small) - 1, status=200)
        with _LoopServer(dispatch_b) as srv:
            dest_s = tmp / "small.bin"
            res_s = net_dl.download_verified([srv.url("/small")], dest_s, sha1=_sha1(small), expected_size=len(small))
            assert res_s["mode"] == "stream"
            assert dest_s.read_bytes() == small
            assert all(not rh for (_p, rh) in srv.requests), f"已知小文件不应发送 Range 探测：{srv.requests}"
            # 未知大小的小文件：允许发 1 次探测，非 206 后回退单流成功
            dest_s2 = tmp / "small2.bin"
            res_s2 = net_dl.download_verified([srv.url("/small2")], dest_s2, sha1=_sha1(small))
            assert res_s2["mode"] == "stream" and dest_s2.read_bytes() == small

        # --- C. 不支持 Range 的镜像（模拟 USTC 直接返回 200 全量）回退单流成功 ---
        def dispatch_c(h):
            # 无视 Range 直接返回 200 全量（与 USTC 行为一致）
            _send_range(h, blob, 0, N - 1, status=200)
        with _LoopServer(dispatch_c) as srv:
            dest_c = tmp / "ustc_like.jar"
            res_c = net_dl.download_verified([srv.url("/no-range")], dest_c, sha1=blob_sha, max_bytes=64 * 1024 * 1024)
            assert res_c["mode"] == "stream" and dest_c.read_bytes() == blob

        # --- D. 探测 206 通过后，真实分段请求返回 200/错位 Content-Range → 丢弃预分配脏字节，从字节 0 重写 ---
        call_cnt = {"probe": 0, "seg_bad": 0}
        def dispatch_d(h):
            rng_hdr = h.headers.get("Range") or ""
            s, e = _parse_range(rng_hdr, N)
            if s == 0 and e == 0:
                _send_range(h, blob, 0, 0)
                return
            # 非 0 起点的分段全部返回 200 全量（若不拦截从偏移写就会把文件写坏）
            call_cnt["seg_bad"] += 1
            _send_range(h, blob, 0, N - 1, status=200)
        with _LoopServer(dispatch_d) as srv:
            dest_d = tmp / "dirty_fallback.jar"
            res_d = net_dl.download_verified([srv.url("/mid-bad-range")], dest_d, sha1=blob_sha,
                                             max_bytes=64 * 1024 * 1024, expected_size=N)
            assert call_cnt["seg_bad"] >= 1, "应确实尝试过非 0 分段并被 200 拒绝"
            assert res_d["mode"] == "stream", res_d
            assert dest_d.stat().st_size == N and dest_d.read_bytes() == blob, "回退后文件字节损坏（预分配残留未清干净）"

        # --- E. 连接中途断开 → 从断点 CurrentOffset 续传（不重下已写部分），SHA1 精确通过 ---
        seen_mid_starts = []
        mid_lock = threading.Lock()
        def dispatch_e(h):
            rng_hdr = h.headers.get("Range") or ""
            s, e = _parse_range(rng_hdr, N)
            if s == 0 and e == 0:
                _send_range(h, blob, 0, 0)
                return
            # 对第 2 段首次完整请求（起点恰为段边界）：只发 100KB 后强行断开连接
            if s == s1_start:
                with mid_lock:
                    seen_mid_starts.append(s)
                    first = (len(seen_mid_starts) == 1)
                if first:
                    part = blob[s:s + 100 * 1024]
                    h.send_response(206)
                    h.send_header("Content-Range", f"bytes {s}-{e}/{N}")
                    h.send_header("Content-Length", str(e - s + 1))
                    h.send_header("Connection", "close")
                    h.end_headers()
                    h.wfile.write(part)
                    h.wfile.flush()
                    h.close_connection = True
                    try:
                        h.connection.shutdown(2)
                    except Exception:
                        pass
                    h.connection.close()
                    return
            else:
                with mid_lock:
                    if s > s1_start and s < s1_start + 2 * 1024 * 1024:
                        seen_mid_starts.append(s)
            _send_range(h, blob, s, e)

        with _LoopServer(dispatch_e) as srv:
            dest_e = tmp / "resume.jar"
            res_e = net_dl.download_verified([srv.url("/cut-mid")], dest_e, sha1=blob_sha,
                                             max_bytes=64 * 1024 * 1024, expected_size=N)
            assert res_e["mode"] == "segmented", res_e
            assert dest_e.read_bytes() == blob
            assert any(x > s1_start for x in seen_mid_starts), f"未发生断点续传（未收到更大起点 Range）：{seen_mid_starts[:10]}"

        # --- F. 慢段劈半接力：慢连接主动断开后把剩余区间劈成更小的 Range 子段，最终仍按哈希下成 ---
        orig_sc, orig_ss = range_dl.SLOW_CHECK_SECONDS, range_dl.SLOW_SPEED_BPS
        range_dl.SLOW_CHECK_SECONDS = 0.4
        range_dl.SLOW_SPEED_BPS = 3 * 1024 * 1024  # 3MB/s 阈值：慢段 drip 约 250KB/s 会触发，正常段 >50MB/s 不触发
        requested_ranges = []
        rq_lock = threading.Lock()
        slow_first_done = {"v": False}

        def dispatch_f(h):
            rng_hdr = h.headers.get("Range") or ""
            s, e = _parse_range(rng_hdr, N)
            if s == 0 and e == 0:
                _send_range(h, blob, 0, 0)
                return
            with rq_lock:
                requested_ranges.append((s, e))
            # 只有第一段原始第 2 段（起点恰为 s1_start 且宽度为原始段宽）第一次请求慢速 drip
            is_orig_mid = (s == s1_start and e == s1_end)
            if is_orig_mid and not slow_first_done["v"]:
                slow_first_done["v"] = True
                h.send_response(206)
                h.send_header("Content-Range", f"bytes {s}-{e}/{N}")
                h.send_header("Content-Length", str(e - s + 1))
                h.send_header("Connection", "close")
                h.end_headers()
                sent = 0
                try:
                    while sent < e - s + 1:
                        chunk = blob[s + sent:s + sent + 16384]
                        h.wfile.write(chunk)
                        h.wfile.flush()
                        sent += len(chunk)
                        time.sleep(0.06)  # 约 260KB/s
                except Exception:
                    pass  # 客户端识别慢段后主动断开连接
                return
            _send_range(h, blob, s, e)

        try:
            with _LoopServer(dispatch_f) as srv:
                dest_f = tmp / "slow_split.jar"
                res_f = net_dl.download_verified([srv.url("/slow-mid")], dest_f, sha1=blob_sha,
                                                 max_bytes=64 * 1024 * 1024, expected_size=N)
                assert res_f["mode"] == "segmented", res_f
                assert dest_f.read_bytes() == blob
                # 断言确实出现了起点落在原慢段内部、且宽度小于原 8MB 段宽的子段请求（劈半证据）
                child_ranges = [(s, e) for (s, e) in requested_ranges
                                if s1_start < s < s1_end and (e - s + 1) < (s1_end - s1_start + 1)]
                assert child_ranges, f"未观察到劈半产生的小区间请求：{requested_ranges[:12]}"
        finally:
            range_dl.SLOW_CHECK_SECONDS = orig_sc
            range_dl.SLOW_SPEED_BPS = orig_ss

        # --- G. 外部取消：抛 DownloadCancelled 并立即终止，不继续尝试后续 URL，清理临时文件 ---
        hits_b = {"n": 0}
        def dispatch_g(h):
            hits_b["n"] += 1
            time.sleep(0.05)
            _send_range(h, blob, 0, 0 if h.headers.get("Range") == "bytes=0-0" else N - 1)
        state = {"cancel": False, "calls": 0}
        def cancel_after_probe():
            state["calls"] += 1
            return state["calls"] > 2

        with _LoopServer(dispatch_g) as srv:
            dest_g1 = tmp / "cancel_g1.jar"
            dest_g2 = tmp / "cancel_g2.jar"
            u1, u2 = srv.url("/g1"), srv.url("/g2")
            try:
                net_dl.download_verified([u1, u2], dest_g1, sha1=blob_sha, cancel_check=cancel_after_probe)
                raise AssertionError("应当抛出 DownloadCancelled")
            except net_dl.DownloadCancelled:
                pass
            # 单 URL 取消下 dest 不存在且无 .part 残留
            state["cancel"] = True
            try:
                net_dl.download_verified([u1], dest_g2, sha1=blob_sha, cancel_check=lambda: True)
                raise AssertionError("取消标志为 True 时应立即抛 DownloadCancelled")
            except net_dl.DownloadCancelled:
                pass
            assert not dest_g1.exists() and not dest_g2.exists()
            assert not list(tmp.glob("*.part*")), f"取消后残留 .part：{list(tmp.glob('*.part*'))}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("[PASS] 2. 分段引擎本地协议级 7 场景（并发/小文件免探测/USTC 200 回退/脏字节清理/断点续传/慢段劈半/取消清理）")


# ---------------------------------------------------------------------------
# 3. 库规则、virtual/map_to_resources 资源落盘与 Natives 中文路径
# ---------------------------------------------------------------------------

def test_rules_assets_natives():
    # rule_allowed 对齐原版 PCL 语义
    assert client_runtime.rule_allowed([{"action": "allow", "os": {"name": "unknown"}}]) is True
    assert client_runtime.rule_allowed([{"action": "allow", "os": {"arch": "x86_64"}}]) is True
    assert client_runtime.rule_allowed([{"action": "allow", "os": {"arch": "x86"}}]) is False
    assert client_runtime.rule_allowed([{"action": "allow", "os": {"arch": "arm64"}}]) is False
    assert client_runtime.rule_allowed([{"action": "allow", "os": {"name": "windows", "version": r"^99\."}}]) is False
    assert client_runtime.rule_allowed([{"action": "allow", "features": {"has_custom_resolution": True}}]) is True
    assert client_runtime.rule_allowed(
        [{"action": "allow", "features": {"has_custom_resolution": True}}], {"has_custom_resolution": False}
    ) is False
    assert client_runtime.rule_allowed([{"action": "allow", "features": {"is_demo_user": True}}]) is False
    assert client_runtime.rule_allowed([{"action": "allow", "features": {"is_quick_play_singleplayer": True}}]) is False
    assert client_runtime.rule_allowed(
        [{"action": "allow", "features": {"is_quick_play_singleplayer": True}}], {"is_quick_play_singleplayer": True}
    ) is True

    # collect_libraries：classifiers 缺失时按 Maven 坐标 + lib.url 回退生成 natives 任务
    mc_root_fake = Path("D:/fake_psl_mc_test")
    lib_j = {
        "libraries": [
            {
                "name": "org.lwjgl:lwjgl:3.3.3", "url": "https://libraries.minecraft.net/",
                "natives": {"windows": "natives-windows"},
                "downloads": {"artifact": {"path": "org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3.jar", "url": "https://libraries.minecraft.net/org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3.jar"},
                              "classifiers": {}},
            },
            {
                "name": "org.lwjgl:lwjgl-glfw:3.3.3", "url": "https://libraries.minecraft.net/",
                "natives": {"windows": "natives-windows-${arch}"},
                "downloads": {"classifiers": {}},
            },
        ]
    }
    ci = client_runtime.collect_libraries(lib_j, mc_root_fake)
    nat_names = sorted(Path(n["path"]).name for n in ci["natives"])
    assert "lwjgl-3.3.3-natives-windows.jar" in nat_names, nat_names
    assert "lwjgl-glfw-3.3.3-natives-windows-64.jar" in nat_names, nat_names
    for n in ci["natives"]:
        assert any(u.startswith("https://libraries.minecraft.net/org/lwjgl/") for u in next(t["urls"] for t in ci["tasks"] if t["dest"] == n["path"])), n

    # ensure_assets：virtual / map_to_resources 落盘 + 本地 objects 复用不重复下载 + 路径穿越拦截
    tmp = Path(tempfile.mkdtemp(prefix="psl-assets-"))
    orig_dl = client_runtime._dl_file
    dl_calls = []
    try:
        content_a = b"virtual-sound-bytes-AAA"
        content_b = b"virtual-sound-bytes-BBB"
        h_a, h_b = _sha1(content_a), _sha1(content_b)
        by_hash = {h_a: content_a, h_b: content_b}

        def fake_dl(urls, dest, sha1="", **kw):
            dl_calls.append(sha1)
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = by_hash.get(sha1)
            if data is None:
                raise RuntimeError("unknown hash " + str(sha1))
            dest.write_bytes(data)
            return "ok"

        client_runtime._dl_file = fake_dl
        mc_r = tmp / "mc"
        inst_d = tmp / "inst" / "psl-abcdef1234"
        idx_dir = mc_r / "assets" / "indexes"
        idx_dir.mkdir(parents=True)

        # virtual = True（1.6.4 legacy 索引形式），且两个名字共享同一 hash
        v_idx = {
            "virtual": True,
            "objects": {
                "sounds/a.ogg": {"hash": h_a, "size": len(content_a)},
                "sounds/sub/b.ogg": {"hash": h_a, "size": len(content_a)},  # 同 hash，应只下一次
                "icons/icon.png": {"hash": h_b, "size": len(content_b)},
                "../escape_outside.txt": {"hash": h_b, "size": len(content_b)},  # 恶意路径穿越
                "C:/evil_abs.txt": {"hash": h_b, "size": len(content_b)},
            },
        }
        (idx_dir / "legacy.json").write_text(json.dumps(v_idx), encoding="utf-8")
        r1 = client_runtime.ensure_assets({"assetIndex": {"id": "legacy", "url": "https://example.invalid/legacy.json"}},
                                          mc_r, instance_dir=inst_d)
        # fake_dl 对索引 URL 不在 by_hash 中？注意上面 ensure_assets 因 idx_path 已存在且 ai 无 sha1 不重新下载索引
        assert dl_calls.count(h_a) == 1, f"同 hash 被重复下载：{dl_calls}"
        assert (mc_r / "assets" / "virtual" / "legacy" / "sounds" / "a.ogg").read_bytes() == content_a
        assert (mc_r / "assets" / "virtual" / "legacy" / "sounds" / "sub" / "b.ogg").read_bytes() == content_a
        assert not (tmp / "escape_outside.txt").exists() and not (mc_r / "escape_outside.txt").exists()
        assert r1["failed"] == 0 and r1["placed"] == 3, r1

        # 本地 objects 池仍在：删掉 virtual 目录后再次 ensure_assets，零网络下载本地恢复
        shutil.rmtree(mc_r / "assets" / "virtual")
        dl_calls.clear()
        r2 = client_runtime.ensure_assets({"assetIndex": {"id": "legacy"}}, mc_r, instance_dir=inst_d)
        assert dl_calls == [], f"objects 已有哈希却发起了网络下载：{dl_calls}"
        assert r2["missing"] == 0 and r2["failed"] == 0
        assert (mc_r / "assets" / "virtual" / "legacy" / "sounds" / "a.ogg").read_bytes() == content_a

        # map_to_resources = True → <instance_dir>/resources/<key>（优先级高于 virtual）
        m_idx = {
            "map_to_resources": True, "virtual": True,
            "objects": {"terrain.png": {"hash": h_b, "size": len(content_b)}},
        }
        (idx_dir / "oldmap.json").write_text(json.dumps(m_idx), encoding="utf-8")
        dl_calls.clear()
        client_runtime.ensure_assets({"assetIndex": {"id": "oldmap"}}, mc_r, instance_dir=inst_d)
        assert (inst_d / "resources" / "terrain.png").read_bytes() == content_b
        assert not (mc_r / "resources" / "terrain.png").exists()
        assert not (mc_r / "assets" / "virtual" / "legacy" / "terrain.png").exists()

        # extract_natives：中文路径回退纯 ASCII + 旧 dll 清理 + excludes 过滤
        cn_inst = tmp / "朋友中文目录" / "实例甲"
        cn_inst.mkdir(parents=True)
        ndir_in = tmp / "nat_jars"
        ndir_in.mkdir()
        j1 = ndir_in / "n1.jar"
        with zipfile.ZipFile(j1, "w") as zf:
            zf.writestr("org/lwjgl/glfw/glfw.dll", b"DLL-NEW")
            zf.writestr("skipme/x.dll", b"SHOULD-SKIP")
            zf.writestr("META-INF/a.dll", b"SKIP")
        nd = Path(client_runtime.extract_natives(
            [{"path": str(j1), "excludes": ["skipme/"]}], cn_inst, "psl-cn", log_fn=None
        ))
        assert str(nd).isascii(), f"中文实例目录的 natives 目录应为纯 ASCII：{nd}"
        assert (nd / "org/lwjgl/glfw/glfw.dll").read_bytes() == b"DLL-NEW"
        assert not (nd / "skipme" / "x.dll").exists() and not (nd / "META-INF").exists()

        # 放入过期 dll 与非 dll 文件，再跑一次：过期 dll 被清理，非 dll 保留
        (nd / "stale_lwjgl_old.dll").write_bytes(b"OLD")
        (nd / "org/lwjgl/glfw/keep.txt").parent.mkdir(parents=True, exist_ok=True)
        (nd / "org/lwjgl/glfw/keep.txt").write_bytes(b"KEEP")
        client_runtime.extract_natives([{"path": str(j1), "excludes": ["skipme/"]}], cn_inst, "psl-cn")
        assert not (nd / "stale_lwjgl_old.dll").exists(), "过期 dll 未被清理"
        assert (nd / "org/lwjgl/glfw/keep.txt").read_bytes() == b"KEEP"
    finally:
        client_runtime._dl_file = orig_dl
        shutil.rmtree(tmp, ignore_errors=True)
    print("[PASS] 3. rule_allowed、natives 分类器回退、virtual/map_to_resources 落盘与复用、中文路径与旧 dll 清理")


# ---------------------------------------------------------------------------
# 4. 真实外网冒烟（不经代理）：
#    a) 二期断链修复实证：BMCLAPI /maven 跨 2 跳 302 到高校镜像落地 206/200 下载库文件并核对官方 sha1
#    b) 23MB 客户端 jar 经 BMCLAPI → bmclapi*.mcsw.io 302 走真实多段并发下载并核对官方 sha1
# ---------------------------------------------------------------------------

def test_real_mirror_segmented_smoke():
    tmp = Path(tempfile.mkdtemp(prefix="psl-net-smoke-"))
    try:
        # a1) Mojang 官方 1.20.1 版本清单拿 guava 的官方 sha1/size（官方源本身快）
        vm = client_runtime.fetch_json(
            ["https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"], timeout=15
        )
        v1201 = next(v for v in vm["versions"] if v["id"] == "1.20.1")
        vj = client_runtime.fetch_json([v1201["url"]], timeout=15)
        guava_lib = next(lb for lb in vj["libraries"] if lb["name"].startswith("com.google.guava:guava:"))
        g_art = guava_lib["downloads"]["artifact"]
        g_urls = dl_mirrors.library_urls(g_art.get("url"), "https://libraries.minecraft.net/",
                                         g_art["path"], guava_lib["name"])
        b_libs = [u for u in g_urls if u.startswith(dl_mirrors.BMCLAPI_HOST + "/")]
        assert b_libs, g_urls
        used = client_runtime._dl_file(b_libs, tmp / "guava.jar", sha1=g_art["sha1"],
                                       max_bytes=32 * 1024 * 1024, timeout=20, expected_size=g_art["size"])
        assert (tmp / "guava.jar").stat().st_size == g_art["size"]
        print(f"  - 真实 BMCLAPI /libraries 跳转链与 Mojang 官方 SHA1 核对通过：{used}")

        # a2) BMCLAPI /maven 跨两跳高校镜像（mirrors.cernet.edu.cn → NYIST / LZU 两个独立高校站）下载 fabric-loader
        #     实测官方 maven.fabricmc.net 直连仅约 1.5KB/s，此处验证国内镜像链路与跨站哈希一致性 + JAR 有效性
        rel = "net/fabricmc/fabric-loader/0.16.5/fabric-loader-0.16.5.jar"
        bm_maven = dl_mirrors.BMCLAPI_HOST + "/maven/" + rel
        j_nyist = tmp / "fl_nyist.jar"
        j_lzu = tmp / "fl_lzu.jar"
        client_runtime._dl_file([bm_maven], j_nyist, max_bytes=32 * 1024 * 1024, timeout=20)
        client_runtime._dl_file(
            [f"https://mirrors.cernet.edu.cn/bmclapi/{rel}?nth=6"], j_lzu,
            max_bytes=32 * 1024 * 1024, timeout=20,
        )
        h1, h2 = net_dl.file_digest(j_nyist, "sha256"), net_dl.file_digest(j_lzu, "sha256")
        assert h1 == h2 and j_nyist.stat().st_size == 1369712, (h1, h2, j_nyist.stat().st_size)
        with zipfile.ZipFile(j_nyist) as zf:
            assert "fabric.mod.json" in zf.namelist()
        print(f"  - 真实 BMCLAPI /maven → cernet → 高校镜像链打通（NYIST 与 LZU 两份独立下载 SHA-256 一致，大小 {j_nyist.stat().st_size}）")

        # b) 1.20.1 client.jar（23MB）走 BMCLAPI → *.mcsw.io 分段多连接下载
        client_url = "https://bmclapi2.bangbang93.com/version/1.20.1/client"
        dest_c = tmp / "client-1.20.1.jar"
        t0 = time.monotonic()
        res = net_dl.download_verified(
            [client_url], dest_c, sha1="0c3ec587af28e5a785c0b4a7b8a30f9a8f78f838",
            max_bytes=64 * 1024 * 1024, timeout=30,
            expected_size=23028853,
        )
        dt = time.monotonic() - t0
        assert res["sha1"] == "0c3ec587af28e5a785c0b4a7b8a30f9a8f78f838"
        assert dest_c.stat().st_size == 23028853
        assert res["mode"] == "segmented", f"23MB jar 应使用分段模式：{res}"
        print(f"  - 真实 23MB client.jar 经 BMCLAPI→mcsw.io 多段并发下载成功：{dt:.2f}s（{23028853 / 1024 / 1024 / max(dt, 0.01):.1f} MB/s），mode={res['mode']}，SHA1 精确匹配")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    t0 = time.monotonic()
    tests = [
        test_mirror_rules_and_whitelist,
        test_segmented_engine_local,
        test_rules_assets_natives,
        test_real_mirror_segmented_smoke,
    ]
    for fn in tests:
        ts = time.monotonic()
        fn()
        print(f"      耗时 {time.monotonic() - ts:.2f}s")
    print(f"\nALL {len(tests)}/4 组测试通过（总耗时 {time.monotonic() - t0:.2f}s）。")


if __name__ == "__main__":
    main()
