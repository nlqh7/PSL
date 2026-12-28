# -*- coding: utf-8 -*-
"""第二阶段 PCL 规则搬运专项测试：镜像/CF URL 链、Java 精确区间与运行时自动下载、崩溃诊断与脱敏。

隔离红线：
- 导入 server 前将 LOCALAPPDATA / APPDATA 全部重定向到临时目录；pack_share.CACHE_FILE、friend_join 状态/实例根、
  tunnel.CFG_FILE、friends.CFG_FILE 全部指向临时目录；不启动真实服、不碰用户个人 .minecraft。
- 所有下载与 HTTP JSON 接口均用函数级内存桩（不 monkeypatch subprocess.Popen，不发外网请求）。
- 测试用令牌字符串只用于验证脱敏与防泄漏断言，绝不写进仓库以外的位置。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="psl_pcl_ports_test_")).resolve()
os.environ["LOCALAPPDATA"] = str(TMP / "LocalAppData")
os.environ["APPDATA"] = str(TMP / "AppDataRoaming")
os.environ.pop("PSL_RUNTIME_ALLOW_LOOPBACK", None)

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from server import client_runtime, crash_diag, dl_mirrors, friends, pack_share, tunnel  # noqa: E402
from server import friend_join  # noqa: E402

pack_share.CACHE_FILE = TMP / "cache" / "mod_hash_cache.json"
friend_join.STATE_FILE = TMP / "data" / "friend_instances.json"
friend_join.DEFAULT_GAME_ROOT = TMP / "PSLClient"
tunnel.CFG_FILE = TMP / "tunnel.json"
tunnel.WORK_DIR = TMP / "frp_work"
tunnel._CFG_CACHE = None
friends.CFG_FILE = TMP / "data" / "friends.json"

FAKE_TOKEN = "TEST_ONLY_FAKE_MSA_TOKEN_abcdef1234567890XYZ"


def _sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


# ---------------------------------------------------------------------------
# 1. dl_mirrors 与 CF 多路下载链 / 白名单安全
# ---------------------------------------------------------------------------

def test_dl_mirrors_and_cf_urls():
    rel = dl_mirrors.forgecdn_file_relpath(7763248, "F A INFINITY-1.zip")
    assert rel == "/files/7763/248/F%20A%20INFINITY-1.zip", rel
    assert dl_mirrors.forgecdn_file_relpath(7763248, "F%20A%20INFINITY-1.zip") == rel, "已编码文件名不应二次编码"

    u_raw = "https://edge.forgecdn.net/files/7763/248/F%20A%20INFINITY-1.zip"
    urls = dl_mirrors.parse_curseforge_download_urls(u_raw)
    assert len(urls) >= 4, urls
    assert urls[0].startswith("https://edge.forgecdn.net"), urls[0]
    assert len(set(urls)) == len(urls), f"URL 有重复：{urls}"
    for u in urls:
        assert u.startswith("https://") and " " not in u and "%25" not in u, f"非法编码/空格：{u}"
        host = urllib.parse.urlsplit(u).hostname
        assert host in pack_share.PUBLIC_FILE_HOSTS, f"生成域名不在朋友下载白名单：{host}"
    assert any("mediafilez.forgecdn.net" in u for u in urls), urls
    assert any("mod.mcimirror.top" in u for u in urls), urls

    # downloadUrl 为 null 时仅凭 fileId + fileName 拼链；空格先 unquote 再 quote 一次，无裸空格、无双重 %25
    urls_null = dl_mirrors.parse_curseforge_download_urls("", file_id=7763248, file_name="F A INFINITY-1.zip")
    assert urls_null and urls_null[0].startswith("https://edge.forgecdn.net/files/7763/248/"), urls_null
    assert any("mediafilez.forgecdn.net" in u for u in urls_null)
    assert any("mod.mcimirror.top" in u for u in urls_null)
    assert all(" " not in u and "%25" not in u for u in urls_null), urls_null

    # Modrinth MCIM 映射
    m_urls = dl_mirrors.mcim_mod_urls("https://api.modrinth.com/v2/project/sodium")
    assert m_urls and all(u.startswith("https://mod.mcimirror.top/modrinth/") for u in m_urls), m_urls
    cdn_m = dl_mirrors.mcim_mod_urls("https://cdn.modrinth.com/data/AbCdEf/versions/1.0/sodium.jar")
    assert any(u == "https://mod.mcimirror.top/data/AbCdEf/versions/1.0/sodium.jar" for u in cdn_m), cdn_m

    # Maven 库镜像规则：forge maven 走 /maven，通用库走 /libraries
    lib_forge = dl_mirrors.library_urls(
        "https://maven.minecraftforge.net/net/minecraftforge/forge/1.20.1-47.2.0/forge-1.20.1-47.2.0.jar",
        "https://maven.minecraftforge.net/", "net/minecraftforge/forge/1.20.1-47.2.0/forge-1.20.1-47.2.0.jar",
        "net.minecraftforge:forge:1.20.1-47.2.0",
    )
    assert any("bmclapi2.bangbang93.com/maven/" in u for u in lib_forge), lib_forge
    lib_gen = dl_mirrors.library_urls(
        "https://libraries.minecraft.net/com/google/guava/guava/31.1-jre/guava-31.1-jre.jar",
        "https://libraries.minecraft.net/", "com/google/guava/guava/31.1-jre/guava-31.1-jre.jar",
        "com.google.guava:guava:31.1-jre",
    )
    assert any("bmclapi2.bangbang93.com/libraries/" in u for u in lib_gen), lib_gen

    # 朋友下载白名单清洗：放行 mediafilez / MCIM / forgecdn，拒绝内网 IP、非 https、未知域
    clean = pack_share._clean_public_urls([
        "https://mediafilez.forgecdn.net/files/7763/248/a.zip",
        "https://mod.mcimirror.top/files/7763/248/a.zip",
        "http://127.0.0.1:17890/api/token",
        "http://169.254.169.254/latest/meta-data/",
        "https://evil-untrusted.example.com/mod.jar",
        "file:///C:/Windows/win.ini",
        "",
    ])
    assert clean == [
        "https://mediafilez.forgecdn.net/files/7763/248/a.zip",
        "https://mod.mcimirror.top/files/7763/248/a.zip",
    ], clean

    # _lookup_curseforge_fp 对 downloadUrl=None + isAvailable=False 不再丢弃
    fake_sha1 = "a" * 40
    orig_api = pack_share._api_http_json
    calls = []

    def fake_api(method, url, body=None, timeout=12.0):
        calls.append((method, url))
        if "fingerprints" in url:
            return 200, {
                "data": {
                    "exactMatches": [{
                        "id": body["fingerprints"][0],
                        "file": {
                            "id": 7763248,
                            "fileName": "F A INFINITY-1.zip",
                            "downloadUrl": None,
                            "isAvailable": False,
                        },
                    }],
                },
            }
        return 404, {}

    try:
        pack_share._api_http_json = fake_api
        found, net_fail = pack_share._lookup_curseforge_fp([(fake_sha1, 123456789)])
        assert net_fail is False and calls, "指纹接口桩应被真实调用"
        assert fake_sha1 in found, f"downloadUrl=None 被误丢弃：{found}"
        info = found[fake_sha1]
        assert info["source"] == "curseforge"
        u_clean = pack_share._clean_public_urls(info["urls"])
        assert u_clean == info["urls"], "CF 名片输出的 URL 全部必须过白名单"
        assert any("mediafilez.forgecdn.net" in u for u in u_clean)
        assert any("mod.mcimirror.top" in u for u in u_clean)
    finally:
        pack_share._api_http_json = orig_api

    # fetch_json 跨白名单域 302（BMCLAPI -> piston-meta.mojang.com）放行；非白名单域拒绝
    ah = client_runtime._allowed_hosts()
    for host_req in (
        "bmclapi2.bangbang93.com",
        "piston-meta.mojang.com",
        "piston-data.mojang.com",
        "mediafilez.forgecdn.net",
        "launcher.mojang.com",
    ):
        assert host_req in ah, f"运行环境白名单缺少 {host_req}"
    handler = client_runtime._SafeRedirect(ah)
    req = urllib.request.Request("https://bmclapi2.bangbang93.com/v1/packages/x.json")
    r1 = handler.redirect_request(req, None, 302, "Found", {}, "https://piston-meta.mojang.com/v1/packages/x.json")
    assert r1 is not None and r1.full_url.startswith("https://piston-meta.mojang.com")
    blocked = False
    try:
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example.com/steal.json")
    except ValueError:
        blocked = True
    assert blocked, "跨到非白名单域的重定向必须拦截"


# ---------------------------------------------------------------------------
# 2. Java 精确版本区间规则
# ---------------------------------------------------------------------------

def test_java_range_rules():
    assert client_runtime._parse_mojang_java_version("17.0.21.1-1") == (17, 0, 21, 1)
    assert client_runtime._parse_mojang_java_version("8u51-cacert462b08")[:3] == (8, 0, 51)

    r1205 = client_runtime.java_requirement(mc_version="1.20.5")
    assert client_runtime._range_contains(r1205, (21, 0, 13, 0))
    assert not client_runtime._range_contains(r1205, (17, 0, 15, 0))

    r1201_forge = client_runtime.java_requirement(mc_version="1.20.1", loader_kind="forge", loader_version="47.2.0")
    assert client_runtime._range_contains(r1201_forge, (17, 0, 13, 0))
    assert client_runtime._range_contains(r1201_forge, (21, 0, 13, 0))
    assert not client_runtime._range_contains(r1201_forge, (22, 0, 0, 0)), "Forge 45.0.66~47.4.8 应限制 <22"

    r165_25 = client_runtime.java_requirement(mc_version="1.16.5", loader_kind="forge", loader_version="36.2.25")
    assert client_runtime._range_contains(r165_25, (8, 0, 320, 0))
    assert not client_runtime._range_contains(r165_25, (8, 0, 321, 0)), "Forge 36.2.25 应拒绝 8u321+"
    assert not client_runtime._range_contains(r165_25, (17, 0, 1, 0)), "Forge 36.2.25 应拒绝 Java 17"

    r165_26 = client_runtime.java_requirement(mc_version="1.16.5", loader_kind="forge", loader_version="36.2.26")
    assert client_runtime._range_contains(r165_26, (8, 0, 345, 0))
    assert not client_runtime._range_contains(r165_26, (24, 0, 0, 0))

    r171_f = client_runtime.java_requirement(mc_version="1.17.1", loader_kind="forge", loader_version="37.0.0")
    assert client_runtime._range_contains(r171_f, (16, 0, 1, 0))
    assert not client_runtime._range_contains(r171_f, (17, 0, 0, 0)), "Forge 37.0.0~37.0.79 应限制 <17"

    r_fab_old = client_runtime.java_requirement(mc_version="1.21.1", loader_kind="fabric", loader_version="0.16.5")
    assert client_runtime._range_contains(r_fab_old, (21, 0, 13, 0))
    assert not client_runtime._range_contains(r_fab_old, (25, 0, 0, 0)), "Fabric <0.17.0 应限制 <Java 25"

    r_fab_new = client_runtime.java_requirement(mc_version="1.21.1", loader_kind="fabric", loader_version="0.17.0")
    assert client_runtime._range_contains(r_fab_new, (25, 0, 0, 0))

    r_of = client_runtime.java_requirement(mc_version="1.12.2", loader_kind="forge", loader_version="14.23.5.2860", has_optifine=True)
    assert client_runtime._range_contains(r_of, (8, 0, 51, 0))
    assert not client_runtime._range_contains(r_of, (11, 0, 0, 0))


# ---------------------------------------------------------------------------
# 3. 本机区间选 Java 与 Mojang 运行时自动下载/续传
# ---------------------------------------------------------------------------

def test_find_and_download_java_runtime():
    fake_root = TMP / "fake_mc_root"
    j8_dir = fake_root / "runtime" / "jre-legacy" / "bin"
    j21_dir = fake_root / "runtime" / "java-runtime-delta" / "bin"
    j8_dir.mkdir(parents=True, exist_ok=True)
    j21_dir.mkdir(parents=True, exist_ok=True)
    (j8_dir / "javaw.exe").write_bytes(b"fake-j8")
    (j8_dir / "java.exe").write_bytes(b"fake-j8-console")
    (j21_dir / "javaw.exe").write_bytes(b"fake-j21")

    orig_find_java = client_runtime.find_java
    orig_probe = client_runtime._probe_java_version_tuple

    def fake_probe(path):
        p = str(path).replace("/", "\\").lower()
        if "jre-legacy" in p or "fake_j8" in p:
            return (8, 0, 51, 0)
        return (21, 0, 13, 0)

    try:
        # 本机 find_java 只给到 Java 8，但区间要 Java 21：必须从 extra_roots/runtime/*/bin 找到已下载的 Java 21
        client_runtime.find_java = lambda req=8, preferred_java="", use_settings=True: (str(j8_dir / "java.exe"), 8)
        client_runtime._probe_java_version_tuple = fake_probe
        r21 = client_runtime.java_requirement(mc_version="1.21.1")
        got = client_runtime.find_java_in_range(r21, extra_roots=[fake_root], use_settings=False)
        assert got and got[1] == 21 and "java-runtime-delta" in got[0], got
    finally:
        client_runtime.find_java = orig_find_java
        client_runtime._probe_java_version_tuple = orig_probe

    # 模拟全新无 Java 电脑：ensure_java 自动从 Mojang 清单下载 Java 21 到 mc_root/runtime/<组件>/
    jw_bytes = b"MZ-fake-javaw-binary-" + b"W" * 2048
    java_bytes = b"MZ-fake-java-binary-" + b"J" * 2048
    lib_bytes = b"L" * 8192
    sha_jw, sha_java, sha_lib = _sha1(jw_bytes), _sha1(java_bytes), _sha1(lib_bytes)
    url_jw = "https://piston-data.mojang.com/fake/javaw.exe"
    url_java = "https://piston-data.mojang.com/fake/java.exe"
    url_lib = "https://piston-data.mojang.com/fake/libmodules"
    content_by_url = {url_jw: jw_bytes, url_java: java_bytes, url_lib: lib_bytes}

    manifest_obj = {
        "files": {
            "bin/javaw.exe": {"downloads": {"raw": {"url": url_jw, "sha1": sha_jw, "size": len(jw_bytes)}}},
            "bin/java.exe": {"downloads": {"raw": {"url": url_java, "sha1": sha_java, "size": len(java_bytes)}}},
            "lib/modules": {"downloads": {"raw": {"url": url_lib, "sha1": sha_lib, "size": len(lib_bytes)}}},
            # 非 raw 项（目录/链接）跳过
            "bin/linkdir": {"type": "link", "downloads": {}},
            # PCL #3827 黑名单哈希跳过（且不是 bin/javaw.exe）
            "legal/duplicate.txt": {"downloads": {"raw": {
                "url": "https://piston-data.mojang.com/fake/dup", "sha1": "12976a6c2b227cbac58969c1455444596c894656", "size": 10,
            }}},
            # 路径穿越项拒绝写盘
            "sub/../../evil.txt": {"downloads": {"raw": {
                "url": "https://piston-data.mojang.com/fake/evil", "sha1": _sha1(b"evil"), "size": 4,
            }}},
            # sha1 非合法十六进制跳过
            "bad_sha1.txt": {"downloads": {"raw": {"url": "https://piston-data.mojang.com/fake/bad", "sha1": "xyz", "size": 3}}},
        },
    }

    def fake_fj(urls, timeout=15.0):
        u0 = urls[0]
        if "all.json" in u0:
            return {
                "windows-x64": {
                    "java-runtime-delta": [{
                        "version": {"name": "21.0.13.1-1"},
                        "manifest": {"url": "https://piston-meta.mojang.com/v1/packages/fake/manifest.json"},
                    }],
                    "java-runtime-gamma": [{
                        "version": {"name": "17.0.21.1-1"},
                        "manifest": {"url": "https://piston-meta.mojang.com/v1/packages/gamma/manifest.json"},
                    }],
                    "minecraft-java-exe": [{"version": {"name": "14"}, "manifest": {"url": "https://piston-meta.mojang.com/skip.json"}}],
                },
            }
        if u0.endswith("manifest.json"):
            return manifest_obj
        raise RuntimeError("unexpected fj url " + u0)

    dl_calls = []

    def fake_dl(urls, dest, sha1="", max_bytes=0, timeout=60, cancel_check=None):
        assert urls and all(u.startswith("https://") for u in urls), f"下载桩收到空/非https URL：{urls}"
        u0 = urls[0]
        assert u0 in content_by_url, f"意外下载 URL（黑名单/穿越项未被过滤？）：{u0}"
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content_by_url[u0])
        dl_calls.append(str(dest))

    dl_root = TMP / "brand_new_pc_mc_root"
    orig_fj = client_runtime.fetch_json
    orig_dl_file = client_runtime._dl_file
    orig_fj_find = client_runtime.find_java
    orig_probe2 = client_runtime._probe_java_version_tuple
    try:
        # 全新电脑模拟：本机 find_java 直接抛找不到 Java；_probe_java_version_tuple 对下载落盘路径返回 Java 21
        def _no_java(*a, **kw):
            raise RuntimeError("本机没有任何 Java（模拟全新电脑）")

        def _probe_dl(path):
            p = str(path)
            if str(dl_root.resolve()).lower() in str(Path(p).resolve()).lower():
                return (21, 0, 13, 0)
            return orig_probe2(path)

        client_runtime.find_java = _no_java
        client_runtime._probe_java_version_tuple = _probe_dl
        # download_java_runtime 内部在函数入口解析全局 fetch_json / _dl_file，直接替换模块全局验证 ensure_java 真链路
        client_runtime.fetch_json = fake_fj
        client_runtime._dl_file = fake_dl

        req21 = client_runtime.java_requirement(mc_version="1.21.1")
        out_path, out_major = client_runtime.download_java_runtime(req21, dl_root)
        assert out_major == 21 and Path(out_path).name.lower() == "javaw.exe", (out_path, out_major)
        comp_dir = Path(out_path).parent.parent
        assert (comp_dir / "bin" / "javaw.exe").read_bytes() == jw_bytes
        assert (comp_dir / "bin" / "java.exe").read_bytes() == java_bytes
        assert (comp_dir / "lib" / "modules").read_bytes() == lib_bytes
        assert not (comp_dir / "legal" / "duplicate.txt").exists(), "黑名单哈希不应下载"
        assert not (comp_dir / "bad_sha1.txt").exists(), "非合法 sha1 项不应下载"
        assert not (comp_dir / "sub" / ".." / ".." / "evil.txt").exists()
        assert not (dl_root / "evil.txt").exists(), "路径穿越防护失效"
        assert len(dl_calls) == 3, f"应只下载 3 个合法文件，实际 {len(dl_calls)}：{dl_calls}"

        # 断点续传 / 幂等：文件与哈希已存在时不重复调用下载器
        out_path2, out_major2 = client_runtime.download_java_runtime(req21, dl_root)
        assert out_major2 == 21 and out_path2 == out_path
        assert len(dl_calls) == 3, f"已存在且哈希匹配的文件仍被重下了：{len(dl_calls)}"

        # ensure_java 全链路（本机无 Java → 自动下载 → 再查区间命中）
        out_ens = client_runtime.ensure_java(
            {"javaVersion": {"majorVersion": 21}}, "1.21.1", "fabric", "0.17.0",
            mc_root=dl_root, use_settings=False,
        )
        assert out_ens[1] == 21 and str(dl_root.resolve()).lower() in str(Path(out_ens[0]).resolve()).lower(), out_ens
    finally:
        client_runtime.fetch_json = orig_fj
        client_runtime._dl_file = orig_dl_file
        client_runtime.find_java = orig_fj_find
        client_runtime._probe_java_version_tuple = orig_probe2


# ---------------------------------------------------------------------------
# 4. 崩溃诊断规则、旧报告隔离与全字段脱敏
# ---------------------------------------------------------------------------

CASE_SEQ = [0]


def _run_crash_case(name: str, log_text: str = "", crash_text: str | None = None,
                    debug_text: str = "", extra_mods=(), since_delta: float = -60.0, exit_code: int = 1) -> dict:
    CASE_SEQ[0] += 1
    inst = TMP / "crash_cases" / f"{CASE_SEQ[0]:02d}_{name}"
    (inst / "logs").mkdir(parents=True, exist_ok=True)
    (inst / "mods").mkdir(parents=True, exist_ok=True)
    for jn in extra_mods:
        (inst / "mods" / jn).write_bytes(b"jar")
    if log_text is not None:
        (inst / "logs" / "psl-latest.log").write_text(log_text, encoding="utf-8")
    if debug_text:
        (inst / "logs" / "debug.log").write_text(debug_text, encoding="utf-8")
    now = time.time()
    if crash_text is not None:
        (inst / "crash-reports").mkdir(parents=True, exist_ok=True)
        cp = inst / "crash-reports" / "crash-2026-12-28_10.00.00-client.txt"
        cp.write_text(crash_text, encoding="utf-8")
        mt = now - 5
        os.utime(cp, (mt, mt))
    return crash_diag.analyze_instance(inst, exit_code=exit_code, since_ts=now + since_delta)


def test_crash_diag_rules_and_safety():
    # 正常退出不产出诊断（前端绝不显示告警）
    assert _run_crash_case("ok_exit", log_text="[Render thread/INFO]: Stopping!", exit_code=0) == {}

    r = _run_crash_case("oom", log_text=f"java.lang.OutOfMemoryError: Java heap space\naccessToken={FAKE_TOKEN}\n")
    assert "内存不足" in r["headline"], r
    assert r["items"] and FAKE_TOKEN not in json.dumps(r, ensure_ascii=False), r

    r32 = _run_crash_case("j32", log_text="Could not reserve enough space for 1048576KB object heap\n")
    assert "32 位" in r32["headline"], r32

    rjv = _run_crash_case("jtoohigh", log_text="java.lang.NoSuchFieldException: ucp\n")
    assert "Java" in rjv["headline"] and "高" in rjv["headline"], rjv

    rfg = _run_crash_case("forge_manifest", log_text="java.lang.NoSuchMethodError: 'void sun.security.util.ManifestEntryVerifier.getShaDigest()'")
    assert "Forge" in rfg["headline"] and any("36.2.26" in x for x in rfg["items"]), rfg

    rcl = _run_crash_case(
        "class_ver",
        log_text="java.lang.UnsupportedClassVersionError: com/x/Main has been compiled by a more recent version of the Java Runtime "
                 "(class file version 61.0), this version of the Java Runtime only recognizes class file versions up to 52.0",
    )
    assert "Java 17" in rcl["headline"] and "Java 8" in rcl["headline"], rcl

    rof = _run_crash_case("optifine_forge", log_text="java.lang.NoSuchMethodError: 'void net.minecraft.client.renderer.texture.SpriteContents.<init>'")
    assert "OptiFine" in rof["headline"], rof

    rj9 = _run_crash_case("openj9", log_text="at .J9VMInternals.initializeJDKInternals(J9VMInternals.java:1)")
    assert "OpenJ9" in rj9["headline"], rj9

    rdup = _run_crash_case(
        "dup",
        log_text=(
            "net.minecraftforge.fml.common.DuplicateModsFoundException: \n"
            "Duplicate Mods:\n"
            "\tsodium : D:\\Users\\SecretUser\\mods\\sodium-0.5.8.jar\n"
            "\tsodium : D:\\Users\\SecretUser\\mods\\sodium-0.5.11.jar\n"
        ),
    )
    assert "重复" in rdup["headline"], rdup
    assert "sodium-0.5.8.jar" in rdup["mods"] and "sodium-0.5.11.jar" in rdup["mods"], rdup
    assert "SecretUser" not in json.dumps(rdup, ensure_ascii=False) and "D:" not in json.dumps(rdup, ensure_ascii=False)

    rmiss = _run_crash_case(
        "miss_dep",
        log_text=(
            "[main/ERROR]: Missing or unsupported mandatory dependencies:\n"
            "\tfabric (fabric) version 0.14.0 or later is required, which is missing!\n"
            "\tcloth-config (cloth-config) 11.0.0 or later is required, which is missing!\n"
            "at net.fabricmc.loader.impl.FormattedException.ofLocalized(FormattedException.java:63)\n"
        ),
    )
    assert "前置" in rmiss["headline"], rmiss
    assert len(rmiss["deps"]) >= 2 and any("fabric" in d for d in rmiss["deps"]), rmiss

    rfab = _run_crash_case(
        "fab_sol",
        log_text=(
            "A potential solution has been determined, this may resolve your problem:\n"
            "\t - Replace mod 'sodium' with version 0.5.8+mc1.20.1\n"
            "\t - Install fabric-api\n"
        ),
    )
    assert "Fabric" in rfab["headline"], rfab
    assert any("sodium" in d for d in rfab["deps"]), rfab

    rcfg = _run_crash_case(
        "cfg",
        log_text="[Render thread/INFO]: Loading config",
        crash_text=(
            "---- Minecraft Crash Report ----\n"
            "Description: Mod loading has failed\n"
            "Failed loading config file C:\\Users\\SecretUser\\instance\\config\\create-server.toml of type CONFIG for modid create\n"
        ),
    )
    assert "create-server.toml" in rcfg["headline"], rcfg
    assert "SecretUser" not in json.dumps(rcfg, ensure_ascii=False) and "C:" not in json.dumps(rcfg, ensure_ascii=False), rcfg

    # 旧崩溃报告不误判：报告 mtime 在 2 小时前，而本次启动只有 60 秒
    CASE_SEQ[0] += 1
    stale_inst = TMP / "crash_cases" / f"{CASE_SEQ[0]:02d}_stale_report"
    (stale_inst / "logs").mkdir(parents=True, exist_ok=True)
    (stale_inst / "crash-reports").mkdir(parents=True, exist_ok=True)
    (stale_inst / "logs" / "psl-latest.log").write_text(
        f"[12:00:00] [Render thread/INFO]: Starting minecraft\njava.lang.OutOfMemoryError: Java heap space\naccessToken={FAKE_TOKEN}\n",
        encoding="utf-8",
    )
    old_cr = stale_inst / "crash-reports" / "crash-2026-12-26_01.00.00-client.txt"
    old_cr.write_text("Description: Exception in server tick loop\n-- MOD optifine\nMod File: OptiFine.jar\n", encoding="utf-8")
    old_ts = time.time() - 7200
    os.utime(old_cr, (old_ts, old_ts))
    r_stale = crash_diag.analyze_instance(stale_inst, exit_code=1, since_ts=time.time() - 60)
    assert "内存不足" in r_stale["headline"] and "optifine" not in r_stale["mods"] and "OptiFine" not in r_stale["headline"], r_stale
    assert FAKE_TOKEN not in json.dumps(r_stale, ensure_ascii=False)

    # 崩溃报告 `-- MOD` 精确点名 jar
    rmod = _run_crash_case(
        "modfile",
        log_text="[Render thread/ERROR]: Something failed\n",
        crash_text=(
            "---- Minecraft Crash Report ----\n"
            "Description: Exception in server tick loop\n\n-- MOD create\n"
            "    Failure message: java.lang.NullPointerException: Cannot invoke\n"
            "    Mod File: create-1.20.1-0.5.1.jar\n"
        ),
    )
    assert "create-1.20.1-0.5.1.jar" in rmod["mods"] and "create" in rmod["headline"], rmod

    # Mixin 失败 + 本地 jar 反查
    rmix = _run_crash_case(
        "mixin",
        log_text="org.spongepowered.mixin.injection.throwables.MixinApplyError: Mixin [sodium.mixins.json] from phase [DEFAULT] in config [sodium.mixins.json] FAILED during APPLY from mod [sodium] from ...\n",
        extra_mods=("sodium-0.5.8.jar",),
    )
    assert "Mixin" in rmix["headline"], rmix
    assert any("sodium" in m for m in rmix["mods"]), rmix

    # 堆栈关键字反查本地 jar
    rstack = _run_crash_case(
        "stack_kw",
        log_text=(
            "[12:00:00] [Render thread/INFO]: Loading\n"
            "[12:00:01] [Render thread/FATAL]: Reported exception thrown!\n"
            "java.lang.RuntimeException: fail\n"
            "\tat io.redspace.ironsspellbooks.player.SpellEvent.onCast(SpellEvent.java:55)\n"
            "\tat io.redspace.ironsspellbooks.capabilities.MagicData.get(MagicData.java:31)\n"
            "\tat io.redspace.ironsspellbooks.spell.SpellData.get(SpellData.java:42)\n"
            "[12:00:02] [Render thread/INFO]: end\n"
            "Forge Mod Loader 47.2.0 loaded\n"
        ),
        extra_mods=("irons_spellbooks-1.20.1-3.4.0.jar",),
    )
    assert any("irons" in m.lower().replace("_", "") for m in rstack["mods"]), rstack

    # friend_join.job_status 集成：崩溃退出时输出 diag，且 token 在 detail/log_tail/diag 中全部脱敏为 ***
    CASE_SEQ[0] += 1
    job_inst = TMP / "crash_cases" / f"{CASE_SEQ[0]:02d}_jobstatus"
    (job_inst / "logs").mkdir(parents=True, exist_ok=True)
    (job_inst / "logs" / "psl-latest.log").write_text(
        f"[12:00:00] [Render thread/ERROR]: java.lang.OutOfMemoryError: Java heap space\n"
        f"[12:00:00] [Render thread/ERROR]: token debug = {FAKE_TOKEN}\n",
        encoding="utf-8",
    )

    class _ProcExit1:
        pid = 999999

        def poll(self):
            return 1

    orig_proc = friend_join._PROC
    orig_job = dict(friend_join._JOB)
    orig_tail = friend_join._LAST_CRASH_TAIL
    orig_launched_at = friend_join._GAME_LAUNCHED_AT
    orig_cache = dict(friend_join._DIAG_CACHE)
    orig_iif = friend_join.instance_dir_for
    orig_secrets_len = len(friend_join._REDACT_SECRETS)
    try:
        friend_join._REDACT_SECRETS.append(FAKE_TOKEN)
        friend_join.instance_dir_for = lambda name: job_inst
        friend_join._GAME_LAUNCHED_AT = time.time() - 30
        friend_join._LAST_CRASH_TAIL = ""
        friend_join._DIAG_CACHE.clear()
        friend_join._PROC = _ProcExit1()
        with friend_join._JOB_LOCK:
            friend_join._JOB.update({
                "launched": True, "game_running": True, "instance_name": "test-crash-inst",
                "detail": f"游戏已启动 token={FAKE_TOKEN}",
            })
        st = friend_join.job_status()
        st_json = json.dumps(st, ensure_ascii=False)
        assert FAKE_TOKEN not in st_json, f"job_status 泄露 token：{st_json}"
        assert st["exit_code"] == 1 and st["game_running"] is False
        assert st.get("diag") and "内存不足" in st["diag"]["headline"], st.get("diag")
        assert "***" in (st.get("log_tail") or "") and "***" in (st.get("detail") or "")
    finally:
        friend_join._PROC = orig_proc
        with friend_join._JOB_LOCK:
            friend_join._JOB.clear()
            friend_join._JOB.update(orig_job)
        friend_join._LAST_CRASH_TAIL = orig_tail
        friend_join._GAME_LAUNCHED_AT = orig_launched_at
        friend_join._DIAG_CACHE.clear()
        friend_join._DIAG_CACHE.update(orig_cache)
        friend_join.instance_dir_for = orig_iif
        del friend_join._REDACT_SECRETS[orig_secrets_len:]


def test_crash_tail_not_reused_across_relaunch():
    import threading

    inst = TMP / "crash_relaunch_inst"
    logp = inst / "logs" / "psl-latest.log"
    logp.parent.mkdir(parents=True, exist_ok=True)
    logp.write_text("java.lang.OutOfMemoryError: Java heap space OLD_CRASH_MARKER\n", encoding="utf-8")

    class _FakeProc:
        def __init__(self, pid: int, rc):
            self.pid = pid
            self._rc = rc

        def poll(self):
            return self._rc

    gate = threading.Event()

    def _fake_job_runner(*_a, **_kw):
        gate.wait(timeout=8.0)

    orig_proc = friend_join._PROC
    orig_tail = friend_join._LAST_CRASH_TAIL
    orig_launched_at = friend_join._GAME_LAUNCHED_AT
    orig_cache = dict(friend_join._DIAG_CACHE)
    orig_job = dict(friend_join._JOB)
    orig_iif = friend_join.instance_dir_for
    orig_runner = friend_join._run_job_safe
    try:
        with friend_join._JOB_LOCK:
            friend_join._PROC = _FakeProc(111, 1)
            friend_join._LAST_CRASH_TAIL = ""
            friend_join._GAME_LAUNCHED_AT = time.time() - 100
            friend_join._DIAG_CACHE.clear()
            friend_join._JOB.update({"launched": True, "game_running": True, "running": False, "instance_name": "relaunch-inst", "finished": True})
        friend_join.instance_dir_for = lambda _name: inst

        st_old = friend_join.job_status()
        assert "OLD_CRASH_MARKER" in (st_old.get("log_tail") or "") and st_old["exit_code"] == 1, st_old

        # 点击「再次启动」：新任务已开始准备（模拟后台联网拉名片被 Event 卡住），旧进程此刻必须被解绑
        friend_join._run_job_safe = _fake_job_runner
        r = friend_join.start_job(mgr=None, body={"address": "127.0.0.1:25565", "launch": True, "save_friend": False})
        assert r.get("ok") and r.get("started"), r
        assert friend_join._PROC is None and friend_join._LAST_CRASH_TAIL == "", "start_job 未同步解绑旧 _PROC"
        st_prep = friend_join.job_status()
        assert st_prep["game_running"] is False and st_prep.get("exit_code") is None, st_prep
        assert not st_prep.get("log_tail") and "OLD_CRASH_MARKER" not in json.dumps(st_prep, ensure_ascii=False), st_prep

        # 新游戏进程拉起并写入自己的新日志（在 _JOB_LOCK 内原子替换）
        logp.write_text("Duplicate mods found NEW_CRASH_MARKER sodium-fabric.jar\n", encoding="utf-8")
        with friend_join._JOB_LOCK:
            friend_join._GAME_LAUNCHED_AT = time.time()
            friend_join._LAST_CRASH_TAIL = ""
            friend_join._PROC = _FakeProc(222, None)
            friend_join._JOB.update({"launched": True, "game_running": True, "running": False, "instance_name": "relaunch-inst"})
        st_run = friend_join.job_status()
        assert st_run["game_running"] is True and not st_run.get("log_tail"), st_run

        # 新游戏退出码 1 后，log_tail 必须来自本次新日志，绝不能回用旧崩溃尾部
        friend_join._PROC._rc = 1
        st_crashed = friend_join.job_status()
        assert "NEW_CRASH_MARKER" in (st_crashed.get("log_tail") or "") and "OLD_CRASH_MARKER" not in st_crashed.get("log_tail"), st_crashed
        gate.set()
    finally:
        gate.set()
        time.sleep(0.05)
        friend_join._PROC = orig_proc
        friend_join._LAST_CRASH_TAIL = orig_tail
        friend_join._GAME_LAUNCHED_AT = orig_launched_at
        friend_join._DIAG_CACHE.clear()
        friend_join._DIAG_CACHE.update(orig_cache)
        with friend_join._JOB_LOCK:
            friend_join._JOB.clear()
            friend_join._JOB.update(orig_job)
        friend_join.instance_dir_for = orig_iif
        friend_join._run_job_safe = orig_runner


def main():
    tests = [
        ("镜像/CF URL 链/白名单与跨域 302 校验", test_dl_mirrors_and_cf_urls),
        ("Java 精确版本区间规则", test_java_range_rules),
        ("Java 本机区间匹配与 Mojang 运行时自动下载/幂等", test_find_and_download_java_runtime),
        ("PCL 崩溃诊断规则/旧报告隔离/token 脱敏/job_status 集成", test_crash_diag_rules_and_safety),
        ("再次启动后崩溃日志尾部与退出码不串用旧进程", test_crash_tail_not_reused_across_relaunch),
    ]
    passed = 0
    try:
        for title, fn in tests:
            t0 = time.time()
            fn()
            passed += 1
            print(f"[PASS] {title} ({time.time() - t0:.2f}s)", flush=True)
        print(f"\nALL {passed}/{len(tests)} 组测试通过。", flush=True)
    finally:
        # 只清理本测试专属临时目录
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
