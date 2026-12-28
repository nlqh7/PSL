# -*- coding: utf-8 -*-
"""PCL 源码深挖第四期专项测试：游戏参数去重/进服参数、OptiFine Tweak 与 classpath、FreeType 安全补丁、多级继承、镜像预拉取。

运行方式：python tests/test_pcl_ports4.py
隔离红线：
- 导入 server 前重定向 LOCALAPPDATA / APPDATA 到临时目录；状态/缓存文件指向临时目录；
- 全部下载、安装器子进程与外部 JSON 请求均用函数级内存桩替换，不发外网请求、不启动真实 Java、不碰真实服。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import zipfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="psl_pcl_ports4_test_"))
os.environ["LOCALAPPDATA"] = str(TMP / "LocalAppData")
os.environ["APPDATA"] = str(TMP / "AppDataRoaming")

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from server import client_runtime, crash_diag, friend_join, pack_share  # noqa: E402

pack_share.CACHE_FILE = TMP / "cache" / "mod_hash_cache.json"
friend_join.STATE_FILE = TMP / "data" / "friend_instances.json"
friend_join.DEFAULT_GAME_ROOT = TMP / "PSLClient"


def _sha1(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


def _write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. 引号切分（SplitJavaArguments）与按键去重（DeduplicateJavaArguments）
# ---------------------------------------------------------------------------

def test_split_java_arguments_quotes_and_escapes():
    t1 = client_runtime.split_java_arguments("--tweakClass A.Tweaker --tweakClass B.Tweaker")
    assert t1 == ["--tweakClass", "A.Tweaker", "--tweakClass", "B.Tweaker"], t1

    # 带空格路径、属性内引号、换行折叠、多余空格不产生空 token
    raw = '  --path   "C:\\Games\\My Pack\\natives" -Ddemo="v x"\n--user "Steve Player"  '
    t2 = client_runtime.split_java_arguments(raw)
    assert t2 == ["--path", r"C:\Games\My Pack\natives", '-Ddemo=v x', "--user", "Steve Player"], t2

    # 转义双引号 \" 成为字面双引号且保留在同一 token 中
    t3 = client_runtime.split_java_arguments('--msg "say \\"hi\\" now" --end ok')
    assert t3 == ["--msg", 'say "hi" now', "--end", "ok"], t3

    # 显式空引号产生空 token（交由调用方做空值清理），未闭合引号也能收尾不崩
    t4 = client_runtime.split_java_arguments('--a ""  --b "unclosed value')
    assert t4 == ["--a", "", "--b", "unclosed value"], t4
    assert client_runtime.split_java_arguments("") == []
    assert client_runtime.split_java_arguments("   \r\n  ") == []
    print("[OK] SplitJavaArguments 引号切分 / 路径反斜杠 / 转义引号 / 换行合并")


def test_dedup_java_arguments_rules():
    # 重复 --width / --uuid 新值覆盖旧值（否则 MC 启动参数解析双双失效）
    d1 = client_runtime.deduplicate_java_arguments(
        ["--width", "800", "--uuid", "u-old", "--width", "1280", "--uuid", "u-new"], is_jvm_args=False
    )
    assert d1 == ["--width", "1280", "--uuid", "u-new"], d1

    # --tweakClass 多值并存，但完全相同的一对只留一次
    d2 = client_runtime.deduplicate_java_arguments(
        ["--tweakClass", "T.A", "--tweakClass", "T.B", "--tweakClass", "T.A"], is_jvm_args=False
    )
    assert d2 == ["--tweakClass", "T.A", "--tweakClass", "T.B"], d2

    # 负数 -50 是值不是新 flag（PCL VB Val(...) <> 0 判定）
    d3 = client_runtime.deduplicate_java_arguments(["-xPos", "-50", "-xPos", "-80"], is_jvm_args=False)
    assert d3 == ["-xPos", "-80"], d3
    assert client_runtime._is_next_flag_token("-50") is False
    assert client_runtime._is_next_flag_token("--width") is True

    # 布尔 flag + 键值对混排：相同 key 覆盖值、孤立非 - token 去重（与 PCL 偶数位 key 槽步进一致）
    d4 = client_runtime.deduplicate_java_arguments(
        ["--fullscreen", "--width", "800", "--width", "1280", "solo", "solo"], is_jvm_args=False
    )
    assert d4 == ["--fullscreen", "--width", "1280", "solo"], d4

    # JVM：键值对仅去掉完全相同的一对；不同值的 -Dk=... 单 flag 与 --arg val 遵循 PCL 原规则
    j1 = client_runtime._dedup_jvm_tokens([
        "-XX:MaxDirectMemorySize=256M", "-XX:+UseG1GC", "-XX:+UseG1GC",
        "-Dfoo=1", "-Dfoo=2", "-XX:MaxDirectMemorySize", "256M",
    ])
    flat_j = [x for grp in j1 for x in grp]
    assert "-XX:MaxDirectMemorySize=256M" not in flat_j and "MaxDirectMemorySize" not in flat_j, flat_j
    assert flat_j.count("-XX:+UseG1GC") == 1 and "-Dfoo=1" in flat_j and "-Dfoo=2" in flat_j, flat_j
    print("[OK] DeduplicateJavaArguments 覆盖/多 tweakClass/负数参数/JVM 256M 剔除")


# ---------------------------------------------------------------------------
# 2. merge_version_json：混合格式、库版本比较、不丢旧参数
# ---------------------------------------------------------------------------

def test_merge_version_json_mixed_and_libraries():
    van = {
        "id": "1.12.2", "mainClass": "net.minecraft.client.main.Main", "type": "release",
        "releaseTime": "2017-09-18T09:39:58+00:00",
        "minecraftArguments": "--username ${auth_player_name} --tweakClass old.ATweaker --tweakClass second.LegacyTweaker",
        "libraries": [{"name": "org.ow2.asm:asm:9.6"}, {"name": "com.google.guava:guava:21.0"}],
    }
    mid = {
        "id": "mid-layer", "inheritsFrom": "1.12.2", "releaseTime": "2018-01-01T00:00:00Z",
        "libraries": [{"name": "org.ow2.asm:asm:9.10"}],  # 9.10 数值上高于 9.6 也高于 9.7
        "minecraftArguments": "--midOnly yes",
    }
    loader = {
        "id": "top-loader", "inheritsFrom": "mid-layer",
        "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
        "minecraftArguments": "--loaderOnly hi --username legacyName",
        "arguments": {"jvm": ["-Dloader.jvm=1"], "game": ["--username", "${auth_player_name}", "--loaderModern", "1"]},
        "libraries": [{"name": "org.ow2.asm:asm:9.7"}],  # 9.7 < 9.10，不能把更高版本降级
    }
    merged = client_runtime.merge_version_json(van, loader, "psl-testinst", extra_parents=[mid])
    assert merged["id"] == "psl-testinst" and "inheritsFrom" not in merged and "jar" not in merged
    assert "minecraftArguments" not in merged
    assert merged["mainClass"] == "cpw.mods.bootstraplauncher.BootstrapLauncher"
    lib_names = [l["name"] for l in merged["libraries"]]
    assert "org.ow2.asm:asm:9.10" in lib_names and "org.ow2.asm:asm:9.6" not in lib_names and "org.ow2.asm:asm:9.7" not in lib_names, lib_names
    assert "com.google.guava:guava:21.0" in lib_names
    assert "-Dloader.jvm=1" in merged["arguments"]["jvm"]

    # 混合 legacy + modern 后 build_launch_command：--username 只剩一次且取现代值，所有 tweakClass 不丢值、不孤儿
    cmd, _ = client_runtime.build_launch_command(
        merged, TMP / "mc_mix", TMP / "inst_mix", "psl-testinst",
        str(TMP / "java" / "java.exe"),
        {"type": "msa", "name": "Steve", "uuid": "0" * 32, "access_token": "tok"},
        [], str(TMP / "natives"), mem_gb=4, server_target="",
    )
    gi = cmd.index("cpw.mods.bootstraplauncher.BootstrapLauncher") + 1
    game_args = cmd[gi:]
    assert game_args.count("--username") == 1, game_args
    assert game_args[game_args.index("--username") + 1] == "Steve", game_args
    tweaks = [game_args[i + 1] for i in range(len(game_args) - 1) if game_args[i] == "--tweakClass"]
    assert tweaks == ["old.ATweaker", "second.LegacyTweaker"], tweaks
    assert game_args.count("--tweakClass") == 2, game_args
    assert "--midOnly" in game_args and game_args[game_args.index("--midOnly") + 1] == "yes"
    assert "--loaderOnly" in game_args and "--loaderModern" in game_args
    print("[OK] merge_version_json 旧/新参数混合格式不丢参 + 库版本数值比较（9.10 > 9.7 > 9.6）")


# ---------------------------------------------------------------------------
# 3. OptiFine TweakClass 与 OptiFine classpath 置倒数第二位
# ---------------------------------------------------------------------------

def test_optifine_tweak_and_classpath_position():
    opti_lib = {
        "name": "optifine:OptiFine:1.20.1_HD_U_I6", "url": "https://maven.minecraftforge.net/",
    }
    forge_lib = {"name": "net.minecraftforge:forge:1.20.1-47.2.0", "url": "https://maven.minecraftforge.net/"}
    other_lib = {"name": "org.ow2.asm:asm:9.7", "url": "https://libraries.minecraft.net/"}
    mj = {
        "id": "psl-opti", "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
        # OptiFine 故意放在 libraries 最前：PSL 应把它移到 classpath 最后一位（核心 client.jar 之前）
        "libraries": [opti_lib, forge_lib, other_lib],
        "arguments": {
            "jvm": ["-cp", "${classpath}"],
            "game": [
                "--username", "${auth_player_name}",
                "--tweakClass", "cpw.mods.fml.common.FMLTweaker",
                "--tweakClass", "optifine.OptiFineTweaker",
                "--tweakClass", "optifine.OptiFineForgeTweaker",
            ],
        },
    }
    orig_game_copy = json.loads(json.dumps(mj["arguments"]["game"]))
    mc_r = TMP / "mc_opti"
    inst_d = TMP / "inst_opti"
    cinfo = client_runtime.collect_libraries(mj, mc_r)
    cp_names = [Path(p).name for p in cinfo["classpath"]]
    assert cp_names[0].startswith("forge-") and cp_names[-1].startswith("OptiFine-"), cp_names

    cmd, _ = client_runtime.build_launch_command(
        mj, mc_r, inst_d, "psl-opti", str(TMP / "java" / "java.exe"),
        {"type": "msa", "name": "Steve", "uuid": "0" * 32, "access_token": "tok"},
        cinfo["classpath"], str(inst_d / "natives"), mem_gb=4, server_target="",
    )
    # 输入字典未被就地修改
    assert mj["arguments"]["game"] == orig_game_copy, "OptiFine Tweak 修正不得篡改调用方字典"
    mi = cmd.index("cpw.mods.bootstraplauncher.BootstrapLauncher")
    ga = cmd[mi + 1:]
    assert "optifine.OptiFineTweaker" not in ga, ga
    assert ga.count("optifine.OptiFineForgeTweaker") == 1, ga
    tws = [ga[i + 1] for i in range(len(ga) - 1) if ga[i] == "--tweakClass"]
    assert tws == ["cpw.mods.fml.common.FMLTweaker", "optifine.OptiFineForgeTweaker"], tws

    # classpath 在 -cp 后的字符串里：OptiFine 倒数第二，实例 jar 最后
    cpi = cmd.index("-cp") + 1
    segs = cmd[cpi].split(os.pathsep)
    assert Path(segs[-2]).name.startswith("OptiFine-") and Path(segs[-1]).name == "psl-opti.jar", segs[-3:]

    # LiteLoader + OptiFine（legacy minecraftArguments 字符串内两个 tweakClass）
    mj_ll = {
        "id": "1.12.2", "mainClass": "net.minecraft.launchwrapper.Launch",
        "libraries": [{"name": "com.mumfrey:liteloader:1.12.2-1.12.2-SNAPSHOT", "url": "https://libraries.minecraft.net/"},
                      opti_lib],
        "minecraftArguments": "--tweakClass optifine.OptiFineTweaker --tweakClass com.mumfrey.liteloader.launch.LiteLoaderTweaker --username ${auth_player_name}",
    }
    cmd_ll, _ = client_runtime.build_launch_command(
        mj_ll, mc_r, inst_d, "psl-ll", str(TMP / "java" / "java.exe"),
        {"type": "msa", "name": "Steve", "uuid": "0" * 32, "access_token": "tok"},
        cinfo["classpath"], str(inst_d / "natives"), mem_gb=4, server_target="",
    )
    lli = cmd_ll.index("net.minecraft.launchwrapper.Launch") + 1
    lga = cmd_ll[lli:]
    tws_ll = [lga[i + 1] for i in range(len(lga) - 1) if lga[i] == "--tweakClass"]
    assert "optifine.OptiFineTweaker" not in tws_ll and "optifine.OptiFineForgeTweaker" in tws_ll, tws_ll
    assert "com.mumfrey.liteloader.launch.LiteLoaderTweaker" in tws_ll
    assert tws_ll.index("optifine.OptiFineForgeTweaker") > tws_ll.index("com.mumfrey.liteloader.launch.LiteLoaderTweaker"), tws_ll

    # 纯 Forge 无 OptiFine：不追加 ForgeTweaker
    mj_pure = {
        "id": "1.20.1", "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher", "libraries": [forge_lib],
        "arguments": {"game": ["--tweakClass", "cpw.mods.fml.common.FMLTweaker"]},
    }
    cmd_p, _ = client_runtime.build_launch_command(
        mj_pure, mc_r, inst_d, "psl-pure", str(TMP / "java" / "java.exe"),
        {"type": "msa", "name": "Steve", "uuid": "0" * 32, "access_token": "tok"},
        [], str(inst_d / "natives"), mem_gb=4, server_target="",
    )
    assert "optifine.OptiFineForgeTweaker" not in cmd_p
    print("[OK] OptiFine TweakClass 修正（去重、置末尾、LiteLoader 兼容、不改字典）与 classpath 倒数第二")


# ---------------------------------------------------------------------------
# 4. user_type / primary_jar / Secret JVM 参数与老版自动进服
# ---------------------------------------------------------------------------

def test_placeholders_secret_jvm_and_autojoin():
    mc_r = TMP / "mc_join"
    inst_d = TMP / "inst_join_1165"
    acc_ygg = {
        "type": "yggdrasil", "name": "YggPlayer", "uuid": "a" * 32, "access_token": "yggtok",
        "user_type": "mojang", "authlib_jar": str(TMP / "authlib-injector.jar"), "authlib_base": "https://skin.example.com",
    }

    # 1.16.5：releaseTime 早于 2023-04-04，必须走 --server host --port port 而不是只给 QuickPlay
    mj_1165 = {
        "id": "1.16.5", "releaseTime": "2021-05-14T19:59:11+00:00", "mainClass": "net.minecraft.client.main.Main",
        "libraries": [],
        "arguments": {
            "jvm": ["-Djava.library.path=${natives_directory}", "-cp", "${classpath}"],
            "game": ["--username", "${auth_player_name}", "--userType", "${user_type}", "--primaryJar", "${primary_jar}",
                     {"rules": [{"action": "allow", "features": {"is_quick_play_multiplayer": True}}],
                      "value": ["--quickPlayMultiplayer", "${quickPlayMultiplayer}"]}],
        },
    }
    cmd16, _ = client_runtime.build_launch_command(
        mj_1165, mc_r, inst_d, "psl-1165", str(mc_r / "java" / "java.exe"),
        acc_ygg, [], str(inst_d / "natives"), mem_gb=4, server_target="zb.sakurafrp.com:41234",
    )
    # Yggdrasil authlib 必须仍是 cmd[1]
    assert cmd16[1].startswith("-javaagent:") and "authlib-injector.jar=https://skin.example.com" in cmd16[1], cmd16[1]
    assert "--server" in cmd16 and cmd16[cmd16.index("--server") + 1] == "zb.sakurafrp.com", cmd16
    assert "--port" in cmd16 and cmd16[cmd16.index("--port") + 1] == "41234", cmd16
    assert "--quickPlayMultiplayer" not in cmd16, cmd16
    # ${user_type} 恒为 msa（即使 account 里带了 mojang 或第三方）
    assert cmd16[cmd16.index("--userType") + 1] == "msa", cmd16
    # ${primary_jar} 被替换为非空真实路径而非清空成空串
    pj = cmd16[cmd16.index("--primaryJar") + 1]
    assert pj and Path(pj).name == "psl-1165.jar" and "${" not in pj, pj
    assert "-Dlog4j2.formatMsgNoLookups=true" in cmd16 and "-Djava.net.preferIPv4Stack=true" in cmd16
    # 不重复添加已有的 -D
    mj_dup_jvm = dict(mj_1165, arguments={"jvm": ["-Dlog4j2.formatMsgNoLookups=false"], "game": []})
    cmd_dup, _ = client_runtime.build_launch_command(
        mj_dup_jvm, mc_r, inst_d, "psl-dup", str(mc_r / "java" / "java.exe"),
        {"type": "msa", "name": "A", "uuid": "b" * 32, "access_token": "t"}, [], str(inst_d), server_target="",
    )
    assert cmd_dup.count("-Dlog4j2.formatMsgNoLookups=false") == 1
    assert "-Dlog4j2.formatMsgNoLookups=true" not in cmd_dup

    # 1.12.2 legacy minecraftArguments 且无端口 server_target → --server host --port 25565
    mj_1122 = {
        "id": "1.12.2", "releaseTime": "2017-09-18T09:39:58+00:00", "mainClass": "net.minecraft.client.main.Main",
        "minecraftArguments": "--username ${auth_player_name} --uuid ${auth_uuid}",
        "libraries": [],
    }
    cmd12, _ = client_runtime.build_launch_command(
        mj_1122, mc_r, inst_d, "psl-1122", str(mc_r / "java" / "java.exe"),
        acc_ygg, [], str(inst_d / "natives"), server_target="mc.example.org",
    )
    assert cmd12[cmd12.index("--server") + 1] == "mc.example.org" and cmd12[cmd12.index("--port") + 1] == "25565", cmd12

    # 加固回归：Forge JSON 自带 2024 构建时间 releaseTime，绝不能污染 1.16.5 原版 releaseTime
    vanilla_1165 = {
        "id": "1.16.5", "releaseTime": "2021-05-14T00:00:00Z",
        "mainClass": "net.minecraft.client.main.Main",
        "minecraftArguments": "--username ${auth_player_name}",
    }
    loader_fake_time = {
        "id": "1.16.5-forge-36.2.34", "inheritsFrom": "1.16.5",
        "releaseTime": "2024-06-01T00:00:00Z",
        "arguments": {"game": ["--launchTarget", "fmlclient"]},
    }
    _write_json(mc_r / "versions" / "1.16.5" / "1.16.5.json", vanilla_1165)
    _write_json(mc_r / "versions" / "1.16.5-forge-36.2.34" / "1.16.5-forge-36.2.34.json", loader_fake_time)
    extra_ft = client_runtime.resolve_inheritance_parents(loader_fake_time, mc_r, vanilla_1165)
    merged_ft = client_runtime.merge_version_json(vanilla_1165, loader_fake_time, "psl-1165f", extra_parents=extra_ft)
    assert merged_ft["releaseTime"].startswith("2021-05-14"), merged_ft.get("releaseTime")
    cmd_ft, _ = client_runtime.build_launch_command(
        merged_ft, mc_r, inst_d, "psl-1165f", str(mc_r / "java" / "java.exe"),
        acc_ygg, [], str(inst_d / "natives"), server_target="zb.sakurafrp.com:41234",
    )
    assert "--quickPlayMultiplayer" not in cmd_ft and "--server" in cmd_ft, cmd_ft
    assert client_runtime._supports_quick_play({"id": "1.16.5", "releaseTime": "2024-06-01"}, []) is False

    # 1.20.1 / 1.21.1：支持 QuickPlay，走 --quickPlayMultiplayer，且不留 --server
    for ver, rel in (("1.20.1", "2023-06-12T13:25:08+00:00"), ("1.21.1", "2024-08-08T11:55:00+00:00")):
        mjv = {
            "id": ver, "releaseTime": rel, "mainClass": "net.minecraft.client.main.Main",
            "arguments": {"game": [
                {"rules": [{"action": "allow", "features": {"is_quick_play_multiplayer": True}}],
                 "value": ["--quickPlayMultiplayer", "${quickPlayMultiplayer}"]},
            ]},
        }
        cmdq, _ = client_runtime.build_launch_command(
            mjv, mc_r, inst_d, f"psl-{ver}", str(mc_r / "java" / "java.exe"),
            {"type": "msa", "name": "S", "uuid": "c" * 32, "access_token": "t"},
            [], str(inst_d / "natives"), server_target="zb.sakurafrp.com:41234",
        )
        assert cmdq.count("--quickPlayMultiplayer") == 1, cmdq
        assert cmdq[cmdq.index("--quickPlayMultiplayer") + 1] == "zb.sakurafrp.com:41234"
        assert "--server" not in cmdq
    print("[OK] ${user_type}=msa / ${primary_jar} / authlib 首位保持 / Secret JVM 兜底 / 老版 --server --port 与新版 QuickPlay 分流")


# ---------------------------------------------------------------------------
# 5. FreeType 安全补丁（标准 natives 字典、4 段扁平分类器、local 跳过）
# ---------------------------------------------------------------------------

def test_freetype_patch_overrides():
    ft341_natives_sha = "c9d78fd1df6e7ff7eff4db0126786755a6a19cd9"
    ft343_main_sha = "134bc57b83e78a7f954a0f078093e319739d42ea"
    ft343_nat_sha = "f85d0f5acaa594f9e93d657f8feff85d6a427b6a"

    libs = [
        {
            "name": "org.lwjgl:lwjgl-freetype:3.4.3", "url": "https://libraries.minecraft.net/",
            "natives": {"windows": "natives-windows"},
            "downloads": {
                "artifact": {"url": "https://libraries.minecraft.net/org/lwjgl/lwjgl-freetype/3.4.3/lwjgl-freetype-3.4.3.jar", "sha1": "deadbeef"},
                "classifiers": {"natives-windows": {
                    "url": "https://libraries.minecraft.net/org/lwjgl/lwjgl-freetype/3.4.3/lwjgl-freetype-3.4.3-natives-windows.jar",
                    "sha1": "cafebabe",
                }},
            },
        },
        # 4 段扁平 natives 分类器（PCL 拍平 JSON 常见形态）
        {
            "name": "org.lwjgl:lwjgl-freetype:3.4.1:natives-windows",
            "downloads": {"artifact": {"path": "org/lwjgl/lwjgl-freetype/3.4.1/lwjgl-freetype-3.4.1-natives-windows.jar", "sha1": "badsha"}},
        },
        # 3.4.1 主库
        {
            "name": "org.lwjgl:lwjgl-freetype:3.4.1",
            "downloads": {"artifact": {"sha1": "old341sha"}},
        },
        # 本地库 hint=local 跳过
        {
            "name": "org.lwjgl:lwjgl-freetype:3.4.1", "hint": "local",
            "downloads": {"artifact": {"path": "local/freetype-custom.jar"}},
        },
    ]
    mc_r = TMP / "mc_ft"
    info = client_runtime.collect_libraries({"libraries": libs}, mc_r)
    cp_names = [Path(p).name for p in info["classpath"]]
    nat_names = [Path(n["path"]).name for n in info["natives"]]
    tasks_by_name = {Path(t["dest"]).name: t for t in info["tasks"]}

    # 3.4.3 补丁主 jar 进 classpath 且带官方 sha1、镜像优先 URL；旧 3.4.3 jar 不再出现
    main343 = "lwjgl-freetype-3.4.3-mojang-2.15.0.jar"
    assert main343 in cp_names and "lwjgl-freetype-3.4.3.jar" not in cp_names, cp_names
    assert tasks_by_name[main343]["sha1"] == ft343_main_sha, tasks_by_name[main343]
    assert "bmclapi2.bangbang93.com" in tasks_by_name[main343]["urls"][0], tasks_by_name[main343]["urls"][:2]

    # 3.4.3 补丁 natives 进 natives 列表，带官方 sha1，不进 classpath
    nat343 = "lwjgl-freetype-3.4.3-mojang-2.15.0-natives-windows.jar"
    assert nat343 in nat_names and nat343 not in cp_names, (nat_names, cp_names)
    assert tasks_by_name[nat343]["sha1"] == ft343_nat_sha

    # 4 段分类器补丁：只进 natives，不混进 classpath；3.4.1 主库也替换
    nat341 = "lwjgl-freetype-3.4.1-mojang-2.15.0.3-natives-windows.jar"
    assert nat341 in nat_names and nat341 not in cp_names, (nat_names, cp_names)
    assert tasks_by_name[nat341]["sha1"] == ft341_natives_sha
    assert "lwjgl-freetype-3.4.1-natives-windows.jar" not in nat_names
    assert "lwjgl-freetype-3.4.1-mojang-2.15.0.3.jar" in cp_names
    assert tasks_by_name["lwjgl-freetype-3.4.1-mojang-2.15.0.3.jar"]["sha1"] == "adc701da456af7e4efd08385e55428ce986739e8"
    # hint=local 原样保留
    assert Path("local/freetype-custom.jar").name in [Path(t["dest"]).name for t in info["tasks"] if "local" in t["dest"].lower()] or \
        any("local" in str(t["dest"]).lower() for t in info["tasks"])
    print("[OK] FreeType 3.4.1/3.4.3 官方安全补丁（主 jar+natives sha1 替换、4 段分类器形态、镜像 URL）")


# ---------------------------------------------------------------------------
# 6. 多级 inheritsFrom 磁盘链（循环/自引用/路径穿越防护）与 "jar" 字段
# ---------------------------------------------------------------------------

def test_multilevel_inheritance_and_jar_field():
    mc_r = TMP / "mc_inherit"
    van_id = "1.20.1"
    van_jar_bytes = b"FAKE-VANILLA-CLIENT-JAR-1.20.1"
    van = {
        "id": van_id, "type": "release", "mainClass": "net.minecraft.client.main.Main",
        "downloads": {"client": {"url": "https://libraries.minecraft.net/fake-client.jar", "sha1": _sha1(van_jar_bytes)}},
        "libraries": [{"name": "org.ow2.asm:asm:9.7"}],
        "arguments": {"game": ["--username", "${auth_player_name}", "--sharedOpt", "vanVal"], "jvm": ["-cp", "${classpath}"]},
    }
    _write_json(mc_r / "versions" / van_id / f"{van_id}.json", van)
    (mc_r / "versions" / van_id / f"{van_id}.jar").parent.mkdir(parents=True, exist_ok=True)
    (mc_r / "versions" / van_id / f"{van_id}.jar").write_bytes(van_jar_bytes)

    mid = {
        "id": "mid-profile", "inheritsFrom": van_id, "mainClass": "mid.Main",
        "libraries": [{"name": "com.example:midlib:1.0"}],
        "arguments": {"game": ["--midOpt", "on", "--sharedOpt", "midVal"]},
    }
    _write_json(mc_r / "versions" / "mid-profile" / "mid-profile.json", mid)

    loader = {
        "id": "top-loader", "inheritsFrom": "mid-profile", "mainClass": "top.Main",
        "jar": van_id,
        "libraries": [{"name": "com.example:toplib:2.0"}],
        "arguments": {"game": ["--topOpt", "yes", "--sharedOpt", "topVal"]},
    }
    inst_d = TMP / "inst_inherit"
    merged = client_runtime.ensure_instance_client_json_and_jar(mc_r, inst_d, "psl-chain1", van, loader)
    assert merged["id"] == "psl-chain1" and merged["mainClass"] == "top.Main"
    assert "inheritsFrom" not in merged and "jar" not in merged
    lib_names = [l["name"] for l in merged["libraries"]]
    assert all(x in lib_names for x in ("org.ow2.asm:asm:9.7", "com.example:midlib:1.0", "com.example:toplib:2.0")), lib_names
    assert (inst_d / "psl-chain1.jar").read_bytes() == van_jar_bytes
    saved = json.loads((inst_d / "psl-chain1.json").read_text(encoding="utf-8"))
    assert saved["mainClass"] == "top.Main"

    cmd, _ = client_runtime.build_launch_command(
        merged, mc_r, inst_d, "psl-chain1", str(TMP / "java.exe"),
        {"type": "msa", "name": "RealName", "uuid": "d" * 32, "access_token": "tok"},
        [], str(inst_d / "natives"), server_target="",
    )
    assert "--midOpt" in cmd and cmd[cmd.index("--midOpt") + 1] == "on"
    assert "--topOpt" in cmd and cmd[cmd.index("--topOpt") + 1] == "yes"
    assert cmd.count("--username") == 1 and cmd[cmd.index("--username") + 1] == "RealName", cmd
    assert cmd.count("--sharedOpt") == 1 and cmd[cmd.index("--sharedOpt") + 1] == "topVal", cmd

    # jar 字段指向非原版目录：核心 jar 取 jar 指定目录中的文件
    alt_dir = mc_r / "versions" / "core-alt"
    alt_dir.mkdir(parents=True, exist_ok=True)
    (alt_dir / "core-alt.jar").write_bytes(b"ALT-CORE-JAR")
    _write_json(alt_dir / "core-alt.json", {"id": "core-alt", "downloads": {"client": {"sha1": _sha1(b"ALT-CORE-JAR")}}})
    inst_alt = TMP / "inst_jar_alt"
    l_alt = dict(loader, id="loader-alt", jar="core-alt")
    ensure_m = client_runtime.ensure_instance_client_json_and_jar(mc_r, inst_alt, "psl-jaralt", van, l_alt)
    assert (inst_alt / "psl-jaralt.jar").read_bytes() == b"ALT-CORE-JAR", "jar 字段指定核心版本未生效"

    # 自引用忽略（不死循环、不报错）
    _write_json(mc_r / "versions" / "selfp" / "selfp.json", {"id": "selfp", "inheritsFrom": "selfp", "mainClass": "X"})
    parents_self = client_runtime.resolve_inheritance_parents({"id": "selfp", "inheritsFrom": "selfp"}, mc_r, van)
    assert parents_self == [], parents_self

    # 互相循环 A <-> B 报错
    _write_json(mc_r / "versions" / "cycA" / "cycA.json", {"id": "cycA", "inheritsFrom": "cycB", "mainClass": "A"})
    _write_json(mc_r / "versions" / "cycB" / "cycB.json", {"id": "cycB", "inheritsFrom": "cycA", "mainClass": "B"})
    try:
        client_runtime.resolve_inheritance_parents({"id": "cycA", "inheritsFrom": "cycB"}, mc_r, van)
        raise AssertionError("循环继承未抛出异常")
    except RuntimeError as e:
        assert "循环" in str(e), str(e)

    # 路径穿越 id 拒绝
    try:
        client_runtime.resolve_inheritance_parents({"id": "evil", "inheritsFrom": "../../outside"}, mc_r, van)
        raise AssertionError("非法 inheritsFrom 路径未拒绝")
    except RuntimeError:
        pass
    print("[OK] 多级 inheritsFrom 链合并 / jar 字段核心 jar / 自引用忽略 / 循环与路径穿越防护")


# ---------------------------------------------------------------------------
# 7. 安装器与 Fabric URL 镜像优先、安装器外部库镜像预拉取
# ---------------------------------------------------------------------------

class _FakeInstallProc:
    calls = []
    returncode = 0

    def __init__(self, cmd, **kw):
        self.pid = 987654
        self.cmd = cmd
        _FakeInstallProc.calls.append(cmd)
        # 模拟安装器写出加载器 JSON
        cwd = Path(kw.get("cwd") or ".")
        vd = cwd / "versions" / "1.20.1-forge-47.2.0"
        vd.mkdir(parents=True, exist_ok=True)
        _write_json(vd / "1.20.1-forge-47.2.0.json", {
            "id": "1.20.1-forge-47.2.0", "inheritsFrom": "1.20.1",
            "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
        })

    def poll(self):
        return self.returncode

    def kill(self):
        pass


def test_mirror_first_installer_and_preseed():
    # 1) Fabric profile URL 顺序：BMCLAPI 在前
    orig_fetch_json = client_runtime.fetch_json
    fetch_calls = []
    try:
        def fake_fetch_json(urls, timeout=20):
            fetch_calls.append(list(urls))
            return {"id": "fabric-test", "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient"}

        client_runtime.fetch_json = fake_fetch_json
        prof = client_runtime.run_loader_client_install("fabric", "0.16.5", "1.21.1", TMP / "mc_fab", TMP / "work_fab", "java")
        assert prof["mainClass"].endswith("KnotClient")
        assert fetch_calls and "bmclapi2.bangbang93.com" in fetch_calls[0][0], fetch_calls
        assert "meta.fabricmc.net" in fetch_calls[0][1], fetch_calls
    finally:
        client_runtime.fetch_json = orig_fetch_json

    # 2) Forge / NeoForge 安装器下载 URL 顺序（BMCLAPI 第一、官方第二）与预拉取调用
    orig_dl = client_runtime._dl_file
    orig_sub = client_runtime.subprocess
    orig_preseed = client_runtime._preseed_installer_libraries
    orig_sha1_fn = client_runtime._maven_installer_sha1
    dl_urls_seen = []
    preseed_calls = []
    fake_sub_mod = types.SimpleNamespace(
        Popen=_FakeInstallProc, STDOUT=subprocess.STDOUT, PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired,
    )
    try:
        sha1_queried = []
        def fake_maven_sha1(urls):
            sha1_queried.extend(list(urls))
            return "a" * 40
        client_runtime._maven_installer_sha1 = fake_maven_sha1
        def fake_dl_installer(urls, dest, **kw):
            dl_urls_seen.append(list(urls))
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("net/minecraftforge/installer/SimpleInstaller.class", b"\xca\xfe\xba\xbe")
                zf.writestr("install_profile.json", json.dumps({"version": "1.20.1-forge-47.2.0"}))
            dest.write_bytes(buf.getvalue())
            return list(urls)[0]

        client_runtime._dl_file = fake_dl_installer
        client_runtime.subprocess = fake_sub_mod
        client_runtime._preseed_installer_libraries = lambda *a, **kw: (preseed_calls.append((a, kw)) or {"tasks": 0})
        client_runtime.run_loader_client_install(
            "forge", "47.2.0", "1.20.1", TMP / "mc_finst", TMP / "work_finst", str(TMP / "jdk" / "java.exe"),
        )
        assert dl_urls_seen[0][0].startswith("https://bmclapi2.bangbang93.com/maven/net/minecraftforge/forge/"), dl_urls_seen[0]
        assert dl_urls_seen[0][1].startswith("https://maven.minecraftforge.net/"), dl_urls_seen[0]
        assert len(preseed_calls) == 1, "官方安装器运行前未执行镜像依赖预拉取"

        dl_urls_seen.clear()
        client_runtime.run_loader_client_install(
            "neoforge", "21.1.192", "1.21.1", TMP / "mc_nf", TMP / "work_nf", str(TMP / "jdk" / "java.exe"),
        )
        assert dl_urls_seen[0][0].startswith("https://bmclapi2.bangbang93.com/maven/net/neoforged/neoforge/"), dl_urls_seen[0]
        assert dl_urls_seen[0][1].startswith("https://maven.neoforged.net/releases/"), dl_urls_seen[0]
        assert sha1_queried, "未查询官方安装器 SHA1"
        assert all(u.startswith(("https://maven.minecraftforge.net/", "https://maven.neoforged.net/")) for u in sha1_queried), sha1_queried
    finally:
        client_runtime._dl_file = orig_dl
        client_runtime.subprocess = orig_sub
        client_runtime._preseed_installer_libraries = orig_preseed
        client_runtime._maven_installer_sha1 = orig_sha1_fn

    # 3) _preseed_installer_libraries：预拉外部库、剔除安装器自产 jar、MOJMAPS 映射下载到正确路径
    mc_pre = TMP / "mc_preseed"
    vj = {"id": "1.20.1", "downloads": {"client_mappings": {
        "url": "https://piston-data.mojang.com/v1/objects/fakehash/client.txt",
        "sha1": _sha1(b"MAPPING-TXT-CONTENT"), "size": 19,
    }}}
    _write_json(mc_pre / "versions" / "1.20.1" / "1.20.1.json", vj)

    inst_zip = TMP / "fake-forge-installer.jar"
    with zipfile.ZipFile(inst_zip, "w") as zf:
        zf.writestr("install_profile.json", json.dumps({
            "version": "1.20.1-forge-47.2.0",
            "data": {"MOJMAPS": {"client": "[net.minecraft:client:1.20.1-20230612.114412@txt]"}},
        }))
        zf.writestr("version.json", json.dumps({
            "id": "1.20.1-forge-47.2.0",
            "libraries": [
                {"name": "org.ow2.asm:asm:9.7", "url": "https://maven.minecraftforge.net/"},
                {"name": "net.minecraftforge:forge:1.20.1-47.2.0", "url": "https://maven.minecraftforge.net/"},
                {"name": "net.minecraftforge:forge:1.20.1-47.2.0:client", "url": "https://maven.minecraftforge.net/"},
                {"name": "net.minecraftforge:forge:1.20.1-47.2.0:universal", "url": "https://maven.minecraftforge.net/"},
            ],
        }))

    orig_dlt = client_runtime.download_library_tasks
    orig_dl2 = client_runtime._dl_file
    pre_tasks = []
    map_dl_calls = []
    try:
        client_runtime.download_library_tasks = lambda tasks, **kw: (pre_tasks.extend(tasks) or len(tasks))
        client_runtime._dl_file = lambda urls, dest, **kw: (
            map_dl_calls.append((list(urls), Path(dest))),
            Path(dest).parent.mkdir(parents=True, exist_ok=True),
            Path(dest).write_bytes(b"MAPPING-TXT-CONTENT"),
            list(urls)[0],
        )[-1]
        res = client_runtime._preseed_installer_libraries(inst_zip, mc_pre, "forge", "1.20.1", "47.2.0")
        names = [Path(t["dest"]).name for t in pre_tasks]
        assert "asm-9.7.jar" in names, names
        assert "forge-1.20.1-47.2.0.jar" not in names and "forge-1.20.1-47.2.0-client.jar" not in names and "forge-1.20.1-47.2.0-universal.jar" not in names, names
        assert res["tasks"] == 1 and res["mappings"] is True, res
        assert map_dl_calls, "MOJMAPS 映射文件未下载"
        m_urls, m_dest = map_dl_calls[0]
        assert "bmclapi2.bangbang93.com" in m_urls[0], m_urls
        assert m_dest.name == "client-1.20.1-20230612.114412-mappings.txt", m_dest
        assert m_dest.is_file() and m_dest.read_bytes() == b"MAPPING-TXT-CONTENT"
    finally:
        client_runtime.download_library_tasks = orig_dlt
        client_runtime._dl_file = orig_dl2
    print("[OK] Fabric/Forge/NeoForge 安装器与 Profile 镜像优先 + 安装器外部库/MOJMAPS 映射预拉取与自产 jar 剔除")


# ---------------------------------------------------------------------------
# 8. 崩溃诊断补充 OptiFine Reflector 特征
# ---------------------------------------------------------------------------

def test_crash_diag_optifine_reflector():
    inst = TMP / "crash_reflector"
    (inst / "logs").mkdir(parents=True, exist_ok=True)
    (inst / "logs" / "psl-latest.log").write_text(
        "[12:00:00] [main/FATAL]: java.lang.ExceptionInInitializerError\n"
        "\tat TRANSFORMER/net.optifine/net.optifine.reflect.Reflector.<clinit>(Reflector.java:238) ~[OptiFine.jar:?]\n",
        encoding="utf-8",
    )
    r = crash_diag.analyze_instance(inst, exit_code=1, since_ts=0)
    assert r and "OptiFine" in json.dumps(r, ensure_ascii=False), r
    print("[OK] crash_diag 命中 PCL 第 7 条 OptiFine/Forge Reflector 崩溃特征")


def test_range_pinned_cdn_and_whitelist_rotation():
    import http.server
    import threading
    from server import net_dl, range_dl

    # 1) 新增 BMCLAPI 轮换 CDN 白名单与点边界精确匹配（绝不放行公共 DDNS *.sld.tw）
    assert net_dl.host_allowed("https://bmclapi.mangofanfan.cn/download/abc?s=1&e=2") is True
    assert net_dl.host_allowed("https://bmclapi21.sakura.sld.tw/download/abc") is True
    assert net_dl.host_allowed("https://evil.sld.tw/download/abc") is False
    assert net_dl.host_allowed("https://evil-mangofanfan.cn/x") is False
    assert net_dl.host_allowed("http://bmclapi.mangofanfan.cn/x") is False
    assert net_dl.host_allowed("https://user:pw@bmclapi.mangofanfan.cn/x") is False

    # 2) 模拟 BMCLAPI 入口每次请求轮换 302：奇数次跳支持 206 的 CDN-A，偶数次跳返回 200 全量的 CDN-B
    data = (bytes(range(256)) * 40960)[:10 * 1024 * 1024]  # 10 MiB（临时调小段宽让分段数 >=2 且大于 SMALL_FILE_THRESHOLD）
    expected_sha1 = hashlib.sha1(data).hexdigest()
    lock = threading.Lock()
    hits = {"entry": 0, "a": 0, "b": 0}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            rng = self.headers.get("Range") or ""
            if self.path.startswith("/entry"):
                with lock:
                    hits["entry"] += 1
                    odd = (hits["entry"] % 2 == 1)
                loc = "/cdnA" if odd else "/cdnB"
                self.send_response(302)
                self.send_header("Location", loc)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/cdnA"):
                with lock:
                    hits["a"] += 1
                if rng.startswith("bytes="):
                    spec = rng[6:].split(",")[0]
                    s_s, e_s = spec.split("-", 1)
                    s_i = int(s_s)
                    e_i = int(e_s) if e_s else len(data) - 1
                    e_i = min(e_i, len(data) - 1)
                    body = data[s_i:e_i + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {s_i}-{e_i}/{len(data)}")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if self.path.startswith("/cdnB"):
                with lock:
                    hits["b"] += 1
                # 模拟不支持 Range 的镜像：忽略 Range 直接返回 200 全量
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_response(404)
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    old_tss = range_dl.TARGET_SEGMENT_SIZE
    try:
        range_dl.TARGET_SEGMENT_SIZE = 3 * 1024 * 1024  # 10MiB → 4 个分段
        dest = TMP / "pinned_cdn.bin"
        res = net_dl.download_verified(
            [f"http://127.0.0.1:{port}/entry"], dest, sha1=expected_sha1,
            max_bytes=32 * 1024 * 1024, timeout=15, expected_size=len(data),
        )
        assert res["mode"] == "segmented", res
        assert dest.read_bytes() == data
        with lock:
            eh, ah, bh = hits["entry"], hits["a"], hits["b"]
        # 只请求 1 次轮询入口（探测那次），所有分段全部固定到已解析的 CDN-A 直链
        assert eh == 1, f"分段没有固定到解析后的直链，仍反复请求原始入口：{hits}"
        assert ah >= 2 and bh == 0, f"分段落到了不支持 Range 的轮换节点：{hits}"
    finally:
        range_dl.TARGET_SEGMENT_SIZE = old_tss
        srv.shutdown()
        srv.server_close()
    print("[OK] range_dl 302 轮询固定直链（入口仅请求 1 次、全部命中 206 节点）与新 CDN 白名单点边界")


def main():
    t0 = time.monotonic()
    tests = [
        test_split_java_arguments_quotes_and_escapes,
        test_dedup_java_arguments_rules,
        test_merge_version_json_mixed_and_libraries,
        test_optifine_tweak_and_classpath_position,
        test_placeholders_secret_jvm_and_autojoin,
        test_freetype_patch_overrides,
        test_multilevel_inheritance_and_jar_field,
        test_mirror_first_installer_and_preseed,
        test_crash_diag_optifine_reflector,
        test_range_pinned_cdn_and_whitelist_rotation,
    ]
    try:
        for fn in tests:
            ts = time.monotonic()
            fn()
            print(f"      耗时 {time.monotonic() - ts:.2f}s", flush=True)
        print(f"\nALL {len(tests)}/{len(tests)} 组测试通过（总耗时 {time.monotonic() - t0:.2f}s）。")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
