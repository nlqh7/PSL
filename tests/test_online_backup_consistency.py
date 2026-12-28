# -*- coding: utf-8 -*-
"""运行中在线备份一致性验证（事件屏障 + 模拟服务端；独立临时副本，不使用真实世界/后端）。

核心问题：当前 create_backup 在服务器运行时直接遍历活跃 world，若服务端同时在保存新数据，
ZIP 会混合不同版本文件。验证项：
1. 正常在线备份：必须按 save-off -> save-all flush -> save-on 顺序确认，且 ZIP 内所有文件同一版本
2. 服务端无视 save-off 在复制期间改写文件：必须检测到变化并放弃备份，不假报成功
3. save-off 无确认：不得继续备份；必须尝试 save-on，避免自动保存停留在关闭状态
4. save-all flush 无确认：不得继续备份；必须恢复 save-on
5. save-on 无确认：不得报成功；必须记录 auto_save_issue
6. 无法发送控制台指令（重挂进程/无 stdin）：拒绝在线备份
7. save-all flush 期间服务端进程退出：干净失败，不残留半成品

运行：python tests/test_online_backup_consistency.py
退出码 0 表示全部安全；非 0 表示复现反例。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
V1 = b"version1-data"
V2 = b"version2-data-longer"


def write(path, text):
    path.write_text(text, encoding="utf-8")


class FakeStdin:
    def __init__(self, server):
        self.server = server
        self.buf = ""

    def write(self, data):
        self.buf += data.decode("utf-8", "replace")
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self.server.on_command(line.strip())

    def flush(self):
        pass


class FakeMC:
    """模拟 Minecraft 服务端控制台与自动保存行为。"""

    def __init__(self, world, log_file, honor_save_off=True, respond_save_off=True,
                 respond_save_all=True, respond_save_on=True, die_on_save_all=False):
        self.world = world
        self.log_file = log_file
        self.honor_save_off = honor_save_off
        self.respond_save_off = respond_save_off
        self.respond_save_all = respond_save_all
        self.respond_save_on = respond_save_on
        self.die_on_save_all = die_on_save_all
        self.pid = 777001
        self.alive = True
        self.auto_save = True
        self.version = V1
        self.commands = []
        self.stdin = FakeStdin(self)
        write(log_file, "")

    def poll(self):
        return None if self.alive else 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.alive = False

    def log(self, msg):
        with open(self.log_file, "a", encoding="utf-8") as f:
            f.write(msg + "\n")

    def on_command(self, cmd):
        self.commands.append(cmd)
        if cmd == "save-off":
            self.auto_save = False
            if self.respond_save_off:
                self.log("[12:00:00] [Server thread/INFO]: Automatic saving is now disabled")
        elif cmd == "save-all flush":
            if self.die_on_save_all:
                self.alive = False
                return
            if self.respond_save_all:
                self.log("[12:00:00] [Server thread/INFO]: Saved the world")
        elif cmd == "save-on":
            if self.respond_save_on:
                self.auto_save = True
                self.log("[12:00:00] [Server thread/INFO]: Automatic saving is now enabled")
        elif cmd == "stop":
            self.alive = False

    def server_tick(self):
        """模拟服务端自动保存：把 world 所有文件改写为新版本。"""
        if (not self.auto_save) and self.honor_save_off:
            return False
        self.version = V2 if self.version == V1 else V1
        for name in ("level.dat", "region_a.mca", "region_b.mca"):
            (self.world / name).write_bytes(self.version)
        return True


class NoStdinProc:
    """模拟重启后重挂的 _PidOnly：进程存活但无法发送控制台指令。"""
    def __init__(self):
        self.pid = 777002
        self.stdin = None

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_online_"))
    results = []
    try:
        iso = tmp / "app"
        shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
        srv = tmp / "srv"
        world = srv / "world"
        world.mkdir(parents=True)
        (srv / "mods").mkdir()
        (srv / "logs").mkdir()
        for name in ("level.dat", "region_a.mca", "region_b.mca"):
            (world / name).write_bytes(V1)
        write(srv / "server.properties", "level-name=world\nserver-port=25565\n")
        write(srv / "eula.txt", "eula=true\n")
        write(srv / "args.txt", "-p x\n")
        write(iso / "settings.json", json.dumps({
            "http_port": 17994, "server_dir": str(srv), "client_mods_dir": str(srv / "client_mods"),
            "java_path": "unused", "launch_arg_file": "args.txt",
        }, ensure_ascii=False))
        write(iso / "instances.json", json.dumps({
            "active": "t",
            "list": [{
                "id": "t", "name": "online-test", "pack": "", "mc": "1.21.1", "loader": "",
                "dir": str(srv), "client_mods_dir": "", "port": 25565, "icon": "gear",
                "mem_mode": "manual", "mem_gb": 2, "backup_interval_min": 0, "backup_keep": 10,
                "pre_start": "", "post_stop": "", "launch_arg_file": "args.txt",
            }],
        }, ensure_ascii=False))

        sys.path.insert(0, str(iso))
        from server.manager import ServerManager

        def reset():
            shutil.rmtree(srv / "backups", ignore_errors=True)
            for name in ("level.dat", "region_a.mca", "region_b.mca"):
                (world / name).write_bytes(V1)
            write(srv / "logs" / "latest.log", "")
            for f in (srv / "restore_journal.json", srv / "backup_quiesce.flag",
                      iso / "runtime_state.json", srv / "runtime_state.json"):
                if f.exists():
                    f.unlink()
            return ServerManager()

        def inspect_zip(name):
            p = srv / "backups" / name
            with zipfile.ZipFile(p) as z:
                contents = {n: z.read(n) for n in z.namelist()
                            if n in ("world/level.dat", "world/region_a.mca", "world/region_b.mca")}
            return contents, len(set(contents.values()))

        def cleanup(mgr):
            try:
                if mgr is not None and mgr.proc is not None:
                    try:
                        mgr.proc.kill()
                    except Exception:
                        pass
            except Exception:
                pass

        def run_scenario(name, setup_fake, expect_mode, patch_zip=True, use_no_stdin=False):
            mgr = reset()
            violations = []
            evidence = {}
            try:
                fake = NoStdinProc() if use_no_stdin else setup_fake()
                if not use_no_stdin:
                    fake.log_file = srv / "logs" / "latest.log"
                    fake.world = world
                    if not (srv / "logs" / "latest.log").exists():
                        write(srv / "logs" / "latest.log", "")
                mgr.proc = fake
                mgr.status = "running"
                mgr.started_at = time.time()
                if hasattr(mgr, "save_response_timeout"):
                    mgr.save_response_timeout = 0.35
                paused = threading.Event()
                release = threading.Event()
                tick_state = {"done": False}
                orig_write = zipfile.ZipFile.write

                def hooked_write(self, filename, arcname=None, compress_type=None, compresslevel=None):
                    res = orig_write(self, filename, arcname, compress_type, compresslevel)
                    if patch_zip and not tick_state["done"]:
                        tick_state["done"] = True
                        paused.set()
                        release.wait(5)
                    return res

                zipfile.ZipFile.write = hooked_write
                box = {}

                def run_backup():
                    try:
                        box["res"] = mgr.create_backup(tag="manual")
                    except Exception as e:
                        box["exc"] = f"{type(e).__name__}: {e}"

                th = threading.Thread(target=run_backup)
                th.start()
                if patch_zip:
                    # 如果走到 ZIP 写入，会在写完第一个文件后停在这里；等待屏障或超时
                    paused.wait(3)
                    if paused.is_set():
                        if not use_no_stdin:
                            fake.server_tick()
                        release.set()
                th.join(12)
                zipfile.ZipFile.write = orig_write
                res = box.get("res") or {}
                commands = list(getattr(fake, "commands", []))
                issue = getattr(mgr, "auto_save_issue", "")
                backups = sorted(p.name for p in (srv / "backups").glob("*.zip")) if (srv / "backups").exists() else []
                parts = sorted(p.name for p in (srv / "backups").glob("*.part")) if (srv / "backups").exists() else []
                flag_exists = (srv / "backup_quiesce.flag").exists()
                evidence = {"result": box, "commands": commands, "backups": backups, "parts": parts,
                            "auto_save_issue": issue, "quiesce_flag": flag_exists, "mode": expect_mode}

                if expect_mode == "success_consistent":
                    if not res.get("ok"):
                        violations.append(f"正常在线备份失败: {res}")
                    if commands[:3] != ["save-off", "save-all flush", "save-on"]:
                        violations.append(f"未按 save-off/save-all flush/save-on 顺序执行: {commands}")
                    if flag_exists:
                        violations.append("正常完成后 backup_quiesce.flag 未清理")
                    if backups:
                        contents, nvers = inspect_zip(backups[-1])
                        evidence["zip_versions"] = nvers
                        if nvers != 1 or len(contents) != 3:
                            violations.append(f"在线备份 ZIP 不是同一版本快照: versions={nvers}, files={list(contents)}")
                    else:
                        violations.append("没有生成备份文件")
                elif expect_mode == "refuse_inconsistent":
                    if res.get("ok"):
                        violations.append(f"服务端无视 save-off 继续写时仍报告备份成功: {res}")
                    if commands[:2] != ["save-off", "save-all flush"] or "save-on" not in commands:
                        violations.append(f"未执行静默/恢复序列: {commands}")
                    if backups:
                        violations.append(f"不一致备份被保留: {backups}")
                    if issue:
                        violations.append(f"save-on 已确认却仍记录 issue: {issue}")
                    if flag_exists:
                        violations.append("save-on 已确认后 backup_quiesce.flag 未清理")
                elif expect_mode in ("quiesce_failed", "save_all_failed", "server_died"):
                    if res.get("ok"):
                        violations.append(f"{expect_mode} 情况下仍报告备份成功: {res}")
                    if backups:
                        violations.append(f"失败后仍留下备份文件: {backups}")
                    if "save-off" not in commands:
                        violations.append(f"未发送 save-off: {commands}")
                    if expect_mode != "server_died":
                        if "save-on" not in commands:
                            violations.append(f"失败后未发送 save-on: {commands}")
                        if issue:
                            violations.append(f"save-on 已确认却记录 issue: {issue}")
                        if flag_exists:
                            violations.append("save-on 已确认后 backup_quiesce.flag 未清理")
                    else:
                        if issue:
                            violations.append(f"进程已退出不应留下持久 auto_save_issue: {issue}")
                        if flag_exists:
                            violations.append("进程退出后 backup_quiesce.flag 未清理")
                elif expect_mode == "save_on_failed":
                    if res.get("ok"):
                        violations.append(f"save-on 未确认时仍报告备份成功: {res}")
                    if commands.count("save-on") < 2:
                        violations.append(f"save-on 未确认但未重试: {commands}")
                    if backups:
                        violations.append(f"save-on 失败后仍保留备份文件: {backups}")
                    if not issue:
                        violations.append("save-on 失败未记录 auto_save_issue")
                    if not flag_exists:
                        violations.append("save-on 失败未保留 backup_quiesce.flag 供重启识别")
                elif expect_mode == "no_stdin":
                    if res.get("ok"):
                        violations.append(f"无法发送控制台指令时仍报告备份成功: {res}")
                    if backups:
                        violations.append(f"无法确认保存状态却生成备份: {backups}")
                    if commands:
                        violations.append(f"不应发送任何命令: {commands}")
                    if flag_exists:
                        violations.append("无法在线备份时不应写入 backup_quiesce.flag")
                if parts:
                    violations.append(f"残留 .part 临时文件: {parts}")
            except Exception as e:
                import traceback
                violations.append(f"scenario exception: {type(e).__name__}: {e}")
                evidence["trace"] = traceback.format_exc()[-800:]
            finally:
                try:
                    zipfile.ZipFile.write = orig_write
                except Exception:
                    pass
                cleanup(mgr)
            results.append({"scenario": name, **evidence, "violations": violations})

        run_scenario(
            "1_online_success_quiesced",
            lambda: FakeMC(world, srv / "logs" / "latest.log"),
            "success_consistent",
        )
        run_scenario(
            "2_server_ignores_save_off_mutates_during_copy",
            lambda: FakeMC(world, srv / "logs" / "latest.log", honor_save_off=False),
            "refuse_inconsistent",
        )
        run_scenario(
            "3_save_off_not_confirmed",
            lambda: FakeMC(world, srv / "logs" / "latest.log", respond_save_off=False),
            "quiesce_failed",
        )
        run_scenario(
            "4_save_all_flush_not_confirmed",
            lambda: FakeMC(world, srv / "logs" / "latest.log", respond_save_all=False),
            "save_all_failed",
        )
        run_scenario(
            "5_save_on_not_confirmed",
            lambda: FakeMC(world, srv / "logs" / "latest.log", respond_save_on=False),
            "save_on_failed",
        )
        run_scenario(
            "6_reattached_no_stdin_refuses_online_backup",
            None,
            "no_stdin",
            patch_zip=False,
            use_no_stdin=True,
        )
        run_scenario(
            "7_server_dies_during_save_all",
            lambda: FakeMC(world, srv / "logs" / "latest.log", die_on_save_all=True),
            "server_died",
        )

        # 8. backend crash during quiesce leaves marker; reattach with live process surfaces issue
        reset()
        flag = srv / "backup_quiesce.flag"
        write(flag, "interrupted quarantine\n")
        from server import manager as mmod
        real_ct = mmod._proc_create_time(os.getpid())
        st_data = {"pid": os.getpid(), "started_at": time.time(), "instance_id": "t"}
        if real_ct:
            st_data["create_time"] = real_ct
        write(iso / "runtime_state.json", json.dumps(st_data))
        m2 = ServerManager()
        v8 = []
        if m2.proc is None or m2.status != "running":
            v8.append("重挂存活进程失败，无法验证保护标记")
        if "上次在线备份" not in (m2.auto_save_issue or ""):
            v8.append(f"重挂时未提示自动保存可能关闭: {m2.auto_save_issue!r}")
        if not flag.exists():
            v8.append("进程仍存活时保护标记被错误清理")
        results.append({"scenario": "8_reattach_surfaces_interrupted_quiesce",
                        "commands": [], "auto_save_issue": m2.auto_save_issue,
                        "quiesce_flag": flag.exists(), "violations": v8})
        m2.proc = None
        try:
            (iso / "runtime_state.json").unlink(missing_ok=True)
            flag.unlink(missing_ok=True)
        except Exception:
            pass

        print(json.dumps(results, ensure_ascii=False, indent=2))
        bad = [r for r in results if r.get("violations")]
        if bad:
            print(f"\nONLINE BACKUP COUNTEREXAMPLE REPRODUCED ({len(bad)}/{len(results)} scenarios)")
            sys.exit(1)
        print("\nONLINE BACKUP CONSISTENCY TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
