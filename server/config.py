# -*- coding: utf-8 -*-
"""路径、设置与实例记录的持久化。"""
import json, os, time, re, threading
from pathlib import Path
from collections import deque

BASE = Path(__file__).resolve().parent.parent
STATIC = BASE / "static"
SETTINGS_FILE = BASE / "settings.json"
STATE_FILE = BASE / "runtime_state.json"
LOG_DIR = BASE / "logs"
LOG_DIR.mkdir(exist_ok=True)
INSTANCES_FILE = BASE / "instances.json"

DEFAULT_SERVERS_ROOT = Path.home() / "Documents" / "PSL" / "Servers"
DEFAULT_SETTINGS = {
    "http_port": 17890,
    "server_dir": str(DEFAULT_SERVERS_ROOT / "MyServer"),
    "client_mods_dir": "",
    "java_path": "",
    "launch_arg_file": "",
    "auto_clean_before_start": True,
}
EDITABLE_PROPS = [
    "motd", "server-port", "online-mode", "max-players", "difficulty",
    "view-distance", "simulation-distance", "white-list", "enforce-whitelist",
    "pvp", "allow-flight", "spawn-protection", "enforce-secure-profile",
    "gamemode", "hardcore", "enable-command-block", "allow-nether",
]
def now_str(ts=None):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


_CONFIG_LOCK = threading.RLock()
_CONFIG_ISSUES = []


def config_issues():
    """本进程启动以来检测到的配置损坏/隔离记录（只读副本）。"""
    return [dict(x) for x in _CONFIG_ISSUES]


def _quarantine_corrupt(path, error):
    """损坏的配置不静默覆盖：移到带时间戳的隔离文件并记录问题。"""
    dst = None
    try:
        ts = time.strftime("%Y%m%d-%H%M%S")
        cand = path.with_name(f"{path.stem}.corrupt-{ts}{path.suffix}")
        n = 1
        while cand.exists():
            cand = path.with_name(f"{path.stem}.corrupt-{ts}-{n}{path.suffix}")
            n += 1
        os.replace(str(path), str(cand))
        dst = cand
    except Exception:
        dst = None
    _CONFIG_ISSUES.append({"file": path.name, "quarantined": dst.name if dst else None,
                           "error": str(error), "at": now_str()})
    return dst


def _atomic_write_text(path, text):
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        os.replace(str(tmp), str(path))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass


def load_settings():
    with _CONFIG_LOCK:
        s = dict(DEFAULT_SETTINGS)
        if SETTINGS_FILE.exists():
            try:
                d = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if not isinstance(d, dict):
                    raise ValueError("settings.json 顶层不是 JSON 对象")
                s.update(d)
            except Exception as e:
                _quarantine_corrupt(SETTINGS_FILE, e)
        return s


def save_settings(s):
    with _CONFIG_LOCK:
        _atomic_write_text(SETTINGS_FILE, json.dumps(s, ensure_ascii=False, indent=2))


INSTANCES_FILE = BASE / "instances.json"
INST_FIELDS = ["name", "pack", "mc", "loader", "dir", "client_mods_dir", "port", "icon",
               "mem_mode", "mem_gb", "backup_interval_min", "backup_keep", "pre_start", "post_stop",
               "launch_arg_file"]


def _valid_instances(d):
    if not isinstance(d, dict):
        return False
    lst = d.get("list")
    if not isinstance(lst, list) or not lst:
        return False
    for x in lst:
        if not isinstance(x, dict) or not str(x.get("id") or "").strip():
            return False
        if not isinstance(x.get("dir"), str):
            return False
    return True


def _load_instances():
    with _CONFIG_LOCK:
        if INSTANCES_FILE.exists():
            try:
                d = json.loads(INSTANCES_FILE.read_text(encoding="utf-8"))
                if _valid_instances(d):
                    return d
                raise ValueError("instances.json 结构无效（缺少 list/id/dir）")
            except Exception as e:
                _quarantine_corrupt(INSTANCES_FILE, e)
        st = load_settings()
        return {"active": "default", "list": [{
            "id": "default", "name": "我的服务器", "pack": "",
            "mc": "", "loader": "",
            "dir": st.get("server_dir", ""), "client_mods_dir": st.get("client_mods_dir", ""),
            "port": 25565, "icon": "gear", "mem_mode": "manual", "mem_gb": 8,
            "backup_interval_min": 0, "backup_keep": 10, "pre_start": "", "post_stop": "",
            "last_auto_backup": 0,
        }]}


def _save_instances(d):
    with _CONFIG_LOCK:
        _atomic_write_text(INSTANCES_FILE, json.dumps(d, ensure_ascii=False, indent=2))
