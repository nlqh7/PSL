# -*- coding: utf-8 -*-
"""模组管理元数据/图标提取与禁用/启用隔离测试（合成 jar，不触碰真实实例目录）。

运行：python tests/test_mod_management.py
"""
import io
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 1x1 有效 PNG
PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def make_toml_jar(path):
    toml = f'''
modLoader = "javafml"
loaderVersion = "[21,)"
[[mods]]
modId = "appleskin"
version = "${{version}}"
displayName = "AppleSkin"
description = "Adds **food** HUD improvements.\\nSecond line ignored."
logoFile = "icon.png"
'''
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/neoforge.mods.toml", toml)
        z.writestr("icon.png", PNG_1PX)


def make_fabric_jar(path):
    meta = {"id": "sodium", "name": "Sodium", "version": "0.6.0", "description": "Rendering engine", "icon": "assets/sodium/icon.png"}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("fabric.mod.json", json.dumps(meta))
        z.writestr("assets/sodium/icon.png", PNG_1PX)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_modmgr_"))
    try:
        iso = tmp / "app"
        shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
        srv = tmp / "srv"
        cl = tmp / "client_mods"
        (srv / "mods").mkdir(parents=True)
        (cl).mkdir(parents=True)
        write_settings(iso, srv, cl)
        make_toml_jar(srv / "mods" / "appleskin-neoforge-mc1.21-3.0.7.jar")
        make_fabric_jar(srv / "mods" / "sodium-neoforge-0.6.0.jar")
        make_fabric_jar(cl / "onlyclient-1.0.jar") if False else None
        with zipfile.ZipFile(cl / "clientonly-1.0.jar", "w") as z:
            z.writestr("META-INF/mods.toml", 'modLoader="javafml"\nloaderVersion="[1,)"\n[[mods]]\nmodId="clientonly"\nversion="1.0"\ndisplayName="Client Only"\n')
        (srv / "mods" / "clientonly-1.0.jar") if False else None

        sys.path.insert(0, str(iso))
        from server.manager import ServerManager
        mgr = ServerManager()

        m = mgr.mods()
        assert m["server_count"] == 2 and m["client_count"] == 1, (m["server_count"], m["client_count"])
        apple = next(x for x in m["entries"] if x["name"].startswith("appleskin"))
        assert apple["zh"] == "苹果皮" and apple["version"] == "3.0.7", apple
        assert apple["icon"].startswith("data:image/png;base64,"), "icon not embedded"
        assert "food" in apple["desc"] and "Second line" not in apple["desc"]
        assert apple["state"] == "only_server", apple["state"]
        sod = next(x for x in m["entries"] if x["name"].startswith("sodium"))
        assert sod["icon"].startswith("data:image/png;base64,") and sod["category"] == "性能优化"

        # 禁用 -> mods_disabled；启用 -> 移回
        fn = "appleskin-neoforge-mc1.21-3.0.7.jar"
        d = mgr.move_mods_to_disabled([fn])
        assert d.get("ok"), d
        assert not (srv / "mods" / fn).exists() and (srv / "mods_disabled" / fn).exists()
        m2 = mgr.mods()
        assert any(x["name"] == fn and x["disabled"] for x in m2["disabled_entries"]), m2["disabled_entries"]

        # 目标同名冲突：拒绝且不覆盖
        (srv / "mods" / fn).write_bytes(b"KEEP-ME")
        r_conflict = mgr.restore_mods_from_disabled([fn])
        assert r_conflict.get("ok") is False and "未移动" in r_conflict.get("error"), r_conflict
        assert (srv / "mods" / fn).read_bytes() == b"KEEP-ME"
        (srv / "mods" / fn).unlink()

        # 恢复启用
        r_en = mgr.restore_mods_from_disabled([fn])
        assert r_en.get("ok"), r_en
        assert (srv / "mods" / fn).exists() and not (srv / "mods_disabled" / fn).exists()

        # 路径穿越拒绝
        assert mgr.restore_mods_from_disabled(["../evil.jar"]).get("ok") is False
        # 运行中拒绝
        mgr.status = "running"
        class P:
            def poll(self): return None
        mgr.proc = P()
        assert mgr.move_mods_to_disabled([fn]).get("ok") is False
        assert mgr.restore_mods_from_disabled([fn]).get("ok") is False

        print("MOD MANAGER METADATA & ENABLE/DISABLE TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def write_settings(iso, srv, cl):
    (iso / "settings.json").write_text(json.dumps({
        "http_port": 17991, "server_dir": str(srv), "client_mods_dir": str(cl),
        "java_path": "unused", "launch_arg_file": "args.txt",
    }, ensure_ascii=False), encoding="utf-8")
    (iso / "instances.json").write_text(json.dumps({
        "active": "t", "list": [{
            "id": "t", "name": "modmgr", "dir": str(srv), "client_mods_dir": str(cl),
            "mem_mode": "manual", "mem_gb": 2, "launch_arg_file": "args.txt",
        }],
    }, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
