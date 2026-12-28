#!/usr/bin/env python3
"""PSL · 个人服务器启动器 — Windows 便携发行包一键构建脚本（仅依赖 Python 标准库 + 本机 Roslyn csc）。

功能：
  1. 用 Roslyn 编译 desktop/ 下 5 个 C# 源文件为 MC开服台.exe（命令方块图标 + app.manifest），并附带 WebView2 托管/本机 DLL。
     - WebView2 NuGet 包优先读 %USERPROFILE%\\.nuget\\packages 缓存，缺失时从 NuGet 官方 v3 flatcontainer 下载。
  2. 组装免安装便携 Python 运行时到 <pkg>/runtime/python/（复制构建解释器的标准库运行组件 + Pillow 白名单包，不带本机第三方杂包）。
  3. 附带官方上游 fatedier/frp v0.61.1 frpc.exe（优先复用 tools/frp/frpc.exe，缺失则从 GitHub 官方 release 下载并强校验固定 SHA256）。
  4. 仅打包白名单源码与静态资源（绝不包含 data/、logs/、settings.json、instances.json、runtime_state.json 等本机运行数据）。

用法：
  python tools/build_release.py [--version 0.1.0] [--out dist-release]
  python tools/build_release.py --stage-dev-runtime   # 只把便携 Python 生成到仓库根 runtime/python（供本地开发壳优先使用）
"""
from __future__ import annotations

import argparse
import fnmatch
import glob
import hashlib
import io
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
APP_EXE_NAME = "MC开服台.exe"
APP_ICON = ROOT / "static" / "app-icon.ico"
WEBVIEW2_VERSION = "1.0.4443.33"
NETFX_REF_VERSION = "1.0.3"

FRP_VERSION = "0.61.1"
FRP_ZIP_URL = f"https://github.com/fatedier/frp/releases/download/v{FRP_VERSION}/frp_{FRP_VERSION}_windows_amd64.zip"
FRP_ZIP_SHA256 = "e0094cd0baf03d5ff9ce9739199406871ad8788cf51e766f00ad3a9e7a836f3a"
FRP_EXE_SHA256 = "d9a8cf8bc61bd5c8d57a2a4801316a18291f76d45dc5fd8aaf425bd91b57159d"

CS_SOURCES = ("MainWindow.cs", "Program.cs", "BackendHost.cs", "TrayMenuTheme.cs", "PslMessageDialog.cs")


def sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class _SafePkgRedirect:
    def __new__(cls):
        from urllib.parse import urlsplit
        ok_suffixes = (".nuget.org", ".github.com", ".githubusercontent.com")

        class H(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                u = urlsplit(newurl)
                host = (u.hostname or "").lower()
                if u.scheme.lower() != "https" or u.username or u.password:
                    raise RuntimeError(f"拒绝非 HTTPS 下载跳转：{newurl}")
                if not any(host == s.lstrip(".") or host.endswith(s) for s in ok_suffixes):
                    raise RuntimeError(f"拒绝跳转到未知下载域名：{u.hostname}")
                return super().redirect_request(req, fp, code, msg, headers, newurl)
        return H()


def download_bytes(url: str, max_bytes: int, allow_gh: bool = True) -> bytes:
    def _once(opener):
        req = urllib.request.Request(url, headers={"User-Agent": "PSL-Build/1.0"})
        chunks, total = [], 0
        with opener.open(req, timeout=60) as resp:
            while True:
                b = resp.read(256 * 1024)
                if not b:
                    break
                total += len(b)
                if total > max_bytes:
                    raise RuntimeError(f"下载超过大小上限（{max_bytes} 字节）：{url}")
                chunks.append(b)
        return b"".join(chunks)

    rh = _SafePkgRedirect()
    op_direct = urllib.request.build_opener(rh, urllib.request.ProxyHandler({}))
    try:
        return _once(op_direct)
    except RuntimeError:
        raise
    except Exception:
        op_proxy = urllib.request.build_opener(_SafePkgRedirect())
        return _once(op_proxy)


def find_csc() -> Path:
    cands = []
    for pat in (
        r"C:\Program Files (x86)\Microsoft Visual Studio\2022\*\MSBuild\Current\Bin\Roslyn\csc.exe",
        r"C:\Program Files\Microsoft Visual Studio\2022\*\MSBuild\Current\Bin\Roslyn\csc.exe",
        r"C:\Program Files (x86)\Microsoft Visual Studio\2019\*\MSBuild\Current\Bin\Roslyn\csc.exe",
    ):
        cands.extend(sorted(glob.glob(pat), reverse=True))
    w = shutil.which("csc")
    if w:
        cands.append(w)
    for c in cands:
        if Path(c).is_file():
            return Path(c)
    raise RuntimeError("未找到 Roslyn csc.exe（请安装 Visual Studio 2022 BuildTools 或 .NET 编译工具）")


def find_net48_ref_dir(cache_dir: Path) -> Path:
    pkg_dir = Path(os.environ.get("USERPROFILE") or Path.home()) / ".nuget" / "packages" / "microsoft.netframework.referenceassemblies.net48" / NETFX_REF_VERSION
    if not (pkg_dir / "build" / ".NETFramework" / "v4.8" / "mscorlib.dll").is_file():
        pkg_dir = _fetch_nuget_pkg("microsoft.netframework.referenceassemblies.net48", NETFX_REF_VERSION, cache_dir)
    ref = pkg_dir / "build" / ".NETFramework" / "v4.8"
    if (ref / "mscorlib.dll").is_file():
        return ref
    sys_ref = Path(r"C:\Program Files (x86)\Reference Assemblies\Microsoft\Framework\.NETFramework\v4.8")
    if (sys_ref / "mscorlib.dll").is_file():
        return sys_ref
    raise RuntimeError("未找到 .NET Framework 4.8 引用程序集")


def _fetch_nuget_pkg(pkg_id: str, version: str, cache_dir: Path) -> Path:
    dest = cache_dir / f"{pkg_id.lower()}.{version}"
    # 以包内任意 .nuspec 判断已解压
    if dest.is_dir() and list(dest.glob("*.nuspec")):
        return dest
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    url = f"https://api.nuget.org/v3-flatcontainer/{pkg_id.lower()}/{version}/{pkg_id.lower()}.{version}.nupkg"
    raw = download_bytes(url, max_bytes=64 * 1024 * 1024)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        for info in zf.infolist():
            pure = info.filename.replace("\\", "/")
            if pure.startswith("/") or ".." in pure.split("/"):
                continue
            target = dest / pure
            if pure.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as s, open(target, "wb") as d:
                    shutil.copyfileobj(s, d)
    return dest


def ensure_webview2_pkg(cache_dir: Path) -> Path:
    p = Path(os.environ.get("USERPROFILE") or Path.home()) / ".nuget" / "packages" / "microsoft.web.webview2" / WEBVIEW2_VERSION
    if (p / "lib" / "net462" / "Microsoft.Web.WebView2.Core.dll").is_file():
        return p
    return _fetch_nuget_pkg("microsoft.web.webview2", WEBVIEW2_VERSION, cache_dir)


def build_shell(pkg_dir: Path, cache_dir: Path) -> None:
    csc = find_csc()
    ref_dir = find_net48_ref_dir(cache_dir)
    wv = ensure_webview2_pkg(cache_dir)
    wv_lib = wv / "lib" / "net462"
    wv_core = wv_lib / "Microsoft.Web.WebView2.Core.dll"
    wv_winforms = wv_lib / "Microsoft.Web.WebView2.WinForms.dll"
    wv_loader = wv / "runtimes" / "win-x64" / "native" / "WebView2Loader.dll"
    if not (wv_core.is_file() and wv_winforms.is_file() and wv_loader.is_file()):
        raise RuntimeError(f"WebView2 包文件不完整：{wv}")

    out_exe = pkg_dir / APP_EXE_NAME
    refs = [ref_dir / n for n in (
        "mscorlib.dll", "System.dll", "System.Core.dll", "System.Drawing.dll",
        "System.Windows.Forms.dll", "System.Xml.dll", "System.Net.Http.dll",
    )] + [wv_core, wv_winforms]

    args = [
        str(csc), "/target:winexe", "/platform:x64", "/langversion:7.3", "/optimize+",
        "/nostdlib+", "/nologo", "/utf8output",
    ]
    if APP_ICON.is_file():
        args.append(f"/win32icon:{APP_ICON}")
    manifest = ROOT / "desktop" / "app.manifest"
    if manifest.is_file():
        args.append(f"/win32manifest:{manifest}")
    args.extend(f"/reference:{p}" for p in refs)
    args.append(f"/out:{out_exe}")
    args.extend(str(ROOT / "desktop" / name) for name in CS_SOURCES)
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if r.returncode != 0 or not out_exe.is_file():
        raise RuntimeError(f"C# 编译失败：\n{r.stdout}\n{r.stderr}")

    shutil.copy2(ROOT / "desktop" / "App.config", pkg_dir / f"{APP_EXE_NAME}.config")
    shutil.copy2(wv_core, pkg_dir / wv_core.name)
    shutil.copy2(wv_winforms, pkg_dir / wv_winforms.name)
    shutil.copy2(wv_loader, pkg_dir / wv_loader.name)
    rt_native = pkg_dir / "runtimes" / "win-x64" / "native"
    rt_native.mkdir(parents=True, exist_ok=True)
    shutil.copy2(wv_loader, rt_native / "WebView2Loader.dll")
    print(f"[build] Shell compiled -> {out_exe} ({out_exe.stat().st_size} bytes)")


def _ignore_runtime_dir(dirpath: str, names: list[str]) -> set[str]:
    low = {n.lower() for n in names}
    skip = {"__pycache__", "test", "tests", "idlelib", "tkinter", "turtledemo", "site-packages"}
    out = {n for n in names if n.lower() in skip}
    for n in names:
        if n.lower().endswith((".pyc", ".pyo", ".pdb", ".lib", ".exp", ".ilk")):
            out.add(n)
    return out


def stage_python_runtime(py_dir: Path) -> None:
    src = Path(getattr(sys, "base_prefix", None) or sys.prefix).resolve()
    if not (src / "pythonw.exe").is_file() or not (src / "Lib").is_dir():
        raise RuntimeError(f"当前构建解释器不是完整的标准 CPython 安装（缺少 pythonw.exe / Lib）：{src}")
    if py_dir.exists():
        shutil.rmtree(py_dir)
    py_dir.mkdir(parents=True, exist_ok=True)

    for item in src.iterdir():
        if not item.is_file():
            continue
        ln = item.name.lower()
        if ln in ("python.exe", "pythonw.exe", "license.txt") or fnmatch.fnmatch(ln, "python3*.dll") or fnmatch.fnmatch(ln, "vcruntime*.dll"):
            shutil.copy2(item, py_dir / item.name)
    shutil.copytree(src / "DLLs", py_dir / "DLLs", ignore=_ignore_runtime_dir, dirs_exist_ok=True)
    shutil.copytree(src / "Lib", py_dir / "Lib", ignore=_ignore_runtime_dir, dirs_exist_ok=True)

    sp_out = py_dir / "Lib" / "site-packages"
    sp_out.mkdir(parents=True, exist_ok=True)
    sp_in = src / "Lib" / "site-packages"
    has_pil = False
    if sp_in.is_dir():
        for p in sp_in.iterdir():
            ln = p.name.lower()
            # 白名单：只带头像渲染所需的 Pillow，绝不把构建机上的其它 site-packages 杂包打进去
            if ln == "pil" and p.is_dir():
                shutil.copytree(p, sp_out / p.name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                has_pil = True
            elif (ln.startswith("pillow-") and ln.endswith(".dist-info")) or ln == "pillow.libs":
                if p.is_dir():
                    shutil.copytree(p, sp_out / p.name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                else:
                    shutil.copy2(p, sp_out / p.name)
    ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    print(f"[build] Portable Python {ver} staged -> {py_dir} (Pillow={'yes' if has_pil else 'no'})")


def ensure_frpc_files(dst_frp: Path, cache_dir: Path) -> None:
    dst_frp.mkdir(parents=True, exist_ok=True)
    local_exe = ROOT / "tools" / "frp" / "frpc.exe"
    if local_exe.is_file():
        shutil.copy2(local_exe, dst_frp / "frpc.exe")
    else:
        raw = download_bytes(FRP_ZIP_URL, max_bytes=40 * 1024 * 1024)
        if sha256_hex(raw) != FRP_ZIP_SHA256:
            raise RuntimeError("frp 官方 zip SHA256 校验失败")
        exe_b = None
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for info in zf.infolist():
                pure = info.filename.replace("\\", "/")
                if pure.startswith("/") or ".." in pure.split("/"):
                    continue
                if pure.endswith("/frpc.exe"):
                    exe_b = zf.read(info)
        if not exe_b or sha256_hex(exe_b) != FRP_EXE_SHA256:
            raise RuntimeError("frpc.exe SHA256 校验失败")
        (dst_frp / "frpc.exe").write_bytes(exe_b)
    local_lic = ROOT / "tools" / "frp" / "LICENSE-frp.txt"
    if local_lic.is_file():
        shutil.copy2(local_lic, dst_frp / "LICENSE-frp.txt")


def copy_tree_clean(src: Path, dst: Path) -> None:
    def _ig(_d, names):
        out = set()
        for n in names:
            if n.lower() == "__pycache__" or n.lower().endswith((".pyc", ".pyo", ".tmp")):
                out.add(n)
        return out
    shutil.copytree(src, dst, ignore=_ig, dirs_exist_ok=True)


def build_release(version: str, out_root: Path) -> Path:
    stage_root = out_root / "_stage"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    pkg_dir = stage_root / "PSL"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_root / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    build_shell(pkg_dir, cache_dir)
    stage_python_runtime(pkg_dir / "runtime" / "python")
    ensure_frpc_files(pkg_dir / "tools" / "frp", cache_dir)

    # 白名单源码与资源（绝不带运行时数据/本机配置）
    copy_tree_clean(ROOT / "server", pkg_dir / "server")
    copy_tree_clean(ROOT / "web", pkg_dir / "web")
    copy_tree_clean(ROOT / "static", pkg_dir / "static")
    for fn in ("server_client.py", "启动服务器客户端.bat"):
        p = ROOT / fn
        if p.is_file():
            shutil.copy2(p, pkg_dir / fn)
    for fn in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "README.md", "CHANGELOG.md"):
        p = ROOT / fn
        if p.is_file():
            shutil.copy2(p, pkg_dir / fn)

    # 发行包内附一份面向使用者的快速说明，替换内部开发 README 也不会丢说明（根 README 已在开源仓库是门面 README）
    zip_path = out_root / f"PSL-{version}-win-x64.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(pkg_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(stage_root).as_posix()
                zf.write(p, rel)
    raw = zip_path.read_bytes()
    print(f"[build] Release zip -> {zip_path} ({len(raw) / 1024 / 1024:.1f} MB)")
    print(f"[build] SHA256 = {sha256_hex(raw)}")
    return zip_path


def main() -> None:
    ap = argparse.ArgumentParser(description="PSL Windows 便携发行包构建")
    ap.add_argument("--version", default="0.1.0", help="发行版本号（默认 0.1.0）")
    ap.add_argument("--out", default=str(ROOT / "dist-release"), help="输出目录")
    ap.add_argument("--stage-dev-runtime", action="store_true", help="仅在仓库 runtime/python 生成便携 Python 供开发壳使用")
    args = ap.parse_args()
    if args.stage_dev_runtime:
        stage_python_runtime(ROOT / "runtime" / "python")
        return
    build_release(args.version, Path(args.out).resolve())


if __name__ == "__main__":
    main()
