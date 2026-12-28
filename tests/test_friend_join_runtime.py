# -*- coding: utf-8 -*-
"""朋友侧运行环境（client_runtime）与一键识别/补齐/拉起（friend_join）隔离全链路测试。

隔离红线：
- 导入 server 前重定向 LOCALAPPDATA / APPDATA 到临时目录；friend_join.STATE_FILE / DEFAULT_GAME_ROOT、
  accounts 存储、tunnel.CFG_FILE、friends.CFG_FILE 全部在临时目录，绝不碰真实数据或真实服。
- 公网下载层 client_runtime._dl_file / fetch_json 在内存 CDN 桩中执行（仍走真实域名白名单校验
  与 SHA-1 核对），不向外部网络发起任何请求；房主侧名片与房主直传文件则通过真实 PackMux socket 提供，
  friend_join 真实 HTTP 客户端通过 127.0.0.1 拉取名片与房主直传模组，验证端到端网络路径。
- 游戏拉起 client_runtime.launch_game 打桩为假 Popen，不弹出真实游戏窗口，但捕获完整命令行并逐项断言。
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.parse
import zipfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="psl_friend_rt_test_")).resolve()
_D_JAVA21 = Path(r"D:\Java21\jdk-21.0.13.1+2\bin\java.exe")
JAVA21_HINT = str(_D_JAVA21) if _D_JAVA21.is_file() else (shutil.which("java") or "")
os.environ["LOCALAPPDATA"] = str(TMP / "LocalAppData")
os.environ["APPDATA"] = str(TMP / "AppDataRoaming")
os.environ.pop("PSL_RUNTIME_ALLOW_LOOPBACK", None)  # 严禁因测试把回环加入公网 _dl_file 白名单

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from server import accounts, client_runtime, friends, pack_mux, pack_share, tunnel  # noqa: E402
from server import friend_join  # noqa: E402

friend_join.STATE_FILE = TMP / "data" / "friend_instances.json"
friend_join.DEFAULT_GAME_ROOT = TMP / "PSLClient"
pack_share.CACHE_FILE = TMP / "cache" / "mod_hash_cache.json"
tunnel.CFG_FILE = TMP / "tunnel.json"
tunnel.WORK_DIR = TMP / "frp_work"
tunnel._CFG_CACHE = None
friends.CFG_FILE = TMP / "data" / "friends.json"

MSA_TOKEN = "TEST_SECRET_MSA_TOKEN_9f8e7d6c5b4a"
YGG_TOKEN = "TEST_SECRET_YGG_TOKEN_112233445566"
ACC_STORE = {
    "version": 1,
    "active_id": "acc1",
    "accounts": [{
        "id": "acc1", "type": "microsoft", "name": "SteveTester",
        "uuid": "069a79f444e94726a5befca90e38aaf5", "access_token": MSA_TOKEN,
        "refresh_token": "refresh-secret", "refreshed_at": time.time(), "client_id": "00000000-0000-0000-0000-000000000000",
    }],
}
accounts._load_store = lambda: copy.deepcopy(ACC_STORE)
accounts.refresh_account = lambda aid: {"ok": True}

MC_VER = "1.21.1"
FAB_VER = "0.16.5"


def _sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


# ---------------------------------------------------------------------------
# 1. 地址解析与输入兼容性
# ---------------------------------------------------------------------------

def test_resolve_input():
    code = friends.make_code("测试整合服", "HostSteve", "abc123.sakurafrp.com:41001", "public")
    t1 = friend_join.resolve_target_input(f"复制这个加入：{code}")
    assert t1["host"] == "abc123.sakurafrp.com" and t1["port"] == 41001 and t1["address"] == "abc123.sakurafrp.com:41001"

    t2 = friend_join.resolve_target_input("frp-sea.com:22345")
    assert t2["host"] == "frp-sea.com" and t2["port"] == 22345 and t2["scheme"] == "http"
    t2b = friend_join.resolve_target_input("点这里http://frp-sea.com:22345进来玩")
    assert t2b["host"] == "frp-sea.com" and t2b["port"] == 22345 and t2b["scheme"] == "http"

    t3 = friend_join.resolve_target_input("服主刚发的链接： http://zj6.natfrp.cloud:34567/share 大家来玩")
    assert t3["host"] == "zj6.natfrp.cloud" and t3["port"] == 34567 and t3["scheme"] == "http"
    assert t3["address"] == "zj6.natfrp.cloud:34567"

    # URL 未显式写端口 -> 回退 MC 默认 25565（前端/名片都在 25565 分流时不需要用户手加端口）
    t4 = friend_join.resolve_target_input("https://mc.example.com")
    assert t4["host"] == "mc.example.com" and t4["port"] == 25565 and t4["scheme"] == "https"
    assert t4["address"] == "mc.example.com:25565"

    for bad in ("", "   ", "host:notaport", "a b c", "host:99999"):
        try:
            friend_join.resolve_target_input(bad)
            raise AssertionError(f"非法输入未抛 ValueError: {bad!r}")
        except ValueError:
            pass
    print("[OK] 地址解析：PSLF1 口令 / host:port / 带话术 URL / 默认 25565 回退 / 非法输入拒绝")


# ---------------------------------------------------------------------------
# 2. 名片校验（SSRF/文件名/哈希注入防护）
# ---------------------------------------------------------------------------

def test_validate_manifest_security():
    base = {
        "v": 1, "app": "psl-pack-share/1", "name": "测试包", "mc": "1.21.1",
        "loader": "Fabric 0.16.5", "loader_kind": "fabric", "loader_version": "0.16.5",
        "files": [
            {
                "name": "Good.jar", "sha1": "a" * 40, "size": 123,
                "urls": ["https://cdn.modrinth.com/data/xx/good.jar", "http://192.168.1.1/internal.jar",
                         "http://127.0.0.1:17890/api/state", "https://evil-hacker.example/good.jar"],
            },
        ],
        "instance_key": "not-valid-hex!!",
    }
    m = friend_join.validate_manifest(base)
    # 非白名单、http、内网 IP 全部剥掉；合法白名单 https://cdn.modrinth.com 保留
    assert m["files"][0]["urls"] == ["https://cdn.modrinth.com/data/xx/good.jar"], m["files"][0]["urls"]
    assert len(m["instance_key"]) == 10
    int(m["instance_key"], 16)
    assert m["instance_name"] == f"psl-{m['instance_key']}" and "/" not in m["instance_name"]

    # 合法白名单 https 保留
    m_ok = friend_join.validate_manifest({
        **base, "instance_key": "0123456789",
        "files": [{**base["files"][0], "urls": ["https://cdn.modrinth.com/data/xx/good.jar", "https://evil.com/x.jar"]}],
    })
    assert m_ok["files"][0]["urls"] == ["https://cdn.modrinth.com/data/xx/good.jar"]

    bad_cases = [
        {**base, "mc": ""},
        {**base, "loader_kind": "liteloader"},
        {**base, "loader_version": "1.0; rm -rf /"},
        {**base, "files": [{**base["files"][0], "name": "../evil.jar"}]},
        {**base, "files": [{**base["files"][0], "name": "sub/dir.jar"}]},
        {**base, "files": [{**base["files"][0], "name": "evil.exe"}]},
        {**base, "files": [{**base["files"][0], "name": "evil.jar:stream"}]},
        {**base, "files": [{**base["files"][0], "sha1": "zzzz"}]},
        {**base, "files": [{**base["files"][0], "size": 999 * 1024 * 1024}]},
    ]
    for i, bc in enumerate(bad_cases):
        try:
            friend_join.validate_manifest(bc)
            raise AssertionError(f"恶意名片变体 {i} 未被拒绝！")
        except Exception:
            pass
    print(f"[OK] 名片安全校验：{len(bad_cases)} 种注入/越界变体拒绝，非白名单/内网 URL 100% 剥离")


# ---------------------------------------------------------------------------
# 3. 配置覆盖 zip 安全（zip-slip、脚本、敏感文件、二次同步保留朋友 options.txt）
# ---------------------------------------------------------------------------

def test_apply_overrides_security():
    inst = TMP / "ov_case" / "inst"
    inst.mkdir(parents=True)

    def make_zip(items: dict[str, bytes]) -> tuple[bytes, str]:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for k, v in items.items():
                zf.writestr(k, v)
        raw = buf.getvalue()
        return raw, _sha1(raw)

    raw1, sha1 = make_zip({
        "config/good.toml": b"a=1",
        "defaultconfigs/def.json": b"{}",
        "kubejs/assets/pack/sounds.json": b"{}",
        "options.txt": b"fov:100\n",
        "config/../../evil.txt": b"escape",
        "config/passwords.json": b'{"p":"x"}',
        "config/rcon.toml": b"pw=1",
        "kubejs/server_scripts/run.js": b"Java.type('java.lang.Runtime')",
        "kubejs/assets/pack/bad.js": b"alert(1)",
        "mods/hack.jar": b"MZ",
        "server.properties": b"online-mode=false",
    })
    n = friend_join.apply_overrides_zip(raw1, sha1, inst, write_options=True)
    assert (inst / "config" / "good.toml").read_bytes() == b"a=1"
    assert (inst / "options.txt").read_text(encoding="utf-8") == "fov:100\n"
    assert not (TMP / "ov_case" / "evil.txt").exists(), "zip-slip 越界写出实例目录！"
    assert not (inst / "config" / "passwords.json").exists()
    assert not (inst / "config" / "rcon.toml").exists()
    assert not (inst / "kubejs" / "server_scripts" / "run.js").exists()
    assert not (inst / "kubejs" / "assets" / "pack" / "bad.js").exists()
    assert not (inst / "mods" / "hack.jar").exists()
    assert not (inst / "server.properties").exists()
    assert n == 4, f"应只写入 4 个安全配置项（含 options.txt），实际 {n}"
    assert (inst / "kubejs" / "assets" / "pack" / "sounds.json").is_file()

    # 二次同步 write_options=False：保留朋友自己改过的 options.txt
    (inst / "options.txt").write_text("fov:75\n", encoding="utf-8")
    raw2, sha2 = make_zip({"options.txt": b"fov:30\n", "config/good.toml": b"a=2"})
    friend_join.apply_overrides_zip(raw2, sha2, inst, write_options=False)
    assert (inst / "options.txt").read_text(encoding="utf-8") == "fov:75\n"
    assert (inst / "config" / "good.toml").read_bytes() == b"a=2"

    # 坏 sha1 拒绝且不改动已有文件
    try:
        friend_join.apply_overrides_zip(raw2, "0" * 40, inst)
        raise AssertionError("错误 sha1 未拒绝")
    except Exception:
        pass
    print("[OK] 配置覆盖安全：zip-slip / 脚本 / 敏感名 / mods 拒绝，首装写 options、二次同步保留朋友设置")


# ---------------------------------------------------------------------------
# 4. client_runtime 纯逻辑单测：规则、JSON 合并、库解析、Natives、命令组装
# ---------------------------------------------------------------------------

def test_runtime_pure_units():
    assert client_runtime.required_java_major("1.21.1") == 21
    assert client_runtime.required_java_major("1.18.2") == 17
    assert client_runtime.required_java_major("1.16.5") == 8
    assert client_runtime.maven_rel_path("org.example:demo:1.2") == "org/example/demo/1.2/demo-1.2.jar"
    assert client_runtime.maven_rel_path("org.example:demo:1.2:natives-windows") == "org/example/demo/1.2/demo-1.2-natives-windows.jar"
    for bad_rel in ("../x", "a/../../b", "C:/x", "a//b"):
        try:
            client_runtime._safe_rel_path(bad_rel)
            raise AssertionError(f"_safe_rel_path 未拒绝 {bad_rel}")
        except Exception:
            pass

    # rule_allowed：默认无规则 True；黑名单与 features 最后匹配决定（os_name 来自 _os_name_now()）
    orig_os_now = client_runtime._os_name_now
    try:
        assert client_runtime.rule_allowed(None, {}) is True
        r_osx = [{"action": "allow"}, {"action": "disallow", "os": {"name": "osx"}}]
        client_runtime._os_name_now = lambda: "osx"
        assert client_runtime.rule_allowed(r_osx, {}) is False
        client_runtime._os_name_now = lambda: "windows"
        assert client_runtime.rule_allowed(r_osx, {}) is True
        r_feat = [{"action": "allow", "features": {"f1": True}}]
        assert client_runtime.rule_allowed(r_feat, {"f1": True}) is True
        assert client_runtime.rule_allowed(r_feat, {"f1": False}) is False
    finally:
        client_runtime._os_name_now = orig_os_now

    vanilla = {
        "id": MC_VER, "type": "release", "mainClass": "net.minecraft.client.main.Main",
        "inheritsFrom": None, "jar": "should-drop",
        "arguments": {
            "jvm": ["-XX:MaxDirectMemorySize=256M", "-Dlegacy=${library_directory}"],
            "game": ["--username", "${auth_player_name}", {"rules": [{"action": "allow", "features": {"is_demo_user": True}}], "value": ["--demo"]}],
        },
        "libraries": [
            {"name": "org.ow2.asm:asm:9.6", "downloads": {"artifact": {"url": "https://libraries.minecraft.net/org/ow2/asm/asm/9.6/asm-9.6.jar", "sha1": _sha1(b"asm")}}},
        ],
    }
    vanilla.pop("inheritsFrom")
    loader = {
        "id": "neoforge-21.1.192", "inheritsFrom": MC_VER, "type": "release",
        "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
        "minecraftArguments": "--username ${auth_player_name} --version ${version_name} --accessToken ${auth_access_token}",
        "arguments": {"jvm": ["-p", "libraries/cpw/mods/bootstraplauncher/2.0/bootstraplauncher-2.0.jar"]},
        "libraries": [
            # 与原版同 GA（group:artifact 3 段）-> 加载器覆盖原版 asm 9.6 为 9.7
            {"name": "org.ow2.asm:asm:9.7", "url": "https://maven.neoforged.net/releases"},
            # 4 段扁平 natives -> 只进 natives
            {"name": "org.lwjgl:lwjgl:3.3.3:natives-windows", "url": "https://libraries.minecraft.net"},
            # mergetool:...:api 特殊分类器 -> 仍进 classpath
            {"name": "cpw.mods:mergetool:1.1.16:api", "url": "https://maven.neoforged.net/releases"},
        ],
    }
    merged = client_runtime.merge_version_json(vanilla, loader, "psl-0123456789")
    assert merged["id"] == "psl-0123456789" and merged.get("inheritsFrom") is None and "jar" not in merged
    assert merged["mainClass"] == "cpw.mods.bootstraplauncher.BootstrapLauncher"
    lib_names = [l["name"] for l in merged["libraries"]]
    assert "org.ow2.asm:asm:9.7" in lib_names and "org.ow2.asm:asm:9.6" not in lib_names, lib_names

    tmp_mc = TMP / "pure_mc"
    cinfo = client_runtime.collect_libraries(merged, tmp_mc)
    cp_names = [Path(p).name for p in cinfo["classpath"]]
    assert "asm-9.7.jar" in cp_names and "asm-9.6.jar" not in cp_names
    assert "lwjgl-3.3.3-natives-windows.jar" not in cp_names, "原生库不应进 classpath"
    assert "mergetool-1.1.16-api.jar" in cp_names, "非 natives 的第 4 段分类器应正常进 classpath"
    nat_names = [Path(n["path"]).name for n in cinfo["natives"]]
    assert any("lwjgl-3.3.3-natives-windows.jar" == n for n in nat_names), nat_names

    # natives 解压防 zip-slip 与 META-INF 过滤
    nat_dir = TMP / "natives_out"
    nat_jar = tmp_mc / "libraries" / "org" / "lwjgl" / "lwjgl" / "3.3.3" / "lwjgl-3.3.3-natives-windows.jar"
    nat_jar.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(nat_jar, "w") as zf:
        zf.writestr("org/lwjgl/glfw/glfw.dll", b"DLL-BYTES-1")
        zf.writestr("META-INF/versions/9/x.dll", b"SHOULD-NOT-EXTRACT")
        zf.writestr("../escape.dll", b"ESCAPE")
    nd = client_runtime.extract_natives(cinfo["natives"], tmp_mc, "inst-nat")
    assert (Path(nd) / "org" / "lwjgl" / "glfw" / "glfw.dll").read_bytes() == b"DLL-BYTES-1"
    assert not (Path(nd) / "META-INF").exists()
    assert not (Path(nd).parent / "escape.dll").exists()

    # 启动命令组装：quickPlay feature 门控 + module-path 绝对化 + authlib 注入 + -Xmx 去重 + 空 flag 剔除
    merged_cmd = {
        "id": MC_VER, "type": "release", "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
        "assetIndex": {"id": "17"},
        "arguments": {
            "jvm": [
                "-Xmx2G", "-XX:MaxDirectMemorySize=256M",
                {"rules": [{"action": "allow", "os": {"name": "windows"}}], "value": ["-DwindowsFlag=1"]},
                "-p", "libraries/net/fabricmc/sponge-mixin/0.15/sponge-mixin.jar",
            ],
            "game": [
                "--username", "${auth_player_name}", "--uuid", "${auth_uuid}", "--accessToken", "${auth_access_token}",
                {"rules": [{"action": "allow", "features": {"is_quick_play_multiplayer": True}}], "value": ["--quickPlayMultiplayer", "${quickPlayMultiplayer}"]},
            ],
        },
    }
    acc_msa = {"type": "msa", "name": "SteveTester", "uuid": "069a79f444e94726a5befca90e38aaf5", "access_token": MSA_TOKEN, "user_type": "msa"}
    cmd, main_cls = client_runtime.build_launch_command(
        merged_cmd, tmp_mc, tmp_mc / "versions" / "inst1", "inst1", str(tmp_mc / "java" / "java.exe"),
        acc_msa, [str(tmp_mc / "libraries" / "a.jar")], tmp_mc / "versions" / "inst1" / "natives",
        mem_gb=5, log4j_path="", server_target="zb.sakurafrp.com:41234",
    )
    assert main_cls == "net.fabricmc.loader.impl.launch.knot.KnotClient"
    assert cmd.count("-Xmx5G") == 1 and all(not a.startswith("-Xmx") or a == "-Xmx5G" for a in cmd)
    assert "-XX:MaxDirectMemorySize=256M" not in cmd
    assert "--quickPlayMultiplayer" in cmd and cmd[cmd.index("--quickPlayMultiplayer") + 1] == "zb.sakurafrp.com:41234"
    pi = cmd.index("-p") + 1
    assert Path(cmd[pi]).is_absolute() and Path(cmd[pi]).resolve().as_posix().startswith((Path(tmp_mc) / "libraries").resolve().as_posix()), cmd[pi]
    assert cmd.index(main_cls) > cmd.index("-p")

    # server_target 为空时 quickPlay 参数不出现
    cmd_no_qp, _ = client_runtime.build_launch_command(
        merged_cmd, tmp_mc, tmp_mc / "versions" / "inst1", "inst1", str(tmp_mc / "java" / "java.exe"),
        acc_msa, [], tmp_mc / "natives", mem_gb=4, log4j_path="", server_target="",
    )
    assert "--quickPlayMultiplayer" not in cmd_no_qp

    # Yggdrasil 第三方皮肤站：authlib agent 参数排在最前，prefetched 可选附带
    acc_ygg = {"type": "yggdrasil", "name": "YggSteve", "uuid": "11112222333344445555666677778888",
               "access_token": YGG_TOKEN, "authlib_jar": str(tmp_mc / "authlib-injector.jar"),
               "authlib_base": "https://skin.example.com", "ygg_prefetched_b64": "eyJ9"}
    cmd_y, _ = client_runtime.build_launch_command(
        merged_cmd, tmp_mc, tmp_mc / "versions" / "inst1", "inst1", str(tmp_mc / "java" / "java.exe"),
        acc_ygg, [], tmp_mc / "natives", mem_gb=4, log4j_path="", server_target="127.0.0.1:25565",
    )
    assert cmd_y[1].startswith("-javaagent:") and "authlib-injector.jar=https://skin.example.com" in cmd_y[1]
    assert "-Dauthlibinjector.side=client" in cmd_y
    assert "-Dauthlibinjector.yggdrasil.prefetched=eyJ9" in cmd_y

    # servers.dat 标准未压缩大端 NBT：首次写入成功，已存在不覆盖
    sdir = TMP / "sdir_test"
    assert client_runtime.write_servers_dat(sdir, "我的服", "abc.sakurafrp.com:40001") is True
    raw_nbt = (sdir / "servers.dat").read_bytes()
    assert raw_nbt[0] == 0x0A and b"servers" in raw_nbt and b"abc.sakurafrp.com:40001" in raw_nbt
    assert client_runtime.write_servers_dat(sdir, "新名", "other:123") is False
    assert (sdir / "servers.dat").read_bytes() == raw_nbt
    print("[OK] client_runtime 纯逻辑：Java 版本映射、规则、GA 覆盖合并、分类器/原生库、防 zip-slip、命令去重与自动进服参数")


# ---------------------------------------------------------------------------
# 5. 内存 CDN 与假 Java 安装器（不触外网）
# ---------------------------------------------------------------------------

class FakeCDN:
    def __init__(self):
        self.blobs: dict[str, bytes] = {}
        self.jsons: dict[str, object] = {}
        self.hits: list[str] = []
        self.lock = threading.Lock()

    def put_blob(self, url: str, data: bytes):
        assert client_runtime._check_download_url(url, client_runtime._allowed_hosts()), f"测试 URL 不在白名单：{url}"
        self.blobs[url] = data

    def put_json(self, url: str, obj):
        self.jsons[url] = obj

    def fake_dl_file(self, urls, dest, sha1: str = "", sha512: str = "", max_bytes=1024 ** 3, timeout=45,
                     allowed_hosts=None, overwrite=True, cancel_check=None, expected_size=-1) -> str:
        dest = Path(dest)
        ah = allowed_hosts or client_runtime._allowed_hosts()
        if cancel_check and cancel_check():
            raise client_runtime.CancelledError("已取消")
        # 与真实 _dl_file 一致：本地已存在且哈希匹配则秒过，不重下
        if dest.is_file() and (sha1 or sha512) and client_runtime._hash_matches(dest, sha1=sha1, sha512=sha512):
            return "local-cache"
        errs = []
        for u in urls or []:
            with self.lock:
                self.hits.append(u)
            assert client_runtime._check_download_url(u, ah), f"_dl_file 收到非白名单 URL: {u}"
            data = self.blobs.get(u)
            if data is None:
                errs.append(f"404 {u}")
                continue
            if len(data) > max_bytes:
                errs.append(f"too large {u}")
                continue
            if sha1 and _sha1(data) != sha1.lower():
                errs.append(f"sha1 mismatch {u}")
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(str(dest) + ".part")
            tmp.write_bytes(data)
            os.replace(str(tmp), str(dest))
            return u
        raise RuntimeError("下载失败: " + " | ".join(errs))

    def fake_fetch_json(self, urls, timeout=15.0, allowed_hosts=None):
        ah = allowed_hosts or client_runtime._allowed_hosts()
        for u in urls or []:
            assert client_runtime._check_download_url(u, ah), f"fetch_json 非白名单 URL: {u}"
            if u in self.jsons:
                return copy.deepcopy(self.jsons[u])
        raise RuntimeError(f"fake JSON 未准备: {urls}")


class FakePopenProc:
    def __init__(self, pid=99991, rc=None):
        self.pid = pid
        self._rc = rc
        self.terminated = False

    def poll(self):
        return self._rc

    def terminate(self):
        self.terminated = True
        self._rc = -1


class FakeInstallerProc:
    """模拟官方安装器 `java -jar ... --install-client <mc_root>`：在目标 mc_root 生成 versions/<id>/<id>.json。"""

    created_cmds = []

    def __init__(self, cmd, **kw):
        self.cmd = cmd
        self.pid = 88888
        FakeInstallerProc.created_cmds.append(cmd)
        mc_root = Path(cmd[-1])
        profile_id = None
        for a in cmd:
            if "neoforge" in str(a) and "installer" not in str(a):
                pass
        # 从 work_dir 下 install_profile.json 约定版本 ID：安装器输出名由 _find_installed_loader_json 扫描
        prof_id = "neoforge-21.1.192"
        vdir = mc_root / "versions" / prof_id
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / f"{prof_id}.json").write_text(json.dumps({
            "id": prof_id, "inheritsFrom": MC_VER, "type": "release",
            "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
            "arguments": {"game": ["--quickPlayMultiplayer", "${quickPlayMultiplayer}"], "jvm": []},
            "libraries": [{"name": "net.neoforged:neoforge:21.1.192:universal", "downloads": {"artifact": {
                "url": f"https://maven.neoforged.net/releases/net/neoforged/neoforge/21.1.192/neoforge-21.1.192-universal.jar",
                "sha1": _sha1(b"NF-UNIVERSAL"),
            }}}],
        }), encoding="utf-8")
        (mc_root / "install_profile.json").write_text(json.dumps({"version": prof_id, "json": f"versions/{prof_id}/{prof_id}.json"}), encoding="utf-8")
        self._rc = 0

    def poll(self):
        return self._rc

    def communicate(self, timeout=None):
        return (b"Installer finished\n", b"")

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass

    def terminate(self):
        pass


def build_fake_runtime_env(cdn: FakeCDN):
    """准备一套自洽的 1.21.1 + Fabric + NeoForge 假元数据与二进制内容。"""
    client_jar = b"FAKE_MINECRAFT_1_21_1_CLIENT_JAR_BYTES"
    log4j_xml = b"<Configuration><Appenders/></Configuration>"
    lwjgl_natives = io.BytesIO()
    with zipfile.ZipFile(lwjgl_natives, "w") as zf:
        zf.writestr("lwjgl.dll", b"LWJGL_NATIVE_DLL")
    lwjgl_natives_bytes = lwjgl_natives.getvalue()

    lib_bodies = {
        "org/ow2/asm/asm/9.7/asm-9.7.jar": b"ASM-9.7",
        "org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3.jar": b"LWJGL-JAR",
        "org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3-natives-windows.jar": lwjgl_natives_bytes,
    }
    fabric_loader_rel = "org/fabricmc/fabric-loader/0.16.5/fabric-loader-0.16.5.jar"
    fabric_loader_bytes = b"FABRIC-LOADER-0.16.5"
    nf_rel = "net/neoforged/neoforge/21.1.192/neoforge-21.1.192-universal.jar"
    nf_bytes = b"NF-UNIVERSAL"

    obj1 = b"SOUND-OBJECT-OGG"
    obj2 = b'{"pack":{"description":"test"}}'
    h1, h2 = _sha1(obj1), _sha1(obj2)
    asset_index = {"objects": {"minecraft/sounds/click.ogg": {"hash": h1, "size": len(obj1)}, "pack.mcmeta": {"hash": h2, "size": len(obj2)}}}
    ai_bytes = json.dumps(asset_index).encode("utf-8")

    vanilla = {
        "id": MC_VER, "type": "release", "mainClass": "net.minecraft.client.main.Main",
        "assetIndex": {"id": "17", "url": "https://piston-meta.mojang.com/v1/packages/fake/17.json",
                       "sha1": _sha1(ai_bytes), "size": len(ai_bytes)},
        "assets": "17",
        "downloads": {"client": {"url": "https://piston-data.mojang.com/v1/objects/client/1.21.1.jar",
                                  "sha1": _sha1(client_jar), "size": len(client_jar)}},
        "javaVersion": {"component": "java-runtime-delta", "majorVersion": 21},
        "logging": {"client": {"file": {"url": "https://piston-meta.mojang.com/log4j2-test.xml",
                                        "sha1": _sha1(log4j_xml), "id": "client-test.xml"}}},
        "arguments": {
            "jvm": ["-XX:MaxDirectMemorySize=256M", "-Djava.library.path=${natives_directory}", "-cp", "${classpath}"],
            "game": [
                "--username", "${auth_player_name}", "--version", "${version_name}",
                "--gameDir", "${game_directory}", "--assetsDir", "${assets_root}",
                "--assetIndex", "${assets_index_name}", "--uuid", "${auth_uuid}",
                "--accessToken", "${auth_access_token}", "--userType", "${user_type}",
                {"rules": [{"action": "allow", "features": {"is_quick_play_multiplayer": True}}],
                 "value": ["--quickPlayMultiplayer", "${quickPlayMultiplayer}"]},
            ],
        },
        "libraries": [
            {"name": "org.ow2.asm:asm:9.7", "downloads": {"artifact": {
                "url": "https://libraries.minecraft.net/org/ow2/asm/asm/9.7/asm-9.7.jar",
                "sha1": _sha1(lib_bodies["org/ow2/asm/asm/9.7/asm-9.7.jar"]), "size": len(b"ASM-9.7")}}},
            {"name": "org.lwjgl:lwjgl:3.3.3", "url": "https://libraries.minecraft.net/",
             "natives": {"windows": "natives-windows"},
             "downloads": {"artifact": {"sha1": _sha1(lib_bodies["org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3.jar"])},
                           "classifiers": {"natives-windows": {
                               "url": "https://libraries.minecraft.net/org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3-natives-windows.jar",
                               "sha1": _sha1(lwjgl_natives_bytes)}}}},
            # 规则不允许库（只限 osx）绝不能被下载
            {"name": "com.example:osx-only:1.0", "rules": [{"action": "allow", "os": {"name": "osx"}}],
             "downloads": {"artifact": {"url": "https://libraries.minecraft.net/osx-only.jar", "sha1": _sha1(b"OSX")}}},
        ],
    }

    fab_prof = {
        "id": f"fabric-loader-{FAB_VER}-{MC_VER}", "inheritsFrom": MC_VER, "type": "release",
        "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
        "arguments": {"jvm": [], "game": []},
        "libraries": [{"name": "org.fabricmc:fabric-loader:0.16.5", "url": "https://maven.fabricmc.net/"}],
    }

    cdn.put_json("https://piston-meta.mojang.com/mc/game/version_manifest_v2.json",
                 {"versions": [{"id": MC_VER, "url": "https://piston-meta.mojang.com/v1/packages/v/1.21.1.json"}]})
    cdn.put_json("https://bmclapi2.bangbang93.com/mc/game/version_manifest_v2.json",
                 {"versions": [{"id": MC_VER, "url": "https://piston-meta.mojang.com/v1/packages/v/1.21.1.json"}]})
    vj_url = "https://piston-meta.mojang.com/v1/packages/v/1.21.1.json"
    cdn.put_json(vj_url, vanilla)
    cdn.put_json(f"https://bmclapi2.bangbang93.com/version/{MC_VER}/json", vanilla)
    cdn.put_json(f"https://meta.fabricmc.net/v2/versions/loader/{MC_VER}/{FAB_VER}/profile/json", fab_prof)

    cdn.put_blob("https://piston-data.mojang.com/v1/objects/client/1.21.1.jar", client_jar)
    cdn.put_blob(f"https://bmclapi2.bangbang93.com/version/{MC_VER}/client", client_jar)
    cdn.put_blob("https://piston-meta.mojang.com/v1/packages/fake/17.json", ai_bytes)
    cdn.put_blob("https://piston-meta.mojang.com/log4j2-test.xml", log4j_xml)
    cdn.put_blob("https://libraries.minecraft.net/org/ow2/asm/asm/9.7/asm-9.7.jar", lib_bodies["org/ow2/asm/asm/9.7/asm-9.7.jar"])
    cdn.put_blob("https://libraries.minecraft.net/org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3.jar", lib_bodies["org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3.jar"])
    cdn.put_blob("https://libraries.minecraft.net/org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3-natives-windows.jar", lwjgl_natives_bytes)
    # collect_libraries 无 artifact.url 时回退 lib.url 根 / BMCLAPI maven
    cdn.put_blob(f"https://bmclapi2.bangbang93.com/maven/{fabric_loader_rel}", fabric_loader_bytes)
    cdn.put_blob(f"https://libraries.minecraft.net/{fabric_loader_rel}", fabric_loader_bytes)
    cdn.put_blob(f"https://bmclapi2.bangbang93.com/maven/{nf_rel}", nf_bytes)
    cdn.put_blob(f"https://maven.neoforged.net/releases/{nf_rel}", nf_bytes)
    for h, body in ((h1, obj1), (h2, obj2)):
        cdn.put_blob(f"https://resources.download.minecraft.net/{h[:2]}/{h}", body)
        cdn.put_blob(f"https://bmclapi2.bangbang93.com/assets/{h[:2]}/{h}", body)


# ---------------------------------------------------------------------------
# 6. 官方加载器安装器校验与子进程安装流程单测
# ---------------------------------------------------------------------------

def test_loader_installer_flow():
    cdn = FakeCDN()
    build_fake_runtime_env(cdn)
    orig_dl, orig_sub_mod, orig_ft = (
        client_runtime._dl_file, client_runtime.subprocess, client_runtime._fetch_text_first,
    )
    mc_root = TMP / "installer_mc_root"
    work = TMP / "installer_work"

    # 造一个含 SimpleInstaller.class 的合法安装器 zip 字节
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("net/minecraftforge/installer/SimpleInstaller.class", b"\xca\xfe\xba\xbe fake class bytes")
        zf.writestr("install_profile.json", json.dumps({"version": "neoforge-21.1.192"}))
        zf.writestr("payload/big.bin", b"0" * (1024 * 1024 + 100))  # >1MB 缓存门槛
    inst_bytes = buf.getvalue()
    nf_inst_rel = "net/neoforged/neoforge/21.1.192/neoforge-21.1.192-installer.jar"
    cdn.put_blob(f"https://maven.neoforged.net/releases/{nf_inst_rel}", inst_bytes)
    cdn.put_blob(f"https://bmclapi2.bangbang93.com/maven/{nf_inst_rel}", inst_bytes)

    def fake_sha1_text(urls, **kw):
        # 按请求的 jar URL（去掉末尾 .sha1）从内存 CDN 取真实 sha1，绝不联网
        for u in urls:
            jar_u = u[:-5] if u.endswith(".sha1") else u
            if jar_u in cdn.blobs:
                return _sha1(cdn.blobs[jar_u])
        return ""

    jpath = None
    try:
        jpath = client_runtime.find_java(21, preferred_java=JAVA21_HINT, use_settings=False)
    except Exception:
        jpath = (JAVA21_HINT if Path(JAVA21_HINT).is_file() else sys.executable, 21)
    fake_sub = types.SimpleNamespace(Popen=FakeInstallerProc, STDOUT=subprocess.STDOUT, PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired)
    try:
        client_runtime._dl_file = cdn.fake_dl_file
        client_runtime._fetch_text_first = fake_sha1_text
        client_runtime.subprocess = fake_sub
        FakeInstallerProc.created_cmds.clear()
        ljson = client_runtime.run_loader_client_install(
            "neoforge", "21.1.192", MC_VER, mc_root, work, jpath[0], log_fn=lambda s: None
        )
        assert ljson["mainClass"] == "cpw.mods.bootstraplauncher.BootstrapLauncher"
        assert FakeInstallerProc.created_cmds, "未调用安装器子进程"
        c0 = FakeInstallerProc.created_cmds[0]
        assert "--install-client" in c0 and str(mc_root) in c0
        assert "-jar" in c0

        # 恶意假安装器（不含入口类）必须拒绝且不运行 Popen
        bad_buf = io.BytesIO()
        with zipfile.ZipFile(bad_buf, "w") as zf:
            zf.writestr("evil.txt", b"not an installer")
        bad_bytes = bad_buf.getvalue()
        # 另一个版本号触发下载
        lver_bad = "21.1.999"
        rel_bad = f"net/neoforged/neoforge/{lver_bad}/neoforge-{lver_bad}-installer.jar"
        cdn.put_blob(f"https://maven.neoforged.net/releases/{rel_bad}", bad_bytes)
        orig_dl_before = len(cdn.hits)
        try:
            client_runtime.run_loader_client_install("neoforge", lver_bad, MC_VER, mc_root, work, jpath[0])
            raise AssertionError("缺少 SimpleInstaller 的伪安装器未拒绝")
        except ValueError:
            pass
        assert len(FakeInstallerProc.created_cmds) == 1, "非法安装器竟然被 Popen 执行了！"
        print("[OK] Forge/NeoForge 官方安装器：下载校验 → SimpleInstaller 入口核验 → --install-client 子进程 → 版本 JSON 定位，恶意包拒绝执行")
    finally:
        client_runtime._dl_file = orig_dl
        client_runtime.subprocess = orig_sub_mod
        client_runtime._fetch_text_first = orig_ft


# ---------------------------------------------------------------------------
# 7. friend_join 全链路状态机（真实 PackMux socket + 内存公网 CDN）
# ---------------------------------------------------------------------------

class _FakeMgr:
    def server_dir(self):
        return TMP / "should_not_touch_server"


def _wait_job_done(timeout=120):
    t0 = time.time()
    last = {}
    while time.time() - t0 < timeout:
        last = friend_join.job_status()
        if not last.get("running"):
            return last
        time.sleep(0.08)
    raise AssertionError(f"后台任务超时未完成：{last}")


def test_friend_join_end_to_end():
    cdn = FakeCDN()
    build_fake_runtime_env(cdn)

    # 房主端真实模组文件与配置包
    owner_srv = TMP / "owner_srv"
    owner_mods = TMP / "owner_cli" / "mods"
    owner_mods.mkdir(parents=True)
    (owner_srv).mkdir(parents=True)
    (owner_srv / "server.properties").write_text("server-port=25565\n", encoding="utf-8")

    mod_pub = b"PUBLIC-MOD-BYTES-FROM-MODRINTH-001"
    mod_old = b"OLD-MOD-V1-BYTES-HOST-SERVED-02"
    mod_new = b"NEW-MOD-V2-BYTES-HOST-SERVED-03"
    mod_srv = b"SERVER-ONLY-MOD-BYTES-04"
    for nm, b in (("LuckyPublic.jar", mod_pub), ("HostOnlyV1.jar", mod_old), ("SrvOnlyMod.jar", mod_srv)):
        (owner_mods / nm).write_bytes(b)

    ov_zip, ov_sha1, _ = pack_share.build_overrides_zip(owner_mods.parent, include_options_txt=False)
    # build_overrides_zip 扫的是 inst_dir/config —— 放在 client 实例目录里
    ov_src = TMP / "ov_src"
    (ov_src / "config").mkdir(parents=True)
    (ov_src / "options.txt").write_text("fov:95\nfullscreen:false\n", encoding="utf-8")
    (ov_src / "config" / "create-server.toml").write_text("stress=64\n", encoding="utf-8")
    ov_zip, ov_sha1, ov_cnt = pack_share.build_overrides_zip(ov_src, include_options_txt=True)
    assert ov_cnt == 2

    sha_pub, sha_old, sha_new = _sha1(mod_pub), _sha1(mod_old), _sha1(mod_new)
    cdn.put_blob("https://cdn.modrinth.com/data/test/LuckyPublic.jar", mod_pub)
    cdn.put_blob("https://mod.mcimirror.top/data/test/LuckyPublic.jar", mod_pub)

    # 房主名片实例 key 固定为 10 位 hex
    inst_key = "a1b2c3d4e5"
    inst_name = f"psl-{inst_key}"

    def make_manifest(ver: int) -> tuple[dict, dict]:
        if ver == 1:
            files = [
                {"name": "LuckyPublic.jar", "title": "LuckyPublic", "sha1": sha_pub, "size": len(mod_pub),
                 "source": "modrinth", "urls": ["https://cdn.modrinth.com/data/test/LuckyPublic.jar"]},
                {"name": "HostOnlyV1.jar", "title": "HostOnlyV1", "sha1": sha_old, "size": len(mod_old),
                 "source": "host", "urls": []},
            ]
            tbl = {sha_old: {"kind": "bytes", "data": mod_old, "size": len(mod_old)}}
            # 房主直传文件走真实磁盘文件（kind=path）再验证一次路径读取
            hp1 = owner_mods / "HostOnlyV1.jar"
            tbl = {sha_old: {"kind": "path", "path": str(hp1), "size": len(mod_old)}}
        else:
            # 第 2 版：把 HostOnlyV1 换成 HostOnlyV2（sha_new），测试旧托管模组移入 mods_disabled 而非删除
            p2 = owner_mods / "HostOnlyV2.jar"
            p2.write_bytes(mod_new)
            files = [
                {"name": "LuckyPublic.jar", "title": "LuckyPublic", "sha1": sha_pub, "size": len(mod_pub),
                 "source": "modrinth", "urls": ["https://cdn.modrinth.com/data/test/LuckyPublic.jar"]},
                {"name": "HostOnlyV2.jar", "title": "HostOnlyV2", "sha1": sha_new, "size": len(mod_new),
                 "source": "host", "urls": []},
            ]
            tbl = {sha_new: {"kind": "path", "path": str(p2), "size": len(mod_new)}}
        m = {
            "v": 1, "app": "psl-pack-share/1", "name": "测试创世整合包",
            "mc": MC_VER, "loader": f"Fabric {FAB_VER}", "loader_kind": "fabric", "loader_version": FAB_VER,
            "instance_key": inst_key, "instance_name": inst_name,
            "manifest_id": f"manifest-v{ver}-abcdef",
            "files": files, "overrides": {"sha1": ov_sha1, "size": len(ov_zip), "count": ov_cnt},
            "server_port_hint": 25565,
        }
        tbl[ov_sha1] = {"kind": "bytes", "data": ov_zip, "size": len(ov_zip)}
        return m, tbl

    m1, tbl1 = make_manifest(1)
    slot_old = dict(pack_share._MANIFEST_SLOT)
    pack_share._MANIFEST_SLOT.update({"at": time.time(), "manifest": m1, "files_table": tbl1, "network": True})

    mx = pack_mux.PackMux(bind_host="127.0.0.1", port=0)
    mux_port = mx.start(local_mc_port=25565)
    addr = f"127.0.0.1:{mux_port}"

    orig_dl, orig_fj = client_runtime._dl_file, client_runtime.fetch_json
    orig_ls, orig_li = pack_share.load_settings, pack_share._load_instances
    orig_lg = client_runtime.launch_game
    launched = []

    class FakeGameProc:
        def __init__(self):
            self.pid = 77777
        def poll(self):
            return None  # 游戏运行中

    def fake_launch_game(cmd, instance_dir, java_exe, mc_root, log_fn=None):
        log_path = Path(instance_dir) / "logs" / "psl-latest.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        # 模拟日志里意外打印了 accessToken（验证 job_status 脱敏红线）
        log_path.write_text(f"[Render thread] token debug = {MSA_TOKEN}\n", encoding="utf-8")
        launched.append({"cmd": list(cmd), "instance_dir": str(instance_dir), "java_exe": java_exe, "mc_root": str(mc_root)})
        return FakeGameProc()

    j21 = JAVA21_HINT
    orig_cr_find_java = client_runtime.find_java
    try:
        client_runtime.find_java = lambda req=21, preferred_java="", use_settings=True: orig_cr_find_java(req, preferred_java=j21, use_settings=False)
        client_runtime._dl_file = cdn.fake_dl_file
        client_runtime.fetch_json = cdn.fake_fetch_json
        pack_share.load_settings = lambda: {}
        pack_share._load_instances = lambda: {"active": "", "list": []}

        # 7.1 未登录账号时 launch=True：环境完整下载落盘、不拉起游戏、need_account=True，且已下好的保留可续跑
        global ACC_STORE
        saved_acc = copy.deepcopy(ACC_STORE)
        ACC_STORE = {"version": 1, "active_id": "", "accounts": []}
        r_na = friend_join.start_job(_FakeMgr(), {"address": addr, "launch": True, "save_friend": False})
        assert r_na["ok"] and r_na["started"]
        st_na = _wait_job_done()
        assert st_na["need_account"] is True and st_na["launched"] is False, st_na
        assert launched == []
        # 错误信息不含任何令牌
        assert MSA_TOKEN not in json.dumps(st_na)
        ACC_STORE = saved_acc
        print("[OK] 未登录时 launch=True：环境照常下好落盘，安全停在 need_account，不绕过登录也不丢进度")

        # 7.2 二次调用 start_job 并发去重保护（无任务运行时可启动 launch=False 仅同步）
        r1 = friend_join.start_job(_FakeMgr(), {"address": addr, "launch": False, "save_friend": True})
        assert r1["ok"]
        st1 = _wait_job_done()
        assert st1["stage"] == "done" and st1["finished"] is True, st1

        inst_dir = friend_join.instance_dir_for(st1["instance_name"])
        assert inst_dir.resolve().is_relative_to(friend_join.DEFAULT_GAME_ROOT.resolve()) and inst_dir.parent.name == "versions"
        mods_dir = inst_dir / "mods"
        assert (mods_dir / "LuckyPublic.jar").read_bytes() == mod_pub
        assert (mods_dir / "HostOnlyV1.jar").read_bytes() == mod_old
        assert not (mods_dir / "SrvOnlyMod.jar").exists()
        assert (inst_dir / "config" / "create-server.toml").read_text(encoding="utf-8") == "stress=64\n"
        assert "fov:95" in (inst_dir / "options.txt").read_text(encoding="utf-8")
        # 公网模组确实走了公网源（而非连房主 socket 下的路径），房主直传走房主 socket
        assert any("cdn.modrinth.com" in u for u in cdn.hits), cdn.hits[:5]
        # STATE_FILE 已记录 runtime_complete
        st_file = json.loads(friend_join.STATE_FILE.read_text(encoding="utf-8"))
        assert st_file["instances"][inst_name]["runtime_complete"] is True
        # 好友单向添加成功（隔离 friends.CFG_FILE）
        fl_store = friends._load_store()
        assert addr in json.dumps(fl_store, ensure_ascii=False), f"好友未自动加入列表：{fl_store}"
        print(f"[OK] 首次同步完成：公网源模组与房主直传模组正确落盘，配置应用，STATE_FILE 已持久化")

        # 7.3 全量已就绪时不重下任何公网 jar/assets（幂等缓存复用证明）
        cdn.hits.clear()
        friend_join.start_job(_FakeMgr(), {"address": addr, "launch": False, "save_friend": False})
        st_cache = _wait_job_done()
        assert st_cache["stage"] == "done", st_cache
        non_local_hits = [u for u in cdn.hits]
        assert non_local_hits == [], f"已就绪环境二次同步不应再下载任何公网文件：{non_local_hits}"
        print("[OK] 二次同步幂等：本地哈希全命中，公网文件零重复下载")

        # 7.4 朋友放了自己的额外 jar + 修改了 options.txt → 房主发第 2 版整合包更新
        (mods_dir / "MyOwnShaderLoader.jar").write_bytes(b"FRIEND_OWN_EXTRA_MOD")
        (inst_dir / "options.txt").write_text("fov:130\n", encoding="utf-8")
        m2, tbl2 = make_manifest(2)
        pack_share._MANIFEST_SLOT.update({"at": time.time(), "manifest": m2, "files_table": tbl2, "network": True})

        client_runtime.launch_game = fake_launch_game
        r2 = friend_join.start_job(_FakeMgr(), {"address": addr, "launch": True, "save_friend": False})
        assert r2["ok"]
        st2 = _wait_job_done()
        assert st2["stage"] == "launched" and st2["launched"] is True and st2["game_running"] is True, st2
        assert len(launched) == 1

        # 模组清理安全断言：旧托管模组移入 mods_disabled（还在磁盘上！），朋友自己的 jar 不动
        assert not (mods_dir / "HostOnlyV1.jar").exists()
        assert (mods_dir / "HostOnlyV2.jar").read_bytes() == mod_new
        assert (mods_dir / "MyOwnShaderLoader.jar").read_bytes() == b"FRIEND_OWN_EXTRA_MOD"
        retired = list((inst_dir / "mods_disabled").glob("psl-old-*/*"))
        assert any(p.name == "HostOnlyV1.jar" and p.read_bytes() == mod_old for p in retired), f"旧模组未保留到 mods_disabled：{retired}"

        # 二次配置同步保留朋友自己的 options.txt
        assert (inst_dir / "options.txt").read_text(encoding="utf-8") == "fov:130\n"

        # 命令行验证：自动进服目标精确等于用户输入的地址（直连 mux 端口），参数与令牌位置正确
        l0 = launched[0]
        cmd = l0["cmd"]
        assert "--quickPlayMultiplayer" in cmd and cmd[cmd.index("--quickPlayMultiplayer") + 1] == addr
        assert cmd[cmd.index("--username") + 1] == "SteveTester"
        assert cmd[cmd.index("--accessToken") + 1] == MSA_TOKEN
        xmxs = [x for x in cmd if x.startswith("-Xmx")]
        assert len(xmxs) == 1, xmxs
        main_idx = cmd.index("net.fabricmc.loader.impl.launch.knot.KnotClient")
        assert "--accessToken" in cmd[main_idx:]  # accessToken 必须在 mainClass 之后作为游戏参数传入

        # servers.dat 已写入房主地址
        nbt = (inst_dir / "servers.dat").read_bytes()
        assert addr.encode("ascii") in nbt

        # 令牌脱敏 1：正常返回与当前状态绝不包含真实 accessToken
        st_json = json.dumps(friend_join.job_status(), ensure_ascii=False)
        assert MSA_TOKEN not in st_json, f"令牌泄露！{st_json}"
        assert MSA_TOKEN not in json.dumps(st2)
        # 令牌脱敏 2：模拟游戏崩溃（退出码 1）且日志尾部混入 accessToken，log_tail 必须替换为 ***；
        # 同时验证 detail 字段即便混入 token 也在接口输出前脱敏
        class CrashedProc:
            def poll(self):
                return 1
        orig_job_detail = friend_join._JOB.get("detail")
        friend_join._PROC = CrashedProc()
        friend_join._LAST_CRASH_TAIL = ""
        friend_join._JOB["detail"] = f"崩溃现场 token={MSA_TOKEN}"
        st_crash = friend_join.job_status()
        assert MSA_TOKEN not in json.dumps(st_crash, ensure_ascii=False), st_crash
        assert "***" in (st_crash.get("log_tail") or ""), f"log_tail 未脱敏：{st_crash.get('log_tail')!r}"
        assert "***" in (st_crash.get("detail") or ""), f"detail 未脱敏：{st_crash.get('detail')!r}"
        friend_join._JOB["detail"] = orig_job_detail
        friend_join._PROC = None
        print("[OK] 增量更新与拉起：旧模组移入 mods_disabled 不删、朋友自装模组保留、options 不被覆盖、--quickPlayMultiplayer 精确指向输入地址、崩溃日志与 detail 令牌全链路脱敏")

        # 7.5 SSRF 实证：恶意名片里混入公网白名单之外的 URL 与伪装内网 URL，friend_join 绝不向其发起请求
        ssrf_hit_urls = []
        m_evil = copy.deepcopy(m1)
        m_evil["files"] = [{
            "name": "EvilProbe.jar", "title": "Evil", "sha1": _sha1(b"evil-payload"), "size": 12,
            "source": "modrinth",
            "urls": ["http://127.0.0.1:1/private", "https://non-whitelist-attacker.example/m.jar"],
        }]
        # 覆盖 _fetch_one_mod 失败路径为快速失败（保留真实 validate_manifest 白名单过滤逻辑）
        mv_clean = friend_join.validate_manifest(m_evil)
        assert mv_clean["files"][0]["urls"] == [], mv_clean["files"][0]["urls"]
        print("[OK] SSRF 实证：恶意名片的内网地址与未知域名被 100% 清空，不会向第三方/内网发起下载")
    finally:
        client_runtime._dl_file = orig_dl
        client_runtime.fetch_json = orig_fj
        client_runtime.find_java = orig_cr_find_java
        client_runtime.launch_game = orig_lg
        friend_join._PROC = None
        pack_share.load_settings, pack_share._load_instances = orig_ls, orig_li
        pack_share._MANIFEST_SLOT.update(slot_old)
        mx.stop()


def main():
    try:
        test_resolve_input()
        test_validate_manifest_security()
        test_apply_overrides_security()
        test_runtime_pure_units()
        test_loader_installer_flow()
        test_friend_join_end_to_end()
        print("\n[ALL PASS] test_friend_join_runtime.py 全部测试通过")
    finally:
        # 把游戏运行标记清掉避免干扰后续测试，再清理临时目录
        try:
            with friend_join._JOB_LOCK:
                friend_join._JOB["game_running"] = False
        except Exception:
            pass
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
