# -*- coding: utf-8 -*-
"""恢复日志失败与进程中断后的重启恢复验证（独立临时副本，事件/文件状态构造，不使用真实世界）。

场景：
A. journal 写失败时，恢复必须干净中止且不改动世界
B. 第一次 rename 后进程中断（journal 停在 prepared/old_moved，world 缺失，旧世界在 world_old_*，临时新世界在 _restore_tmp_*）：
   重启构造 ServerManager 应自动把旧世界改回 world，清理临时目录/日志，不把空世界当新世界启动
C. 新世界已 rename 完成但日志未清理：重启应识别为已完成，保留新世界并清理日志/临时目录
D. 不确定状态（world、world_old_*、临时新世界同时存在）：不得自动覆盖，必须标记问题并禁止 start

运行：python tests/test_restore_crash_recovery.py
退出码 0 表示全部安全；非 0 表示复现反例。
"""
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def write(path, text):
    path.write_text(text, encoding="utf-8")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_crash_"))
    results = []
    try:
        iso = tmp / "app"
        shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
        srv = tmp / "srv"
        (srv / "mods").mkdir(parents=True)
        (srv / "world").mkdir()
        (srv / "world" / "level.dat").write_bytes(b"live")
        write(srv / "server.properties", "level-name=world\nserver-port=25565\n")
        write(srv / "eula.txt", "eula=true\n")
        write(srv / "args.txt", "-p x\n")
        fakejava = tmp / "fakejava.bat"
        write(fakejava,
              "@echo off\r\n"
              "if not exist logs mkdir logs\r\n"
              "> logs\\latest.log echo [12:00:00] [main/INFO] Starting minecraft server\r\n"
              ">> logs\\latest.log echo Done (0.100s)! For help, type \"help\"\r\n"
              ":wait\r\n"
              "set \"line=\"\r\n"
              "set /p line=\r\n"
              "if /i \"%line%\"==\"stop\" exit /b 0\r\n"
              "goto wait\r\n")
        write(iso / "settings.json", json.dumps({
            "http_port": 17995, "server_dir": str(srv), "client_mods_dir": str(srv / "client_mods"),
            "java_path": str(fakejava), "launch_arg_file": "args.txt",
        }, ensure_ascii=False))
        inst = {
            "active": "t",
            "list": [{
                "id": "t", "name": "crash-test", "pack": "", "mc": "1.21.1", "loader": "",
                "dir": str(srv), "client_mods_dir": "", "port": 25565, "icon": "gear",
                "mem_mode": "manual", "mem_gb": 2, "backup_interval_min": 0, "backup_keep": 10,
                "pre_start": "", "post_stop": "", "launch_arg_file": "args.txt",
            }],
        }
        write(iso / "instances.json", json.dumps(inst, ensure_ascii=False))

        sys.path.insert(0, str(iso))
        from server.manager import ServerManager

        journal = srv / "restore_journal.json"
        state_file = iso / "runtime_state.json"

        def reset():
            for p in list(srv.glob("world_old_*")) + list(srv.glob("_restore_tmp_*")):
                shutil.rmtree(p, ignore_errors=True)
            shutil.rmtree(srv / "backups", ignore_errors=True)
            for f in (journal, state_file):
                if f.exists():
                    f.unlink()
            if (srv / "world").exists():
                shutil.rmtree(srv / "world")
            (srv / "world").mkdir()
            (srv / "world" / "level.dat").write_bytes(b"live")
            write(iso / "instances.json", json.dumps(inst, ensure_ascii=False))

        def make_backup_zip(name, content=b"backup_world"):
            bdir = srv / "backups"
            bdir.mkdir(exist_ok=True)
            with zipfile.ZipFile(bdir / name, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("world/level.dat", content)

        def cleanup(mgr):
            try:
                if mgr is not None and mgr.proc is not None and mgr._proc_alive():
                    mgr.stop(timeout=3)
                if mgr is not None and mgr.proc is not None and mgr._proc_alive():
                    mgr.proc.kill()
            except Exception:
                pass

        def add_result(name, violations, **evidence):
            results.append({"scenario": name, "violations": violations, **evidence})

        # A. journal write failure -> clean abort, world unchanged
        reset()
        mgr = ServerManager()
        try:
            make_backup_zip("backup-a.zip", b"from_backup")
            (srv / "world" / "level.dat").write_bytes(b"live_before")
            orig_writer = mgr._write_restore_journal

            def broken_writer(sd, data):
                raise OSError("simulated journal write failure (disk full)")

            mgr._write_restore_journal = broken_writer
            violations = []
            raised = None
            res = None
            try:
                res = mgr.restore_backup("backup-a.zip")
            except Exception as e:
                raised = f"{type(e).__name__}: {e}"
            world_after = (srv / "world" / "level.dat").read_bytes() if (srv / "world" / "level.dat").exists() else None
            world_old = list(srv.glob("world_old_*"))
            tmp_left = list(srv.glob("_restore_tmp_*"))
            if raised:
                violations.append(f"journal 写失败抛出未处理异常: {raised}")
            if not isinstance(res, dict) or res.get("ok") is not False:
                violations.append(f"journal 写失败未干净中止: {res!r}")
            if world_after != b"live_before":
                violations.append(f"journal 写失败后世界被改动: {world_after!r}")
            if world_old:
                violations.append(f"journal 写失败后仍发生了 world rename: {[p.name for p in world_old]}")
            if tmp_left:
                violations.append(f"journal 写失败后残留临时目录: {[p.name for p in tmp_left]}")
            mgr._write_restore_journal = orig_writer
            add_result("A_journal_write_failure", violations,
                       result=res, exception=raised, world_after=repr(world_after))
        finally:
            cleanup(mgr)

        # A2. fsync failure during journal persistence -> abort before destructive rename
        reset()
        mgr = ServerManager()
        try:
            make_backup_zip("backup-a2.zip", b"from_backup")
            (srv / "world" / "level.dat").write_bytes(b"live_before")
            orig_fsync = os.fsync

            def fail_fsync(fd):
                raise OSError("simulated fsync failure (disk flush error)")

            os.fsync = fail_fsync
            violations = []
            raised = None
            res = None
            try:
                res = mgr.restore_backup("backup-a2.zip")
            except Exception as e:
                raised = f"{type(e).__name__}: {e}"
            finally:
                os.fsync = orig_fsync
            world_after = (srv / "world" / "level.dat").read_bytes() if (srv / "world" / "level.dat").exists() else None
            world_old = list(srv.glob("world_old_*"))
            tmp_left = list(srv.glob("_restore_tmp_*"))
            if raised:
                violations.append(f"fsync 失败抛出未处理异常: {raised}")
            if not isinstance(res, dict) or res.get("ok") is not False:
                violations.append(f"fsync 失败未中止恢复: {res!r}")
            if world_after != b"live_before":
                violations.append(f"fsync 失败后世界被改名/覆盖: {world_after!r}")
            if world_old:
                violations.append(f"fsync 失败后仍发生了 world rename: {[p.name for p in world_old]}")
            if tmp_left:
                violations.append(f"fsync 失败后残留临时目录: {[p.name for p in tmp_left]}")
            if journal.exists():
                violations.append("fsync 失败后残留恢复日志")
            add_result("A2_journal_fsync_failure", violations,
                       result=res, exception=raised, world_after=repr(world_after))
        finally:
            cleanup(mgr)

        # B. crash after first rename (world missing, old world exists, tmp new world exists, journal old_moved)
        reset()
        (srv / "world").rename(srv / "world_old_20261224-000001")
        tmpdir = srv / "_restore_tmp_crash"
        (tmpdir / "world").mkdir(parents=True)
        (tmpdir / "world" / "level.dat").write_bytes(b"new_world")
        write(journal, json.dumps({
            "started": "2026-12-24 00:00:01", "source": "backup-b.zip", "protection": None,
            "old": "world_old_20261224-000001", "tmp": "_restore_tmp_crash", "phase": "old_moved",
        }, ensure_ascii=False))
        mgr = ServerManager()
        try:
            violations = []
            world_after = (srv / "world" / "level.dat").read_bytes() if (srv / "world" / "level.dat").exists() else None
            if world_after != b"live":
                violations.append(f"重启未把旧世界回滚为 world: world_after={world_after!r}")
            if (srv / "world_old_20261224-000001").exists():
                violations.append("回滚后旧世界副本仍残留在 world_old_*")
            if tmpdir.exists():
                violations.append("回滚后临时解压目录未清理")
            if journal.exists():
                violations.append("回滚后恢复日志未清理")
            add_result("B_crash_after_first_rename", violations,
                       world_after=repr(world_after), journal_exists=journal.exists(),
                       restore_issue=repr(getattr(mgr, "restore_issue", None)))
        finally:
            cleanup(mgr)

        # B2. crash between world.rename and journal phase update: journal still "prepared" but old planned name known
        reset()
        (srv / "world").rename(srv / "world_old_20261224-000002")
        tmpdir = srv / "_restore_tmp_crash2"
        (tmpdir / "world").mkdir(parents=True)
        (tmpdir / "world" / "level.dat").write_bytes(b"new_world")
        write(journal, json.dumps({
            "started": "2026-12-24 00:00:02", "source": "backup-b2.zip", "protection": None,
            "old": "world_old_20261224-000002", "tmp": "_restore_tmp_crash2", "phase": "prepared",
        }, ensure_ascii=False))
        mgr = ServerManager()
        try:
            violations = []
            world_after = (srv / "world" / "level.dat").read_bytes() if (srv / "world" / "level.dat").exists() else None
            if world_after != b"live":
                violations.append(f"phase=prepared 中断未回滚旧世界: world_after={world_after!r}")
            if journal.exists() or tmpdir.exists():
                violations.append("phase=prepared 回滚后日志/临时目录未清理")
            add_result("B2_crash_prepared_with_old", violations, world_after=repr(world_after))
        finally:
            cleanup(mgr)

        # C. new world already moved, old world remains, tmp/world gone, journal not yet removed
        reset()
        (srv / "world" / "level.dat").write_bytes(b"new_world")
        (srv / "world_old_20261224-000003").mkdir()
        (srv / "world_old_20261224-000003" / "level.dat").write_bytes(b"old_world")
        tmpdir = srv / "_restore_tmp_done"
        tmpdir.mkdir()
        write(journal, json.dumps({
            "started": "2026-12-24 00:00:03", "source": "backup-c.zip", "protection": None,
            "old": "world_old_20261224-000003", "tmp": "_restore_tmp_done", "phase": "old_moved",
        }, ensure_ascii=False))
        mgr = ServerManager()
        try:
            violations = []
            world_after = (srv / "world" / "level.dat").read_bytes() if (srv / "world" / "level.dat").exists() else None
            if world_after != b"new_world":
                violations.append(f"已完成的新世界被误回滚: {world_after!r}")
            if journal.exists():
                violations.append("完成后残留恢复日志")
            if tmpdir.exists():
                violations.append("完成后残留临时目录")
            if getattr(mgr, "restore_issue", None):
                violations.append(f"已完成状态被误判为不确定: {mgr.restore_issue}")
            add_result("C_crash_after_new_moved", violations, world_after=repr(world_after))
        finally:
            cleanup(mgr)

        # D. ambiguous state: world + old + tmp/world all exist -> no auto overwrite; block start/restore
        reset()
        (srv / "world" / "level.dat").write_bytes(b"live_now")
        oldd = srv / "world_old_20261224-000004"
        oldd.mkdir()
        (oldd / "level.dat").write_bytes(b"old_world")
        tmpdir = srv / "_restore_tmp_ambiguous"
        (tmpdir / "world").mkdir(parents=True)
        (tmpdir / "world" / "level.dat").write_bytes(b"new_world")
        write(journal, json.dumps({
            "started": "2026-12-24 00:00:04", "source": "backup-d.zip", "protection": None,
            "old": "world_old_20261224-000004", "tmp": "_restore_tmp_ambiguous", "phase": "old_moved",
        }, ensure_ascii=False))
        make_backup_zip("backup-d.zip", b"backup_d")
        mgr = ServerManager()
        try:
            violations = []
            world_after = (srv / "world" / "level.dat").read_bytes()
            if world_after != b"live_now":
                violations.append(f"不确定状态被自动覆盖: {world_after!r}")
            if not oldd.exists() or not tmpdir.exists() or not journal.exists():
                violations.append("不确定状态被自动删除文件")
            issue = getattr(mgr, "restore_issue", None)
            if not issue:
                violations.append("不确定状态未标记 restore_issue")
            st = None
            try:
                st = mgr.start(2)
            except Exception as e:
                st = {"ok": None, "exc": f"{type(e).__name__}: {e}"}
            if st.get("ok") is True:
                violations.append("不确定状态下 start 被允许成功")
            if getattr(mgr, "proc", None) is not None:
                violations.append("不确定状态下启动了进程")
            rs = None
            try:
                rs = mgr.restore_backup("backup-d.zip")
            except Exception as e:
                rs = {"ok": None, "exc": f"{type(e).__name__}: {e}"}
            if isinstance(rs, dict) and rs.get("ok") is True:
                violations.append("不确定状态下 restore 被允许成功")
            add_result("D_ambiguous_blocks_start_restore", violations,
                       start=st, restore=rs, issue=repr(issue), world_after=repr(world_after))
        finally:
            cleanup(mgr)

        print(json.dumps(results, ensure_ascii=False, indent=2))
        bad = [r for r in results if r.get("violations")]
        if bad:
            print(f"\nRESTORE JOURNAL/CRASH COUNTEREXAMPLE REPRODUCED ({len(bad)}/{len(results)} scenarios)")
            sys.exit(1)
        print("\nRESTORE CRASH RECOVERY TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
