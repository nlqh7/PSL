# -*- coding: utf-8 -*-
"""自动备份调度与配置持久化回归测试（独立临时副本，不接触真实目录/后端）。

覆盖审计项：
- T1：auto_backup_tick 正确调用 create_backup(tag="auto")，到点会真实生成 auto-*.zip；失败可观测
- T4：损坏的 settings.json / instances.json 不被静默默认值覆盖，而是隔离保留并记录问题；写入原子化

运行：python tests/test_config_and_backup.py
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class FakeStdin:
    def __init__(self, logpath):
        self.logpath = logpath

    def write(self, data):
        for line in data.decode("utf-8", "replace").splitlines():
            cmd = line.strip()
            if cmd == "save-off":
                self._append("[12:00:00] [Server thread/INFO]: Automatic saving is now disabled")
            elif cmd == "save-all flush":
                self._append("[12:00:00] [Server thread/INFO]: Saved the world")
            elif cmd == "save-on":
                self._append("[12:00:00] [Server thread/INFO]: Automatic saving is now enabled")

    def flush(self):
        pass

    def _append(self, text):
        with open(self.logpath, "a", encoding="utf-8") as f:
            f.write(text + "\n")


class LiveProc:
    """模拟运行中的服务端：存活 + 能响应 save-off/save-all flush/save-on 日志确认。"""
    pid = 909090

    def __init__(self, logpath):
        self.stdin = FakeStdin(logpath)

    def poll(self):
        return None


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_cfg_unit_"))
    try:
        iso = tmp / "app"
        shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
        data = tmp / "srv"
        (data / "mods").mkdir(parents=True)
        (data / "world").mkdir()
        (data / "world" / "level.dat").write_bytes(b"live")
        (data / "logs").mkdir()
        (data / "logs" / "latest.log").write_text("", encoding="utf-8")

        # T4: corrupt config files must be quarantined with original bytes, never silently overwritten
        corrupt_settings = b"{ this is not valid json"
        corrupt_instances = b'{"active": "t", "list": ['
        (iso / "settings.json").write_bytes(corrupt_settings)
        (iso / "instances.json").write_bytes(corrupt_instances)
        sys.path.insert(0, str(iso))
        from server import config as scfg
        from server.manager import ServerManager

        mgr = ServerManager()
        inst = mgr.inst()
        assert inst.get("id") == "default", inst
        assert not scfg.SETTINGS_FILE.exists(), "corrupt settings.json must not be overwritten with defaults"
        assert not scfg.INSTANCES_FILE.exists(), "corrupt instances.json must not be overwritten with defaults"
        q_settings = list(iso.glob("settings.corrupt-*.json"))
        q_inst = list(iso.glob("instances.corrupt-*.json"))
        assert len(q_settings) == 1 and q_settings[0].read_bytes() == corrupt_settings, q_settings
        assert len(q_inst) == 1 and q_inst[0].read_bytes() == corrupt_instances, q_inst
        issues = scfg.config_issues()
        assert {x["file"] for x in issues} >= {"settings.json", "instances.json"}, issues
        assert any(x["quarantined"] for x in issues), issues

        # invalid shape (empty list) is also quarantined, not treated as valid
        (iso / "instances.json").write_text('{"active":"x","list":[]}', encoding="utf-8")
        _ = mgr.inst()
        assert not scfg.INSTANCES_FILE.exists()
        assert len(list(iso.glob("instances.corrupt-*.json"))) == 2

        # atomic writes for valid config; no temp files left behind
        valid_settings = {
            "http_port": 17997, "server_dir": str(data), "client_mods_dir": str(data / "client_mods"),
            "java_path": "unused-java", "launch_arg_file": "args.txt",
        }
        scfg.save_settings(valid_settings)
        assert json.loads(scfg.SETTINGS_FILE.read_text(encoding="utf-8"))["http_port"] == 17997
        valid_instances = {
            "active": "t",
            "list": [{
                "id": "t", "name": "auto-backup", "dir": str(data),
                "client_mods_dir": str(data / "client_mods"), "mem_mode": "manual", "mem_gb": 2,
                "backup_interval_min": 1, "backup_keep": 10, "launch_arg_file": "",
                "last_auto_backup": 0,
            }],
        }
        scfg._save_instances(valid_instances)
        assert scfg._load_instances()["list"][0]["id"] == "t"
        assert not list(iso.glob("*.tmp-*")), "temp config files left behind"

        # T1: due auto backup must actually create auto-*.zip and persist last_auto_backup
        mgr = ServerManager()
        mgr.proc = LiveProc(data / "logs" / "latest.log")
        mgr.status = "running"
        res = mgr.auto_backup_tick()
        assert res.get("ok") is True and str(res.get("name", "")).startswith("auto-"), res
        assert (data / "backups" / res["name"]).exists(), "auto backup zip missing"
        assert mgr.auto_backup_error == "", mgr.auto_backup_error
        saved = json.loads((iso / "instances.json").read_text(encoding="utf-8"))
        assert saved["list"][0]["last_auto_backup"] > 0, saved
        # not due yet -> skipped, no second zip
        res2 = mgr.auto_backup_tick()
        assert res2.get("ok") is True and res2.get("skipped") == "not_due", res2
        assert len(list((data / "backups").glob("auto-*.zip"))) == 1

        # failure is returned and recorded (not swallowed as success)
        shutil.rmtree(data / "world")
        valid_instances["list"][0]["last_auto_backup"] = 0
        scfg._save_instances(valid_instances)
        res3 = mgr.auto_backup_tick()
        assert res3.get("ok") is False and "world" in str(res3.get("error", "")), res3
        assert "自动备份失败" in mgr.auto_backup_error, mgr.auto_backup_error
        # not running -> skipped
        mgr.status = "stopped"
        mgr.proc = None
        res4 = mgr.auto_backup_tick()
        assert res4.get("ok") is True and res4.get("skipped") == "not_running", res4

        print("CONFIG & AUTO-BACKUP TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
