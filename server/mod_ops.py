# -*- coding: utf-8 -*-
"""PCL 风模组行操作：定位具体 jar 所在目录、移入 Windows 回收站（可恢复，绝不静默硬删）。"""
import ctypes
import os
import subprocess
from ctypes import wintypes
from pathlib import Path


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def send_to_recycle_bin(path: Path):
    """调用 SHFileOperationW(FO_DELETE + FOF_ALLOWUNDO)。返回 (ok, detail)。"""
    if os.name != "nt":
        return False, "回收站删除仅支持 Windows"
    p = Path(path).resolve()
    if not p.is_file():
        return False, "文件不存在"
    src = str(p) + "\x00\x00"  # 双 NUL 结尾列表
    fo = SHFILEOPSTRUCTW()
    fo.hwnd = None
    fo.wFunc = 3  # FO_DELETE
    fo.pFrom = src
    fo.pTo = None
    # FOF_SILENT(0x4) | FOF_NOCONFIRMATION(0x10) | FOF_ALLOWUNDO(0x40) | FOF_NOERRORUI(0x400)
    fo.fFlags = 0x04 | 0x10 | 0x40 | 0x400
    fo.fAnyOperationsAborted = False
    fo.hNameMappings = None
    fo.lpszProgressTitle = None
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(fo))
    if res != 0:
        return False, f"回收站操作失败（代码 0x{res:08X}），原文件未删除"
    if fo.fAnyOperationsAborted:
        return False, "操作被中止，原文件未删除"
    if p.exists():
        return False, "文件仍在原位置（可能正被占用）"
    return True, "已移入 Windows 回收站（可恢复）"


def _mod_target_dir(mgr, disabled=False):
    sd = mgr.server_dir().resolve()
    base = (sd / ("mods_disabled" if disabled else "mods")).resolve()
    root = sd.resolve()
    if base != root and root in base.parents:
        return base
    raise ValueError("模组目录解析越出实例目录")


def _resolve_mod_file(mgr, filename, disabled=False):
    fn = str(filename or "").strip()
    if not fn or fn != os.path.basename(fn) or "/" in fn or "\\" in fn or "\x00" in fn:
        raise ValueError("模组文件名不合法")
    if not fn.lower().endswith(".jar"):
        raise ValueError("只允许操作 .jar 模组文件")
    base = _mod_target_dir(mgr, disabled)
    target = (base / fn).resolve()
    if target.parent != base:
        raise ValueError("模组文件路径越出模组目录")
    if not target.is_file():
        raise ValueError(f"找不到模组文件：{fn}")
    return target


def open_mod_location(mgr, data):
    try:
        target = _resolve_mod_file(mgr, data.get("filename"), bool(data.get("disabled")))
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    opener = data.get("_opener")
    try:
        if callable(opener):
            opener(target)
        elif os.name == "nt":
            subprocess.Popen(["explorer.exe", f"/select,{target}"], creationflags=0x08000000)
        else:
            subprocess.Popen(["xdg-open", str(target.parent)])
        return {"ok": True, "path": str(target)}
    except Exception as e:
        return {"ok": False, "error": f"打开文件夹失败：{e}"}


def delete_mod_recycle(mgr, data):
    """仅在服务端停止时移入回收站；保留实例互斥门控防止与启动并发。"""
    ok_op, err_op = mgr._begin_op("delete_mod")
    if not ok_op:
        return {"ok": False, "code": "busy", "error": err_op}
    try:
        mgr._refresh()
        if mgr.status in ("running", "starting", "stopping") or mgr.is_running():
            return {"ok": False, "error": "服务器正在运行或启动中，不能删除模组；请先停止服务器"}
        try:
            target = _resolve_mod_file(mgr, data.get("filename"), bool(data.get("disabled")))
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        fn = target.name
        sender = data.get("_recycler") or send_to_recycle_bin
        ok, detail = sender(target)
        if not ok:
            return {"ok": False, "error": detail}
        return {"ok": True, "filename": fn, "detail": detail, "recyclable": True}
    finally:
        mgr._end_op()
