# -*- coding: utf-8 -*-
"""恢复事务故障注入测试（独立临时副本，不接触真实目录/后端）。

覆盖审计项：
- T9：已有 3 份保护点时恢复最早一份，清理不得删除正在读取的源 ZIP
- T7：第二次 rename（临时解压内容 -> world）失败时必须回滚原世界，不留半成品
- 非法 ZIP / 路径穿越 ZIP 不得改动当前世界或创建保护点

运行：python tests/test_restore_transaction.py
"""
import json
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_restore_unit_"))
    try:
        iso = tmp / "app"
        (iso / "server").parent.mkdir(parents=True)
        shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
        data = tmp / "srv"
        (data / "world").mkdir(parents=True)
        (data / "mods").mkdir()
        (data / "backups").mkdir()
        (data / "world" / "level.dat").write_bytes(b"v0")
        (iso / "settings.json").write_text(json.dumps({
            "http_port": 17999, "server_dir": str(data), "client_mods_dir": str(data / "client_mods"),
            "java_path": "unused-java", "launch_arg_file": "args.txt",
        }, ensure_ascii=False), encoding="utf-8")
        (iso / "instances.json").write_text(json.dumps({
            "active": "t",
            "list": [{
                "id": "t", "name": "restore-unit", "dir": str(data),
                "client_mods_dir": str(data / "client_mods"), "mem_mode": "manual", "mem_gb": 2,
                "backup_interval_min": 0, "backup_keep": 10, "launch_arg_file": "",
            }],
        }, ensure_ascii=False), encoding="utf-8")
        sys.path.insert(0, str(iso))
        from server.manager import ServerManager
        mgr = ServerManager()
        assert Path(mgr.server_dir()).resolve() == data.resolve()

        # T9: three pre-restore protection points, restore the oldest one
        names = []
        for raw in (b"p1", b"p2", b"p3"):
            (data / "world" / "level.dat").write_bytes(raw)
            r = mgr.create_backup(tag="pre-restore")
            assert r.get("ok"), r
            names.append(r["name"])
            time.sleep(0.03)
        oldest = names[0]
        assert (data / "backups" / oldest).exists()
        (data / "world" / "level.dat").write_bytes(b"current")
        res = mgr.restore_backup(oldest)
        assert res.get("ok"), res
        assert (data / "world" / "level.dat").read_bytes() == b"p1", "restore content wrong"
        assert (data / "backups" / oldest).exists(), "source protection zip was deleted"
        prot = res.get("protection_backup")
        assert prot and (data / "backups" / prot).exists(), res
        assert not list(data.glob("_restore_tmp_*")), "restore temp dir left behind"
        assert not (data / "restore_journal.json").exists(), "journal not cleared after success"
        assert len(list((data / "backups").glob("pre-restore-*.zip"))) <= 4

        # T7: second rename fails -> must roll back to original live world
        (data / "world" / "level.dat").write_bytes(b"before_fail")
        bk = mgr.create_backup(tag="manual")
        assert bk.get("ok"), bk
        (data / "world" / "level.dat").write_bytes(b"live_before_fail")
        old_before = set(str(p) for p in data.glob("world_old_*"))
        orig_rename = Path.rename
        calls = {"n": 0}

        def flaky_rename(self, target):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("injected second rename failure")
            return orig_rename(self, target)

        Path.rename = flaky_rename
        try:
            rfail = mgr.restore_backup(bk["name"])
        finally:
            Path.rename = orig_rename
        assert rfail.get("ok") is False, rfail
        assert "已还原原世界" in rfail.get("error", ""), rfail
        assert (data / "world" / "level.dat").read_bytes() == b"live_before_fail", "world was not rolled back"
        assert set(str(p) for p in data.glob("world_old_*")) == old_before, "old-world duplicate left after rollback"
        assert not list(data.glob("_restore_tmp_*")), "temp dir left after rollback"
        assert not (data / "restore_journal.json").exists(), "journal left after successful rollback"

        # restore still works normally after the failed attempt
        r2 = mgr.restore_backup(bk["name"])
        assert r2.get("ok"), r2
        assert (data / "world" / "level.dat").read_bytes() == b"before_fail"

        # invalid zip and zip-slip must not touch the world or create protection points
        before = (data / "world" / "level.dat").read_bytes()
        nprot = len(list((data / "backups").glob("pre-restore-*.zip")))
        (data / "backups" / "bad.zip").write_bytes(b"not a zip")
        assert mgr.restore_backup("bad.zip").get("ok") is False
        assert (data / "world" / "level.dat").read_bytes() == before
        assert len(list((data / "backups").glob("pre-restore-*.zip"))) == nprot
        with zipfile.ZipFile(data / "backups" / "slip.zip", "w") as z:
            z.writestr("../evil.txt", b"x")
            z.writestr("world/level.dat", b"evil")
        assert mgr.restore_backup("slip.zip").get("ok") is False
        assert not (tmp / "evil.txt").exists()
        assert (data / "world" / "level.dat").read_bytes() == before
        assert len(list((data / "backups").glob("pre-restore-*.zip"))) == nprot

        # T8: custom level-name world is backed up and restored at its configured path
        (data / "server.properties").write_text("level-name=myworld\n", encoding="utf-8")
        (data / "myworld").mkdir()
        (data / "myworld" / "level.dat").write_bytes(b"c1")
        assert mgr.world_info().get("name") == "myworld" and mgr.world_info().get("exists") is True
        rc = mgr.create_backup(tag="manual")
        assert rc.get("ok"), rc
        (data / "myworld" / "level.dat").write_bytes(b"c2")
        rr = mgr.restore_backup(rc["name"])
        assert rr.get("ok"), rr
        assert (data / "myworld" / "level.dat").read_bytes() == b"c1", "custom world not restored"
        assert (data / "world" / "level.dat").read_bytes() == before, "default world dir should stay untouched"

        print("RESTORE TRANSACTION TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
