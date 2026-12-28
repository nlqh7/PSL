# -*- coding: utf-8 -*-
"""系统内存、自动内存算法与内存清理（不依赖 Web 层）。"""
import os, time, subprocess
from pathlib import Path
def memory_status():
    import ctypes
    class _MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = _MS(); m.dwLength = ctypes.sizeof(_MS)
    try:
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    except Exception:
        return {"total_gb": 0, "avail_gb": 0, "load_pct": 0}
    return {"total_gb": round(m.ullTotalPhys / 1073741824, 1), "avail_gb": round(m.ullAvailPhys / 1073741824, 1), "load_pct": int(m.dwMemoryLoad)}


def auto_ram_gb(mod_count, avail_gb=None):
    """PCL2 PageSetupLaunch.GetRam 自动配置算法的等价实现（阶段分配 100% → 70% → 40% → 15%，不低于最低值）。"""
    if avail_gb is None:
        avail_gb = memory_status()["avail_gb"]
    mc = max(0, int(mod_count))
    t_min = 0.5 + mc / 150
    t1 = 1.5 + mc / 90
    t2 = 2.7 + mc / 50
    t3 = 4.5 + mc / 25
    avail = float(avail_gb); give = 0.0
    give += min(avail, t1); avail -= t1
    if avail >= 0.1:
        d = t2 - t1; give += min(avail * 0.7, d); avail -= d / 0.7
    if avail >= 0.1:
        d = t3 - t2; give += min(avail * 0.4, d); avail -= d / 0.4
    if avail >= 0.1:
        d = t3; give += min(avail * 0.15, d); avail -= d / 0.15
    return round(max(give, t_min), 1)


def clean_memory(exclude_pids=None):
    """收紧非关键进程工作集（SetProcessWorkingSetSize(-1,-1) + EmptyWorkingSet）。

    - 跳过系统关键进程/桌面窗口管理器/服务宿主/杀软保护进程与 exclude_pids（如正在运行的 MC 服务端）；
    - 按实际成功进程数返回 ok，绝不无条件 ok=True；
    - 明确说明这只是工作集页面整理，软件切回时可能短暂换页。
    """
    import ctypes
    before = memory_status()
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.SetProcessWorkingSetSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
    me = os.getpid()
    excl = {int(p) for p in (exclude_pids or []) if p}
    excl.add(me)
    protected_names = {
        "system", "registry", "memory compression", "secure system", "idle",
        "csrss.exe", "smss.exe", "wininit.exe", "winlogon.exe", "lsass.exe", "services.exe",
        "dwm.exe", "svchost.exe", "fontdrvhost.exe", "conhost.exe", "explorer.exe",
        "securityhealthservice.exe", "msmpeng.exe", "antimalware service executable",
    }
    trimmed = 0
    failed = 0
    error = ""
    try:
        cp = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, encoding="mbcs" if os.name == "nt" else "utf-8", errors="replace", timeout=10)
        if cp.returncode != 0:
            return {"ok": False, "error": f"tasklist 枚举进程失败（退出码 {cp.returncode}）",
                    "before_avail_gb": before["avail_gb"], "after_avail_gb": before["avail_gb"], "freed_mb": 0}
        out = cp.stdout or ""
        for line in out.splitlines():
            parts = [x.strip('"') for x in line.split('","')]
            if len(parts) < 5:
                continue
            name = parts[0].strip().lower()
            try:
                pid = int(parts[1])
            except Exception:
                continue
            if pid <= 4 or pid in excl or name in protected_names:
                continue
            try:
                h = k32.OpenProcess(0x0100 | 0x0400, False, pid)
                if not h:
                    failed += 1
                    continue
                try:
                    r1 = k32.SetProcessWorkingSetSize(ctypes.c_void_p(h), ctypes.c_size_t(-1), ctypes.c_size_t(-1))
                    r2 = psapi.EmptyWorkingSet(ctypes.c_void_p(h))
                    if r1 and r2:
                        trimmed += 1
                    else:
                        failed += 1
                finally:
                    k32.CloseHandle(h)
            except Exception:
                failed += 1
    except Exception as e:
        error = str(e)
    time.sleep(0.3)
    after = memory_status()
    ok = trimmed > 0 and not error
    return {"ok": ok, "freed_mb": max(0, round((after["avail_gb"] - before["avail_gb"]) * 1024)),
            "trimmed": trimmed, "failed": failed,
            "error": error if error else ("" if ok else "没有进程成功整理工作集"),
            "note": "整理的是软件当前占用的工作集页面（部分转入分页文件），软件切回时可能短暂换页；不会改动存档或文件",
            "before_avail_gb": before["avail_gb"], "after_avail_gb": after["avail_gb"],
            "load_pct": after["load_pct"], "processes": trimmed}
