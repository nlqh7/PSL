# -*- coding: utf-8 -*-
"""恢复事务并发竞态验证（事件屏障，不使用 sleep 猜时序；独立临时副本）。

对每个场景：
- 恢复线程在 _safe_extract_zip 之后、任何破坏性 rename 之前停在事件屏障
- 主线程并发发起另一项操作（start / select_instance / 第二次 restore / delete_backup）
- 安全期望：并发的危险操作应被统一操作门控拒绝（ok=False, code="busy"），恢复继续完成且世界正确

运行：python tests/test_concurrency_gate.py
退出码 0 表示全部门控生效；非 0 表示复现了并发反例。
"""
import json
import shutil
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def write(path, text):
    path.write_text(text, encoding="utf-8")


class Outcome(dict):
    pass


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_race_"))
    results = []
    try:
        iso = tmp / "app"
        shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
        srv = tmp / "srv_t"
        other = tmp / "srv_other"
        for d in (srv, other):
            (d / "mods").mkdir(parents=True)
            (d / "world").mkdir(parents=True)
            (d / "world" / "level.dat").write_bytes(b"other" if d == other else b"live")
            write(d / "server.properties", "level-name=world\nserver-port=25565\n")
            write(d / "eula.txt", "eula=true\n")
            write(d / "args.txt", "-p x\n")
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
            "http_port": 17996, "server_dir": str(srv), "client_mods_dir": str(srv / "client_mods"),
            "java_path": str(fakejava), "launch_arg_file": "args.txt",
        }, ensure_ascii=False))
        base_inst = {
            "name": "race", "pack": "", "mc": "1.21.1", "loader": "", "client_mods_dir": "",
            "port": 25565, "icon": "gear", "mem_mode": "manual", "mem_gb": 2,
            "backup_interval_min": 0, "backup_keep": 10, "pre_start": "", "post_stop": "",
            "launch_arg_file": "args.txt",
        }
        inst_file = iso / "instances.json"

        def reset_instances():
            write(inst_file, json.dumps({"active": "t", "list": [
                dict(base_inst, id="t", name="target", dir=str(srv)),
                dict(base_inst, id="other", name="other", dir=str(other)),
            ]}, ensure_ascii=False))

        sys.path.insert(0, str(iso))
        from server.manager import ServerManager

        def reset_env():
            for p in list(srv.glob("world_old_*")) + list(srv.glob("_restore_tmp_*")):
                shutil.rmtree(p, ignore_errors=True)
            shutil.rmtree(srv / "backups", ignore_errors=True)
            if (srv / "restore_journal.json").exists():
                (srv / "restore_journal.json").unlink()
            if (srv / "runtime_state.json").exists():
                (srv / "runtime_state.json").unlink()
            if (srv / "world").exists():
                shutil.rmtree(srv / "world")
            (srv / "world").mkdir()
            (srv / "world" / "level.dat").write_bytes(b"live")
            reset_instances()
            return ServerManager()

        def make_backup(mgr, content=b"from_backup"):
            (srv / "world" / "level.dat").write_bytes(content)
            r = mgr.create_backup(tag="manual")
            assert r.get("ok"), r
            (srv / "world" / "level.dat").write_bytes(b"live_before_restore")
            return r["name"]

        def pause_restore(mgr):
            entered = threading.Event()
            proceed = threading.Event()
            orig = mgr._safe_extract_zip

            def blocking(zp, dest):
                orig(zp, dest)
                entered.set()
                proceed.wait(8)

            mgr._safe_extract_zip = blocking
            return entered, proceed, orig

        def cleanup(mgr):
            try:
                if mgr.proc is not None and mgr._proc_alive():
                    mgr.stop(timeout=3)
                if mgr.proc is not None and mgr._proc_alive():
                    mgr.proc.kill()
            except Exception:
                pass

        def scenario(name, fn):
            mgr = reset_env()
            try:
                res = fn(mgr)
                results.append(dict(res, scenario=name))
            except Exception as e:
                results.append({"scenario": name, "error": f"{type(e).__name__}: {e}",
                                "trace": traceback.format_exc()[-800:]})
            finally:
                cleanup(mgr)

        # 1) restore in progress + concurrent start
        def s_start(mgr):
            bk = make_backup(mgr)
            entered, proceed, orig = pause_restore(mgr)
            box = {}

            def run_restore():
                try:
                    box["res"] = mgr.restore_backup(bk)
                except Exception as e:
                    box["exc"] = f"{type(e).__name__}: {e}"

            th = threading.Thread(target=run_restore)
            th.start()
            assert entered.wait(6), "restore never reached barrier"
            start_res = mgr.start(2)
            proc_alive = mgr._proc_alive()
            proceed.set()
            th.join(10)
            world_after = (srv / "world" / "level.dat").read_bytes() if (srv / "world" / "level.dat").exists() else None
            violations = []
            if start_res.get("ok") is True:
                violations.append("start 在恢复进行中被允许并成功启动")
            if start_res.get("ok") is True and start_res.get("code") != "busy":
                violations.append("并发 start 未返回 busy 语义")
            if proc_alive:
                violations.append("恢复期间产生了存活进程")
            if not box.get("res", {}).get("ok"):
                violations.append(f"恢复未成功/异常: {box}")
            if world_after != b"from_backup":
                violations.append(f"世界结果不符: {world_after!r}")
            return {"violations": violations, "start": start_res, "restore": box,
                    "proc_alive_during": proc_alive, "world_after": repr(world_after)}

        # 2) restore in progress + concurrent select_instance (切换实例)
        def s_select(mgr):
            bk = make_backup(mgr)
            entered, proceed, orig = pause_restore(mgr)
            box = {}

            def run_restore():
                try:
                    box["res"] = mgr.restore_backup(bk)
                except Exception as e:
                    box["exc"] = f"{type(e).__name__}: {e}"

            th = threading.Thread(target=run_restore)
            th.start()
            assert entered.wait(6), "restore never reached barrier"
            sel_res = mgr.select_instance("other")
            proceed.set()
            th.join(10)
            active = json.loads(inst_file.read_text(encoding="utf-8")).get("active")
            world_after = (srv / "world" / "level.dat").read_bytes() if (srv / "world" / "level.dat").exists() else None
            violations = []
            if sel_res.get("ok") is True:
                violations.append("select_instance 在恢复进行中被允许切换")
            if active != "t":
                violations.append(f"恢复期间活动实例被切换为 {active!r}")
            if not box.get("res", {}).get("ok"):
                violations.append(f"恢复未成功/异常: {box}")
            if world_after != b"from_backup":
                violations.append(f"世界结果不符: {world_after!r}")
            return {"violations": violations, "select": sel_res, "restore": box,
                    "active_after": active, "world_after": repr(world_after)}

        # 3) restore in progress + concurrent second restore
        def s_second_restore(mgr):
            bk = make_backup(mgr)
            entered, proceed, orig = pause_restore(mgr)
            box = {}

            def run_restore():
                try:
                    box["res"] = mgr.restore_backup(bk)
                except Exception as e:
                    box["exc"] = f"{type(e).__name__}: {e}"

            th = threading.Thread(target=run_restore)
            th.start()
            assert entered.wait(6), "restore never reached barrier"
            mgr._safe_extract_zip = orig  # 第二次恢复不经过屏障
            second = mgr.restore_backup(bk)
            proceed.set()
            th.join(10)
            violations = []
            if second.get("ok") is True:
                violations.append("第二次 restore 在第一次恢复进行中被允许成功")
            if not box.get("res", {}).get("ok"):
                violations.append(f"第一次恢复未成功/异常: {box}")
            world_after = (srv / "world" / "level.dat").read_bytes() if (srv / "world" / "level.dat").exists() else None
            if world_after != b"from_backup":
                violations.append(f"世界结果不符: {world_after!r}")
            return {"violations": violations, "second": second, "restore": box,
                    "world_after": repr(world_after)}

        # 4) restore in progress + concurrent delete source backup
        def s_delete_backup(mgr):
            bk = make_backup(mgr)
            entered, proceed, orig = pause_restore(mgr)
            box = {}

            def run_restore():
                try:
                    box["res"] = mgr.restore_backup(bk)
                except Exception as e:
                    box["exc"] = f"{type(e).__name__}: {e}"

            th = threading.Thread(target=run_restore)
            th.start()
            assert entered.wait(6), "restore never reached barrier"
            dele = mgr.delete_backup(bk)
            proceed.set()
            th.join(10)
            violations = []
            if dele.get("ok") is True:
                violations.append("delete_backup 在恢复进行中被允许删除源备份")
            if not (srv / "backups" / bk).exists():
                violations.append("恢复进行中源备份被删除")
            if not box.get("res", {}).get("ok"):
                violations.append(f"恢复未成功/异常: {box}")
            return {"violations": violations, "delete": dele, "restore": box,
                    "source_exists": (srv / "backups" / bk).exists()}

        for name, fn in [("start_during_restore", s_start),
                         ("select_during_restore", s_select),
                         ("second_restore_during_restore", s_second_restore),
                         ("delete_source_during_restore", s_delete_backup)]:
            scenario(name, fn)

        print(json.dumps(results, ensure_ascii=False, indent=2))
        bad = [r for r in results if r.get("error") or r.get("violations")]
        if bad:
            print(f"\nCONCURRENCY COUNTEREXAMPLE REPRODUCED ({len(bad)}/{len(results)} scenarios)")
            sys.exit(1)
        print("\nCONCURRENCY GATE TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
