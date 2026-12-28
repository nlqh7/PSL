# -*- coding: utf-8 -*-
"""server.properties 读写与文件大小工具。"""
import os
import re
import threading
from pathlib import Path
from .config import _atomic_write_text

_PROPS_LOCK = threading.RLock()
_KEY_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


def _clean_prop_value(v) -> str:
    # 过滤换行与不可见控制字符，杜绝 motd 等值里塞 \n 向 server.properties 注入任意键
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str("" if v is None else v))
    return s.strip()


def read_props(server_dir: Path):
    p = server_dir / "server.properties"
    out = {}
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def write_props(server_dir: Path, updates: dict):
    p = server_dir / "server.properties"
    clean = {}
    for k, v in (updates or {}).items():
        ks = str(k or "").strip()
        if _KEY_RE.match(ks):
            clean[ks] = _clean_prop_value(v)
    with _PROPS_LOCK:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines() if p.exists() else []
        done = set()
        new_lines = []
        for line in lines:
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                k = line.split("=", 1)[0].strip()
                if k in clean:
                    new_lines.append(f"{k}={clean[k]}")
                    done.add(k)
                    continue
            new_lines.append(line)
        for k, v in clean.items():
            if k not in done:
                new_lines.append(f"{k}={v}")
        _atomic_write_text(p, "\n".join(new_lines) + "\n")
        return read_props(server_dir)


def dir_size(path: Path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def human_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
