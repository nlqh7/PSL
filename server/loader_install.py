# -*- coding: utf-8 -*-
"""官方 NeoForge / Forge 服务端安装器：下载校验（SHA1/包结构）+ 显式确认后无头执行 + 结果核验。

安全边界：
- 安装器只从官方 Maven 或 BMCLAPI/USTC 镜像下载；不运行整合包内任何脚本或安装器。
- 必须由用户显式勾选/传参 allow_loader_install=True 才执行安装器。
- 安装器临时下载到系统临时目录（不放服务器目录），完成后清理。
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from .net_dl import fetch_bytes, download_verified, DownloadError

OFFICIAL_BASES = {
    "neoforge": ("https://maven.neoforged.net/releases/", "NeoForge"),
    "forge": ("https://maven.minecraftforge.net/", "Forge"),
}
BMCL_MAVEN = "https://bmclapi2.bangbang93.com/maven/"
VER_TOKEN_RE = re.compile(r"^[0-9][0-9A-Za-z.\-]{0,60}$")


def normalize_loader_slug(loader):
    s = str(loader or "").strip().lower()
    if "neoforge" in s:
        return "neoforge"
    if "forge" in s and "neoforge" not in s:
        return "forge"
    return ""


def installer_relpath(loader_slug, loader_version, mc_version=""):
    ld = normalize_loader_slug(loader_slug)
    lv = str(loader_version or "").strip()
    mc = str(mc_version or "").strip()
    if ld == "neoforge":
        if not lv or ".." in lv or not VER_TOKEN_RE.match(lv):
            raise ValueError(f"NeoForge 版本号无效：{lv!r}")
        return ld, f"net/neoforged/neoforge/{lv}/neoforge-{lv}-installer.jar", lv
    if ld == "forge":
        if not lv or ".." in lv or not VER_TOKEN_RE.match(lv):
            raise ValueError(f"Forge 版本号无效：{lv!r}")
        if "-" not in lv:
            if not mc or not VER_TOKEN_RE.match(mc):
                raise ValueError("Forge 初始化需要同时确认 Minecraft 版本（如 1.20.1）")
            full = f"{mc}-{lv}"
        else:
            full = lv
        return ld, f"net/minecraftforge/forge/{full}/forge-{full}-installer.jar", full
    raise ValueError(f"当前仅支持 NeoForge / Forge 服务端加载器自动安装，收到：{loader_slug!r}")


def _expected_sha1(rel, base_url):
    """仅从上游官方 Maven 获取安装器 SHA1（绝不采信镜像自报的 .sha1，防镜像篡改时哈希一并伪造）。"""
    u = base_url + rel + ".sha1"
    try:
        raw = fetch_bytes(u, timeout=7, max_bytes=256, allowed_hosts=(urllib_host(base_url),))
        txt = raw.decode("utf-8", errors="ignore").strip()
        m = re.fullmatch(r"[0-9a-fA-F]{40}", txt.split()[0] if txt.split() else "")
        if m:
            return m.group(0).lower()
    except Exception:
        pass
    return ""


def urllib_host(url):
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "").lower()


def verify_installer_archive(path, rel, expected_version):
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "install_profile.json" not in names:
                return False, "缺少 install_profile.json"
            if "net/minecraftforge/installer/SimpleInstaller.class" not in names:
                return False, "缺少 NeoForge/Forge 安装器入口类"
            prof = json.loads(z.read("install_profile.json").decode("utf-8", errors="replace"))
            ver = str(prof.get("version") or "")
            if expected_version and ver and expected_version not in ver and ver not in expected_version:
                return False, f"安装器内部版本 {ver} 与预期 {expected_version} 不符"
            return True, "官方安装器包结构完整"
    except Exception as e:
        return False, f"安装器不是有效 ZIP/JAR：{e}"


def download_official_installer(loader_slug, loader_version, mc_version="", work_dir=None, timeout=90):
    ld, rel, full_ver = installer_relpath(loader_slug, loader_version, mc_version)
    base_url, label = OFFICIAL_BASES[ld]
    sha1 = _expected_sha1(rel, base_url)
    urls = [base_url + rel, BMCL_MAVEN + rel]
    own_tmp = work_dir is None
    tmp_root = Path(work_dir) if work_dir is not None else Path(tempfile.mkdtemp(prefix="mcsc_inst_"))
    tmp_root.mkdir(parents=True, exist_ok=True)
    jar_path = tmp_root / f"{ld}-{full_ver}-installer.jar"
    try:
        if not sha1:
            raise DownloadError("暂时无法从官方 Maven 获取安装器 SHA1 校验值，为安全起见未下载/运行安装器，请检查网络后重试")
        info = download_verified(urls, jar_path, sha1=sha1, timeout=timeout, max_bytes=200 * 1024 ** 2)
        if not info.get("hash_verified"):
            jar_path.unlink(missing_ok=True)
            raise DownloadError("安装器未通过官方哈希校验，已删除临时文件")
        ok, why = verify_installer_archive(jar_path, rel, full_ver)
        if not ok:
            jar_path.unlink(missing_ok=True)
            raise DownloadError("安装器包校验失败：" + why)
        info.update({"ok": True, "loader": ld, "loader_version": full_ver, "archive_check": why,
                     "work_dir": str(tmp_root), "cleanup_dir": str(tmp_root) if own_tmp else "",
                     "hash_note": "官方 SHA1 已校验"})
        return info
    except Exception:
        if own_tmp:
            shutil.rmtree(tmp_root, ignore_errors=True)
        raise


def run_official_installer(java_path, installer_jar, target_dir, timeout=900):
    """在空目标目录无头运行官方安装器；返回 (ok, detail_dict)。"""
    java = str(java_path or "").strip()
    if not java or not Path(java).is_file():
        return False, {"error": f"Java 可执行文件不存在：{java or '未配置'}"}
    target = Path(target_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    cmd = [java, "-Djava.net.preferIPv4Stack=true", "-Djava.awt.headless=true", "-jar",
           str(Path(installer_jar).resolve()), "--install-server", str(target)]
    try:
        cp = subprocess.run(
            cmd, cwd=str(target), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=0x08000000 if os.name == "nt" else 0,
        )
        out = ((cp.stdout or "") + "\n" + (cp.stderr or "")).strip()
        tail = out[-3500:]
        if cp.returncode != 0:
            return False, {"error": f"官方安装器退出码 {cp.returncode}", "output_tail": tail}
        args_found = sorted(str(p.relative_to(target)).replace("\\", "/")
                            for p in target.glob("libraries/**/win_args.txt") if p.is_file())
        if not args_found:
            return False, {"error": "安装器返回成功但未生成 libraries/.../win_args.txt，无法按现有方式启动", "output_tail": tail}
        return True, {"win_args": args_found[0], "win_args_all": args_found, "output_tail": tail[-1200:]}
    except subprocess.TimeoutExpired:
        return False, {"error": f"官方安装器运行超过 {timeout} 秒未完成（可能是 Maven 源网络缓慢或被阻断）"}
    except Exception as e:
        return False, {"error": f"启动官方安装器失败：{e}"}
