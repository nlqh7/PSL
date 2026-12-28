# -*- coding: utf-8 -*-
"""停止状态机与假成功回归测试（独立临时副本，不接触真实目录/后端）。

覆盖审计项：
- T2：stopping 状态/进程存活必须被 is_running 与恢复等危险操作视为活跃
- T3：停止过程抛错或进程仍存活时 stop() 必须返回 ok=False、保留运行状态，不能假报已停止

运行：python tests/test_stop_state.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class AliveProc:
    """模拟仍未退出的服务端进程；stop 的写 stdin/wait 均可能失败。"""
    def __init__(self, pid=424242, stdin_raises=True, wait_raises=True, kill_raises=False):
        self.pid = pid
        self.stdin_raises = stdin_raises
        self.wait_raises = wait_raises
        self.kill_raises = kill_raises

        outer = self

        class _Stdin:
            def write(self, data):
                if outer.stdin_raises:
                    raise OSError("stdin broken")

            def flush(self):
                pass

        self.stdin = _Stdin()

    def poll(self):
        return None

    def wait(self, timeout=None):
        if self.wait_raises:
            raise OSError("wait failed")
        raise AssertionError("alive process should not return from wait")

    def kill(self):
        if self.kill_raises:
            raise OSError("kill failed")


class KillableProc:
    """模拟首次等待超时、被 kill 后退出成功的进程。"""
    def __init__(self, pid=424243):
        self.pid = pid
        self.killed = False
        self.wait_calls = 0

        class _Stdin:
            def write(self, data):
                pass

            def flush(self):
                pass

        self.stdin = _Stdin()

    def poll(self):
        return 0 if self.killed else None

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self.wait_calls == 1:
            raise subprocess.TimeoutExpired(cmd="java", timeout=timeout or 1)
        return 0

    def kill(self):
        self.killed = True


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_stop_unit_"))
    try:
        iso = tmp / "app"
        shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
        data = tmp / "srv"
        (data / "mods").mkdir(parents=True)
        (iso / "settings.json").write_text(json.dumps({
            "http_port": 17998, "server_dir": str(data), "client_mods_dir": str(data / "client_mods"),
            "java_path": "unused-java", "launch_arg_file": "args.txt",
        }, ensure_ascii=False), encoding="utf-8")
        (iso / "instances.json").write_text(json.dumps({
            "active": "t",
            "list": [{
                "id": "t", "name": "stop-unit", "dir": str(data),
                "client_mods_dir": str(data / "client_mods"), "mem_mode": "manual", "mem_gb": 2,
                "backup_interval_min": 0, "backup_keep": 10, "launch_arg_file": "",
            }],
        }, ensure_ascii=False), encoding="utf-8")
        sys.path.insert(0, str(iso))
        from server.manager import ServerManager
        from server import config as scfg

        mgr = ServerManager()

        # T2: stopping + live process must count as active and block restore
        fake = AliveProc()
        mgr.proc = fake
        mgr.status = "stopping"
        assert mgr.is_running() is True, "stopping must count as running/active"
        r = mgr.restore_backup("any.zip")
        assert r.get("ok") is False and "停止" in r.get("error", ""), r
        assert mgr.status == "stopping", "restore guard must not change state"

        # T3 (a): wait/stdin errors while process remains alive -> ok=False, still running
        mgr.proc = fake
        mgr.status = "running"
        mgr.last_error = ""
        scfg.STATE_FILE.write_text(json.dumps({"pid": fake.pid, "started_at": time.time()}), encoding="utf-8")
        res = mgr.stop(timeout=1)
        assert res.get("ok") is False, res
        assert res.get("alive") is True, res
        assert mgr.status == "running", mgr.status
        assert mgr.proc is fake and mgr._proc_alive(), "live proc must be kept"
        assert "停止失败" in (mgr.last_error or ""), mgr.last_error
        assert scfg.STATE_FILE.exists(), "state file must not be cleared on failed stop"

        # T3 (b): graceful timeout + kill also fails -> still ok=False, status restored
        badkill = AliveProc(pid=424244, stdin_raises=False, wait_raises=False, kill_raises=True)

        def _timeout_wait(timeout=None):
            raise subprocess.TimeoutExpired(cmd="java", timeout=timeout or 1)

        badkill.wait = _timeout_wait
        mgr.proc = badkill
        mgr.status = "starting"
        res2 = mgr.stop(timeout=1)
        assert res2.get("ok") is False and mgr.status == "starting", (res2, mgr.status)
        assert mgr.proc is badkill

        # T3 (c): timeout then kill succeeds and process confirmed dead -> ok=True + warning, state cleared
        kp = KillableProc()
        mgr.proc = kp
        mgr.status = "running"
        mgr.last_error = ""
        scfg.STATE_FILE.write_text(json.dumps({"pid": kp.pid, "started_at": time.time()}), encoding="utf-8")
        res3 = mgr.stop(timeout=1)
        assert res3.get("ok") is True and res3.get("warning"), res3
        assert mgr.status == "stopped" and mgr.proc is None, (mgr.status, mgr.proc)
        assert not scfg.STATE_FILE.exists(), "state file must be cleared after confirmed stop"
        assert mgr.last_error == "", mgr.last_error

        # stop when nothing runs is idempotent success
        res4 = mgr.stop()
        assert res4.get("ok") is True and "没有运行" in res4.get("msg", ""), res4

        # process identity: reattach must reject other-instance state and PID reuse
        scfg.STATE_FILE.write_text(json.dumps({
            "pid": os.getpid(), "started_at": time.time(), "instance_id": "other-instance",
        }), encoding="utf-8")
        m2 = ServerManager()
        assert m2.proc is None and m2.status == "stopped", (m2.proc, m2.status)
        assert "未接管" in (m2.last_error or ""), m2.last_error
        assert not scfg.STATE_FILE.exists(), "mismatched state record must be cleared"

        scfg.STATE_FILE.write_text(json.dumps({
            "pid": os.getpid(), "started_at": time.time(), "instance_id": "t", "create_time": 123,
        }), encoding="utf-8")
        m3 = ServerManager()
        assert m3.proc is None and "复用" in (m3.last_error or ""), (m3.proc, m3.last_error)
        assert not scfg.STATE_FILE.exists()

        from server import manager as mmod
        real_ct = mmod._proc_create_time(os.getpid())
        if real_ct:
            scfg.STATE_FILE.write_text(json.dumps({
                "pid": os.getpid(), "started_at": time.time(), "instance_id": "t", "create_time": real_ct,
            }), encoding="utf-8")
            m4 = ServerManager()
            assert m4.proc is not None and m4.status == "running", (m4.proc, m4.status)
            assert getattr(m4.proc, "create_time", None) == real_ct
            m4.proc = None
            m4._clear_state()

        # running instance identity fields are frozen; non-identity fields remain editable
        mgr.proc = AliveProc()
        mgr.status = "running"
        r_freeze = mgr.update_instance("t", {"dir": str(tmp / "other_dir")})
        assert r_freeze.get("ok") is False and "不能修改" in r_freeze.get("error", ""), r_freeze
        assert scfg._load_instances()["list"][0]["dir"] == str(data)
        r_name = mgr.update_instance("t", {"name": "renamed while running"})
        assert r_name.get("ok") is True, r_name
        assert scfg._load_instances()["list"][0]["name"] == "renamed while running"

        print("STOP STATE TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
