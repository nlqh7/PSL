# -*- coding: utf-8 -*-
"""PSL 通用 Minecraft 客户端运行环境引擎（下载、安装加载器、合并 JSON、解析库/资源、拉起 javaw）。

与「好友整合包同步」业务解耦：本模块只关心「给我一个干净的 MC 游戏根目录 + 整合包参数 + 登录票据，
如何把客户端环境装齐并把游戏跑起来」，因此后续任何入口（好友一键入服、导入 .mrpack 等）都可复用。

实现思路参考与致谢（独立 Python 实现，非照搬源码）：
- 参考 PCL2-CE（PCL Community）旧版业务层关于官方安装器 `--install-client` 落盘后再合并版本 JSON、
  扁平化 `inheritsFrom`、库规则 `allow/disallow` 与 features 判定、Natives 仅提取 `.dll` 到 `<实例>-natives`、
  authlib-injector `-javaagent` + `prefetched` 等成熟做法（PCL 实现思路致谢：龙腾猫跃）。
- 参考 PCL.Core/Utils/JsonCompat.cs（Apache License 2.0）的合并语义思路：原版为基底、加载器字段覆盖、
  移除 `inheritsFrom` 与 `jar`；本模块按 Python 语义独立编写规则过滤与参数去重（保留 `--add-opens` 配对完整）。
- 下载安全复用本仓库 `server/net_dl.py`（域名白名单 + SHA1/SHA512 强校验 + 硬链接原子落盘）与
  `server/accounts.py`（带逐跳重定向白名单与直连/代理回退的 HTTP 请求）。

红线：
- 本模块的 mc_root 是 PSL 自管的客户端目录（默认 `<仓库同级>/PSLClient`），绝不写入房主自己的 PCL `.minecraft`
  或真实服务器目录。
- 不运行任何整合包内脚本；仅执行官方 Maven 分发的 Forge/NeoForge 安装器或加载 Fabric 官方元数据 JSON。
"""
from __future__ import annotations

import base64
import copy
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import NamedTuple

from . import accounts, dl_mirrors, net_dl
from .config import _atomic_write_text, load_settings

CREATE_NO_WINDOW = 0x08000000

EXTENDED_ALLOWED_HOSTS = frozenset({
    "libraries.minecraft.net", "piston-meta.mojang.com", "launcher.mojang.com", "launchermeta.mojang.com",
    "piston-data.mojang.com", "resources.download.minecraft.net", "download.mojang.com",
    "maven.neoforged.net", "maven.minecraftforge.net", "maven.fabricmc.net", "meta.fabricmc.net",
    "bmclapi2.bangbang93.com", "mirrors.ustc.edu.cn", "mirrors.cernet.edu.cn",
    "cdn.modrinth.com", "cdn-raw.modrinth.com", "mod.mcimirror.top",
    "edge.forgecdn.net", "media.forgecdn.net", "mediafilez.forgecdn.net",
    "authlib-injector.yushi.moe",
})


def _allowed_hosts(extra=()):
    hosts = set(EXTENDED_ALLOWED_HOSTS) | set(net_dl.DEFAULT_ALLOWED_HOSTS) | set(extra or ())
    if os.environ.get("PSL_RUNTIME_ALLOW_LOOPBACK") == "1":
        hosts.update({"127.0.0.1", "localhost"})
    return tuple(sorted(hosts))


def _check_download_url(url: str, allowed_hosts) -> bool:
    u = urllib.parse.urlparse(str(url or ""))
    if not u.hostname or u.username or u.password:
        return False
    host = u.hostname.lower()
    is_local = host in ("127.0.0.1", "localhost")
    if u.scheme != "https" and not (u.scheme == "http" and is_local):
        return False
    if allowed_hosts is None:
        return True
    return any(host == h or host.endswith("." + h) for h in allowed_hosts)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts):
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _check_download_url(newurl, self.allowed_hosts):
            raise ValueError("下载重定向到了未允许的地址，已中止")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class CancelledError(RuntimeError):
    pass


def _https_url(url: str) -> str:
    s = str(url or "").strip()
    if s.lower().startswith("http://"):
        p = urllib.parse.urlparse(s)
        if p.hostname and p.hostname.lower() not in ("127.0.0.1", "localhost"):
            return "https://" + s[7:]
    return s


def _fetch_raw_bytes(urls, max_bytes: int = 16 * 1024 * 1024, timeout: float = 15.0, allowed_hosts=None):
    """按顺序尝试多个 JSON 端点（直连优先、失败回退系统代理；重定向逐跳校验 https 与完整白名单），返回原始字节。"""
    if isinstance(urls, str):
        urls = [urls]
    ah = _allowed_hosts() if allowed_hosts is None else tuple(allowed_hosts)
    errs = []
    for u in (urls or []):
        u = _https_url(u)
        if not _check_download_url(u, ah):
            errs.append(f"URL 不在白名单：{u[:60]}")
            continue
        host = (urllib.parse.urlparse(u).hostname or "").lower()
        last_err = ""
        for use_proxy in (False, True):
            try:
                handler = urllib.request.ProxyHandler() if use_proxy else urllib.request.ProxyHandler({})
                opener = urllib.request.build_opener(handler, _SafeRedirect(ah))
                req = urllib.request.Request(
                    u, headers={"User-Agent": "PSL/1.0 (Personal Server Launcher)", "Accept": "application/json"}
                )
                with opener.open(req, timeout=timeout) as r:
                    raw = r.read(max_bytes + 1)
                    st = int(getattr(r, "status", 200) or 200)
                if len(raw) > max_bytes:
                    raise ValueError(f"响应超过 {max_bytes // 1024 // 1024}MB 上限")
                if st != 200:
                    raise ValueError(f"HTTP {st}")
                return raw
            except Exception as e:
                last_err = f"{'代理' if use_proxy else '直连'} {str(e)[:90]}"
                continue
        errs.append(f"{host} {last_err or '请求失败'}")
    raise RuntimeError("拉取元数据失败：" + "；".join(errs[:4]))


def fetch_json(urls, timeout: float = 15.0, allowed_hosts=None):
    """拉取并解析 JSON（需自行确保来源可信；核心执行配置请用 fetch_json_verified 核对官方 SHA1）。"""
    raw = _fetch_raw_bytes(urls, max_bytes=16 * 1024 * 1024, timeout=timeout, allowed_hosts=allowed_hosts)
    parsed = json.loads(raw.decode("utf-8")) if raw else None
    if not isinstance(parsed, (dict, list)):
        raise ValueError("返回内容不是有效 JSON 对象或数组")
    return parsed


_REAL_FETCH_JSON = fetch_json


def fetch_json_verified(urls, expected_sha1, timeout: float = 20.0, allowed_hosts=None):
    """下载 JSON 原始字节，先比对官方清单里的 SHA1 再解析（用于 client.json、Java 运行时清单等）。"""
    exp = str(expected_sha1 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", exp):
        raise ValueError("官方元数据缺少有效 SHA1 校验值，拒绝从未经校验的来源获取")
    raw = _fetch_raw_bytes(urls, max_bytes=16 * 1024 * 1024, timeout=timeout, allowed_hosts=allowed_hosts)
    if hashlib.sha1(raw).hexdigest() != exp:
        raise ValueError("下载到的元数据与官方 SHA1 不一致（来源可能被篡改），已拒绝使用")
    obj = json.loads(raw.decode("utf-8")) if raw else None
    if not isinstance(obj, dict):
        raise ValueError("元数据顶层不是 JSON 对象")
    return obj


def _fetch_text_first(urls, max_bytes: int = 4096, timeout: float = 8.0, allowed_hosts=None) -> str | None:
    ah = _allowed_hosts() if allowed_hosts is None else tuple(allowed_hosts)
    for u in (urls or []):
        u = _https_url(u)
        if not _check_download_url(u, ah):
            continue
        for use_proxy in (False, True):
            try:
                handler = urllib.request.ProxyHandler() if use_proxy else urllib.request.ProxyHandler({})
                opener = urllib.request.build_opener(handler, _SafeRedirect(ah))
                req = urllib.request.Request(u, headers={"User-Agent": "PSL/1.0 (Personal Server Launcher)"})
                with opener.open(req, timeout=timeout) as r:
                    raw = r.read(max_bytes + 1)
                if len(raw) <= max_bytes:
                    return raw.decode("utf-8", errors="replace")
            except Exception:
                continue
    return None


def _hash_matches(path, sha1: str = "", sha512: str = "") -> bool:
    try:
        if not Path(path).is_file():
            return False
        if sha512:
            return bool(net_dl.verify_digest(str(path), "sha512", sha512))
        if sha1:
            return bool(net_dl.verify_digest(str(path), "sha1", sha1))
        return True
    except Exception:
        return False


def _dl_file(urls, dest, sha1: str = "", sha512: str = "", max_bytes: int = 1024 * 1024 * 1024,
             timeout: int = 45, allowed_hosts=None, overwrite: bool = True, cancel_check=None,
             expected_size: int = -1) -> str:
    """复用 net_dl.download_verified 做多源直连/代理回退、自适应分段下载、哈希校验与原子落盘。

    返回实际使用的 URL（本地缓存命中返回 `"local-cache"`）；外部取消抛 `CancelledError`。
    """
    ah = _allowed_hosts() if allowed_hosts is None else tuple(allowed_hosts)
    clean_urls = []
    for u in (urls or []):
        u = _https_url(u)
        if _check_download_url(u, ah) and u not in clean_urls:
            clean_urls.append(u)
    if not clean_urls:
        raise ValueError("没有可用的合规下载地址")
    if cancel_check is not None and cancel_check():
        raise CancelledError("已取消下载")
    # 已有本地文件且 sha1/sha512 匹配时直接跳过（二次启动秒过，不重复拉核心 jar / 安装器）
    if (sha1 or sha512) and _hash_matches(dest, sha1=sha1, sha512=sha512):
        return "local-cache"

    # net_dl.download_verified 内部对每个 URL 先尝试分段下载再回退单流，并在校验通过后才原子提交
    last_err = None
    for u in clean_urls:
        if cancel_check is not None and cancel_check():
            raise CancelledError("已取消下载")
        try:
            net_dl.download_verified(
                [u], str(dest), sha512=sha512, sha1=sha1, max_bytes=max_bytes,
                timeout=timeout, allowed_hosts=ah, overwrite=overwrite,
                expected_size=int(expected_size or -1), cancel_check=cancel_check,
            )
            return u
        except net_dl.DownloadCancelled as e:
            raise CancelledError("已取消下载") from e
        except CancelledError:
            raise
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"下载失败（已尝试 {len(clean_urls)} 个源）：{str(last_err)[:160]}")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Java 查找与版本匹配
# ---------------------------------------------------------------------------

def java_major_from_str(s: str) -> int:
    m = re.search(r'version\s+"(\d+)(?:\.(\d+))?', str(s or ""))
    if not m:
        return 0
    a, b = int(m.group(1)), int(m.group(2) or 0)
    return b if a == 1 else a


def required_java_major(mc_version: str) -> int:
    m = re.match(r"^1\.(\d+)(?:\.(\d+))?", str(mc_version or ""))
    if not m:
        return 21
    minor = int(m.group(1))
    patch = int(m.group(2) or 0)
    if minor > 20 or (minor == 20 and patch >= 5):
        return 21
    if minor >= 18:
        return 17
    if minor == 17:
        return 16
    return 8


def probe_java_major(java_path) -> int:
    p = Path(str(java_path or ""))
    java_exe = p.with_name("java.exe") if p.name.lower() == "javaw.exe" else p
    if not java_exe.is_file():
        return 0
    try:
        r = subprocess.run(
            [str(java_exe), "-version"], capture_output=True, timeout=8,
            creationflags=CREATE_NO_WINDOW,
        )
        txt = (r.stderr or b"").decode("utf-8", errors="replace") + (r.stdout or b"").decode("utf-8", errors="replace")
        return java_major_from_str(txt)
    except Exception:
        return 0


def find_java(required_major: int = 21, preferred_java: str = "", use_settings: bool = True) -> tuple[str, int]:
    """返回 (javaw 或 java 路径, 主版本号)。优先精确匹配 required_major，其次不低于要求的相近版本。"""
    cands = []
    for item in (
        preferred_java,
        (load_settings().get("java_path") if use_settings else ""),
        str(Path(os.environ.get("JAVA_HOME") or "") / "bin" / "javaw.exe") if os.environ.get("JAVA_HOME") else "",
        shutil.which("javaw") or "",
        shutil.which("java") or "",
    ):
        if item:
            cands.append(str(item))
    patterns = [
        r"C:\Program Files\Java\*\bin\javaw.exe",
        r"C:\Program Files\Eclipse Adoptium\*\bin\javaw.exe",
        r"C:\Program Files\Microsoft\jdk*\bin\javaw.exe",
        r"C:\Program Files\Zulu\*\bin\javaw.exe",
        r"C:\Program Files\BellSoft\*\bin\javaw.exe",
        r"C:\Program Files\Amazon Corretto\*\bin\javaw.exe",
        r"D:\Java*\*\bin\javaw.exe",
        r"C:\Program Files\Java\*\bin\java.exe",
        r"C:\Program Files\Eclipse Adoptium\*\bin\java.exe",
    ]
    for pat in patterns:
        cands.extend(glob.glob(pat))

    uniq, seen = [], set()
    for c in cands:
        p = Path(c)
        if p.name.lower() == "java.exe":
            jw = p.with_name("javaw.exe")
            if jw.is_file():
                p = jw
        if p.is_file():
            rp = str(p.resolve())
            if rp.lower() not in seen:
                seen.add(rp.lower())
                uniq.append(rp)

    scored = []
    for rp in uniq:
        mj = probe_java_major(rp)
        if mj <= 0:
            continue
        if mj == required_major:
            score = 1000
        elif required_major >= 17 and mj > required_major and mj <= required_major + 4:
            score = 600 - (mj - required_major)
        else:
            score = -abs(mj - required_major)
        scored.append((score, mj, rp))
    if not scored:
        raise RuntimeError(
            f"未找到可用的 Java（Minecraft {required_major} 需要 Java {required_major} 64 位）。"
            "请先在系统安装对应版本 JDK，或在「设置」中指定 java.exe 路径。"
        )
    scored.sort(key=lambda x: (x[0], -x[1]), reverse=True)
    best = scored[0]
    if best[1] < required_major and required_major >= 17:
        # 仅当只有低版本 Java 时给出清晰报错（MC 1.20.5+ 用 Java 17 必崩）
        raise RuntimeError(f"本机未找到 Java {required_major}（当前最高仅检测到 Java {best[1]}），请先安装 64 位 Java {required_major}")
    return best[2], best[1]


# ---------------------------------------------------------------------------
# Java 精确版本区间约束与 Mojang java-runtime 自动下载
# 规则数据参考 PCL（ModJava.vb 的 GetJavaRequirement / 自动下载 Java 清单逻辑，
# 实现致谢：龙腾猫跃；以下为独立 Python 实现，区间采用 [lo, hi) 四段版本元组）
# ---------------------------------------------------------------------------

class JavaRange(NamedTuple):
    lo: tuple                      # (major, minor, build, rev)，含下界
    hi: tuple | None               # (major, minor, build, rev)，排他上界；None 表示不限
    component: str = ""            # Mojang 推荐组件名（如 java-runtime-gamma）
    label: str = ""                # 人话范围说明（如 "Java 21"）


def _ver4(v) -> tuple:
    parts = list(v or ())[:4]
    parts += [0] * (4 - len(parts))
    return tuple(int(x or 0) for x in parts)


def _parse_ver_tuple(s: str) -> tuple:
    nums = re.findall(r"\d+", str(s or ""))[:4]
    if not nums:
        return (0, 0, 0, 0)
    return _ver4(tuple(int(x) for x in nums))


def _lver_cmp_key(s: str):
    """比较 Forge/NeoForge/Fabric Loader 版本字符串：同数字下带 '-' 预发布后缀（beta/rc）排在正式版之前。"""
    s0 = str(s or "").strip().lower()
    s0 = re.sub(r"^forge-", "", s0)
    s0 = re.sub(r"^neoforge-", "", s0)
    nums = _parse_ver_tuple(s0)
    pre = 0 if ("-" in s0) else 1
    return (nums[0], nums[1], nums[2], nums[3], pre)


def _parse_mojang_java_version(name: str) -> tuple | None:
    """解析 Mojang all.json 版本名：'8u51-cacert462b08'、'17.0.21.1-1'、'16.0.1.9.1'、'21.0.7'、'14'。"""
    s = str(name or "").strip()
    if not s:
        return None
    m_u = re.match(r"^(\d+)u(\d+)", s)
    if m_u and "." not in s.split("-")[0]:
        return _ver4((int(m_u.group(1)), 0, int(m_u.group(2)), 0))
    parts = s.split(".")
    nums = []
    for p in parts[:4]:
        m = re.match(r"\d+", p)  # VB Val() 行为：只取前导数字，忽略 '1-1' 中的 '-1'
        if not m:
            break
        nums.append(int(m.group(0)))
    if not nums:
        return None
    return _ver4(tuple(nums))


def java_range_label(r: JavaRange) -> str:
    lo, hi = r.lo, r.hi
    if hi is None:
        if lo[0] <= 8 and lo[1:] == (0, 0, 0):
            return "Java 8 或更高版本"
        return f"Java {lo[0]} 或更高版本"
    if lo[1:] == (0, 0, 0) and hi[1:] == (0, 0, 0):
        if hi[0] == lo[0] + 1:
            return f"Java {lo[0]}"
        return f"Java {lo[0]}–{hi[0] - 1}"
    if hi == (8, 0, 321, 0):
        return "Java 8（8u320 及以下）"
    return f"Java {lo[0]} 起（低于 {hi[0]}.x）"


def _range_add_constraint(cur: JavaRange, lo=None, hi=None) -> JavaRange:
    """区间求交；若交集为空，与 PCL `AddConstraint` 一致以后追加的更具体约束为准。"""
    new_lo = cur.lo
    if lo is not None and _ver4(lo) > new_lo:
        new_lo = _ver4(lo)
    new_hi = cur.hi
    if hi is not None:
        hi_t = _ver4(hi)
        new_hi = hi_t if (new_hi is None or hi_t < new_hi) else new_hi
    if new_hi is not None and new_lo >= new_hi:
        # 冲突时以追加约束为准（PCL 行为）
        new_lo = _ver4(lo) if lo is not None else (0, 0, 0, 0)
        new_hi = _ver4(hi) if hi is not None else None
    comp = cur.component
    if new_hi is not None and new_hi[0] <= 22 and comp in ("java-runtime-epsilon",):
        comp = ""
    nr = JavaRange(new_lo, new_hi, comp, "")
    return JavaRange(new_lo, new_hi, comp, java_range_label(nr))


def java_requirement(vanilla_json: dict | None = None, mc_version: str = "",
                     loader_kind: str = "", loader_version: str = "",
                     release_time: str = "", has_optifine: bool | None = None) -> JavaRange:
    """计算该 MC + 加载器组合所需的 Java 版本区间（对应 PCL ModJava.GetJavaRequirement）。

    典型示例：
    - MC 1.20.5+ → Java 21（[21,22)）；MC 1.20.1 + Forge 47.2.0 → [17,22)（Java 17–21，推荐组件 gamma）；
      MC 1.20.1 + 早期 NeoForge（≤20.2.62-beta）→ 同样 <22（避开 Java 22+ 反射限制）；
    - MC 1.16.5 + Forge 36.2.25 → Java 8（≤8u320）；Forge 36.2.26+ → <24；MC 1.17.1 + Forge 37.0.0~37.0.79 → Java 16；
    - MC 1.21.x + Fabric Loader <0.17.0 → <Java 25（避开 ASM/Mixin 不兼容 Java 25）；
    - OptiFine 1.8~1.11 / 1.12 → 仅 Java 8。
    """
    vj = vanilla_json if isinstance(vanilla_json, dict) else {}
    mc_s = str(mc_version or "").strip()
    if not mc_s:
        inh = str(vj.get("inheritsFrom") or "")
        vid = str(vj.get("id") or "")
        for cand in (inh, vid):
            if re.match(r"^\d+\.\d+", cand):
                mc_s = cand
                break
        if not mc_s and re.match(r"^\d+\.\d+", vid):
            mc_s = vid

    m = re.match(r"^1\.(\d+)(?:\.(\d+))?", mc_s)
    minor = int(m.group(1)) if m else 0
    patch = int(m.group(2) or 0) if m else 0
    has_mc_ver = bool(m)

    rt = str(release_time or vj.get("releaseTime") or vj.get("releasesTime") or "")[:10]
    m_dt = re.match(r"^(\d{4})-(\d{2})-(\d{2})", rt)
    year = int(m_dt.group(1)) if m_dt else 0
    ymd = tuple(int(x) for x in m_dt.groups()) if m_dt else (0, 0, 0)
    plausible_date = (2001 <= year <= 2100)

    r = JavaRange((0, 0, 0, 0), None, "", "")

    # ---- 原版 MC 版本基础要求 ----
    if (not has_mc_ver and plausible_date and ymd >= (2024, 4, 2)) or (has_mc_ver and (minor > 20 or (minor == 20 and patch >= 5))):
        r = _range_add_constraint(r, lo=(21, 0, 0, 0))
    elif (not has_mc_ver and plausible_date and ymd >= (2021, 11, 16)) or (has_mc_ver and minor >= 18):
        r = _range_add_constraint(r, lo=(17, 0, 0, 0))
    elif (not has_mc_ver and plausible_date and ymd >= (2021, 5, 11)) or (has_mc_ver and minor >= 17):
        r = _range_add_constraint(r, lo=(16, 0, 0, 0))
    elif (has_mc_ver and 12 <= minor <= 16) or (plausible_date and year >= 2017):
        r = _range_add_constraint(r, lo=(8, 0, 0, 0))
    elif (has_mc_ver and 6 <= minor <= 11) or (plausible_date and (2013, 5, 1) > ymd and year >= 2013):
        # PCL 对 1.6~1.11 未显式设下限（仅设 javaVersion），但给这些版本挑 Java 21 实测会崩，补齐稳妥下界 Java 8
        r = _range_add_constraint(r, lo=(8, 0, 0, 0))
    if (has_mc_ver and minor <= 5) or (plausible_date and ymd <= (2013, 5, 1)):
        # 1.5.2 及更早最高 Java 8
        r = _range_add_constraint(r, hi=(9, 0, 0, 0))

    # Mojang JSON javaVersion（26+ 或 majorVersion>=22 强制最低；component 对所有版本作为优先推荐组件参考）
    jv = vj.get("javaVersion") if isinstance(vj.get("javaVersion"), dict) else {}
    rec_code = int(jv.get("majorVersion") or vj.get("java_version") or 0)
    comp_name = str(jv.get("component") or vj.get("java_component") or "").strip()
    if comp_name:
        r = JavaRange(r.lo, r.hi, comp_name, java_range_label(r))
    if rec_code >= 22:
        r = _range_add_constraint(r, lo=(rec_code, 0, 0, 0))
        r = JavaRange(r.lo, r.hi, comp_name or r.component, java_range_label(r))

    lk = str(loader_kind or "").strip().lower()
    lv = str(loader_version or "").strip()
    low_all = f"{mc_s} {loader_kind} {loader_version} {vj.get('id', '')}".lower()
    if has_optifine is None:
        has_optifine = ("optifine" in low_all) or any(
            "optifine" in str((lib or {}).get("name") or "").lower()
            for lib in (vj.get("libraries") or []) if isinstance(lib, dict)
        )
    if "optifine" in lk and not lv:
        lv = "optifine"

    # ---- OptiFine 约束 ----
    if has_optifine and has_mc_ver:
        if minor < 7:
            r = _range_add_constraint(r, hi=(9, 0, 0, 0))
        elif 8 <= minor <= 11:
            r = _range_add_constraint(r, lo=(8, 0, 0, 0), hi=(9, 0, 0, 0))
        elif minor == 12:
            r = _range_add_constraint(r, hi=(9, 0, 0, 0))

    # ---- Forge 约束（严格按 PCL ElseIf 分支顺序） ----
    if lk == "forge":
        lv_clean = lv
        if mc_s and lv_clean.startswith(mc_s + "-"):
            lv_clean = lv_clean[len(mc_s) + 1:]
        lv_clean = re.sub(r"^forge-", "", lv_clean, flags=re.I)
        fv_key = _lver_cmp_key(lv_clean)
        has_fv = fv_key[:4] != (0, 0, 0, 0) or bool(re.match(r"^\d", lv_clean))
        if has_mc_ver and ((minor == 6 and patch >= 1) or (minor == 7 and patch <= 2)):
            r = _range_add_constraint(r, lo=(7, 0, 0, 0), hi=(8, 0, 0, 0))  # 1.6.1~1.7.2：仅 Java 7
        elif not has_mc_ver or minor <= 12:
            r = _range_add_constraint(r, hi=(9, 0, 0, 0))  # <=1.12：最高 Java 8
        elif minor <= 14:
            r = _range_add_constraint(r, lo=(8, 0, 0, 0), hi=(11, 0, 0, 0))  # 1.13~1.14：Java 8~10
        elif minor == 15:
            r = _range_add_constraint(r, lo=(8, 0, 0, 0), hi=(16, 0, 0, 0))  # 1.15：Java 8~15
        elif has_fv and _lver_cmp_key("34.0.0") <= fv_key <= _lver_cmp_key("36.2.25"):
            r = _range_add_constraint(r, hi=(8, 0, 321, 0))  # Forge 34.0.0~36.2.25：最高 8u320
        elif has_fv and _lver_cmp_key("36.2.26") <= fv_key <= _lver_cmp_key("36.999999.999999"):
            r = _range_add_constraint(r, hi=(24, 0, 0, 0))  # Forge 36.2.26~36.x：最高 Java 23
        elif has_fv and _lver_cmp_key("37.0.0") <= fv_key <= _lver_cmp_key("37.0.79"):
            r = _range_add_constraint(r, hi=(17, 0, 0, 0))  # Forge 37.0.0~37.0.79：最高 Java 16
        elif has_mc_ver and minor == 18 and has_optifine:
            r = _range_add_constraint(r, hi=(19, 0, 0, 0))  # 1.18 + OptiFine：最高 Java 18
        elif has_fv and _lver_cmp_key("45.0.21") <= fv_key <= _lver_cmp_key("45.0.65"):
            r = _range_add_constraint(r, hi=(20, 0, 0, 0))  # Forge 45.0.21~45.0.65：最高 Java 19
        elif has_fv and _lver_cmp_key("45.0.66") <= fv_key <= _lver_cmp_key("47.4.8"):
            r = _range_add_constraint(r, hi=(22, 0, 0, 0))  # Forge 45.0.66~47.4.8：最高 Java 21

    # ---- NeoForge 约束 ----
    if lk == "neoforge":
        lv_clean = lv
        if mc_s and lv_clean.startswith(mc_s + "-"):
            lv_clean = lv_clean[len(mc_s) + 1:]
        lv_clean = re.sub(r"^neoforge-", "", lv_clean, flags=re.I)
        early_ng = bool(lv_clean and _lver_cmp_key(lv_clean) <= _lver_cmp_key("20.2.62-beta") and "25w14craftmine" not in lv.lower())
        if (has_mc_ver and minor == 20 and patch == 1 and mc_s.startswith("1.")) or early_ng:
            r = _range_add_constraint(r, hi=(22, 0, 0, 0))  # 最高 Java 21

    # ---- Fabric 约束 ----
    if lk == "fabric" and has_mc_ver:
        if 15 <= minor <= 16:
            r = _range_add_constraint(r, lo=(8, 0, 0, 0))
        elif minor >= 18:
            r = _range_add_constraint(r, lo=(17, 0, 0, 0))
        lv_clean = lv
        if mc_s and lv_clean.startswith(mc_s + "-"):
            lv_clean = lv_clean[len(mc_s) + 1:]
        if lv_clean and lv_clean != "未知版本" and _lver_cmp_key(lv_clean) < _lver_cmp_key("0.17.0"):
            r = _range_add_constraint(r, hi=(25, 0, 0, 0))  # Fabric Loader <0.17.0 不兼容 Java 25

    if lk == "liteloader":
        r = _range_add_constraint(r, hi=(9, 0, 0, 0))

    return JavaRange(r.lo, r.hi, r.component, java_range_label(r))


def _range_contains(r: JavaRange, ver4: tuple) -> bool:
    v = _ver4(ver4)
    if v < r.lo:
        return False
    if r.hi is not None and v >= r.hi:
        return False
    return True


_JAVA_VER_CACHE: dict = {}


def _probe_java_version_tuple(java_path) -> tuple | None:
    """探测完整 Java 版本四段元组（带文件 mtime 缓存，避免重复起子进程）。失败返回 None。"""
    p = Path(str(java_path or ""))
    if not p.is_file():
        return None
    exe = p.with_name("java.exe") if p.name.lower() == "javaw.exe" else p
    if not exe.is_file():
        exe = p
    try:
        st = exe.stat()
        key = (str(exe.resolve()).lower(), st.st_size, int(st.st_mtime_ns))
    except Exception:
        key = (str(exe), 0, 0)
    if key in _JAVA_VER_CACHE:
        return _JAVA_VER_CACHE[key]
    ver = None
    try:
        r = subprocess.run(
            [str(exe), "-version"], capture_output=True, timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        txt = (r.stderr or b"").decode("utf-8", errors="replace") + (r.stdout or b"").decode("utf-8", errors="replace")
        m = re.search(r'version\s+"([^"]+)"', txt)
        vs = m.group(1) if m else ""
        m8 = re.match(r"^1\.(\d+)\.(\d+)_(\d+)", vs)
        if m8:
            ver = _ver4((int(m8.group(1)), 0, int(m8.group(3)), 0))
        else:
            mp = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?", vs)
            if mp and mp.group(1):
                ver = _ver4(tuple(int(x or 0) for x in mp.groups()))
    except Exception:
        ver = None
    if len(_JAVA_VER_CACHE) > 256:
        _JAVA_VER_CACHE.clear()
    _JAVA_VER_CACHE[key] = ver
    return ver


def find_java_in_range(r: JavaRange, extra_roots=(), preferred_java: str = "", use_settings: bool = True) -> tuple[str, int] | None:
    """在本机已装 Java 中寻找落在 r 区间内的最佳运行时。返回 (javaw或java路径, 主版本号) 或 None。

    首个候选来自 find_java（兼容既有调用方与测试对 find_java 的替换），未命中范围时再扫描常用 JDK 目录
    以及 PSL 自管 mc_root/runtime/<组件>/bin/ 下已下载好的运行时；绝不触碰用户个人 .minecraft 目录。
    """
    def _norm_javaw(p: str) -> str:
        pp = Path(str(p))
        if pp.name.lower() == "java.exe" and pp.with_name("javaw.exe").is_file():
            return str(pp.with_name("javaw.exe").resolve())
        try:
            return str(pp.resolve())
        except Exception:
            return str(pp)

    first_try = None
    try:
        t_major = max(8, int(r.lo[0] or 8))
        fp, _fmj = find_java(t_major, preferred_java=preferred_java, use_settings=use_settings)
        if fp:
            first_try = str(fp)
            v4 = _probe_java_version_tuple(fp)
            if v4 and _range_contains(r, v4):
                return _norm_javaw(fp), v4[0]
    except Exception:
        first_try = None

    cands: list[str] = []
    if first_try:
        cands.append(first_try)
    for root in extra_roots or ():
        rr = Path(str(root)) / "runtime"
        try:
            cands.extend(str(p) for p in rr.glob("*/bin/javaw.exe"))
            cands.extend(str(p) for p in rr.glob("*/bin/java.exe"))
        except Exception:
            pass
    for item in (
        preferred_java,
        (load_settings().get("java_path") if use_settings else ""),
        str(Path(os.environ["JAVA_HOME"]) / "bin" / "javaw.exe") if os.environ.get("JAVA_HOME") else "",
        shutil.which("javaw") or "",
        shutil.which("java") or "",
    ):
        if item:
            cands.append(str(item))
    for pat in (
        r"C:\Program Files\Java\*\bin\javaw.exe",
        r"C:\Program Files\Eclipse Adoptium\*\bin\javaw.exe",
        r"C:\Program Files\Microsoft\jdk*\bin\javaw.exe",
        r"C:\Program Files\Zulu\*\bin\javaw.exe",
        r"C:\Program Files\BellSoft\*\bin\javaw.exe",
        r"C:\Program Files\Amazon Corretto\*\bin\javaw.exe",
        r"C:\Program Files\OpenJDK\*\bin\javaw.exe",
        r"D:\Java*\*\bin\javaw.exe",
        r"C:\Program Files\Java\*\bin\java.exe",
        r"C:\Program Files\Eclipse Adoptium\*\bin\java.exe",
        r"C:\Program Files\BellSoft\*\bin\java.exe",
        r"C:\Program Files\Zulu\*\bin\java.exe",
        r"D:\Java*\*\bin\java.exe",
    ):
        cands.extend(glob.glob(pat))

    uniq, seen = [], set()
    for c in cands:
        pp = Path(c)
        if not pp.is_file():
            continue
        norm = _norm_javaw(str(pp))
        k = norm.lower()
        if k not in seen:
            seen.add(k)
            uniq.append(norm)

    hits = []
    for u in uniq:
        v4 = _probe_java_version_tuple(u)
        if v4 and _range_contains(r, v4):
            # 优先贴近区间下限主版本的稳定运行时（即 Mojang 对该 MC 版本的原生推荐大版本）
            score = 10000 - (v4[0] - r.lo[0]) * 100 + min(v4[2], 500) // 50
            hits.append((score, u, v4[0]))
    if not hits:
        return None
    hits.sort(key=lambda x: x[0], reverse=True)
    return hits[0][1], hits[0][2]


JAVA_RUNTIME_INDEX_URLS = (
    "https://piston-meta.mojang.com/v1/products/java-runtime/2ec0cc96c44e5a76b9c8b7c39df7210883d12871/all.json",
    "https://bmclapi2.bangbang93.com/v1/products/java-runtime/2ec0cc96c44e5a76b9c8b7c39df7210883d12871/all.json",
)
# PCL ModJava #3827：3 个大量重复且无意义的文件哈希（跳过可省去大量重复下载）
_JAVA_SKIP_SHA1S = frozenset({
    "12976a6c2b227cbac58969c1455444596c894656",
    "c80e4bab46e34d02826eab226a4441d0970f2aba",
    "84d2102ad171863db04e7ee22a259d1f6c5de4a5",
})


def download_java_runtime(r: JavaRange, mc_root, log_fn=None, progress_cb=None, cancel_check=None,
                          fetch_json_fn=None, dl_file_fn=None) -> tuple[str, int]:
    """从 Mojang 官方 Java 运行时清单自动下载匹配 Java（逐文件 raw 下载 + SHA1/size 校验，BMCLAPI 镜像回退）。

    对应 PCL `ModJava` 的 Java 自动下载（CreateJavaDownloadLoader）：Mojang 的 java-runtime 发布为清单+逐文件树，
    直接按 `downloads.raw` 落到 `<mc_root>/runtime/<组件名>/...`，无需解压 zip；跳过目录链接项与 3 个黑名单哈希。
    已完成且哈希正确的文件在重试/取消后再次调用时会自动命中缓存秒过，避免整包重下。
    """
    log_fn = log_fn or (lambda _s: None)
    fj = fetch_json_fn or fetch_json
    dlf = dl_file_fn or _dl_file
    mc_root = Path(mc_root)

    log_fn(f"正在查询 Mojang 官方 Java 运行时清单（需要 {r.label}）…")
    if fetch_json_fn is None and fj is _REAL_FETCH_JSON:
        idx = fetch_json([JAVA_RUNTIME_INDEX_URLS[0]], timeout=20, allowed_hosts=("piston-meta.mojang.com",))
    else:
        idx = fj(list(JAVA_RUNTIME_INDEX_URLS), timeout=20)
    win = (idx or {}).get("windows-x64") if isinstance(idx, dict) else None
    if not isinstance(win, dict) or not win:
        raise RuntimeError("Mojang Java 运行时清单缺少 windows-x64 条目")

    entries = []
    for comp, arr in win.items():
        if comp == "minecraft-java-exe" or not isinstance(arr, list) or not arr:
            continue
        entry = arr[0] if isinstance(arr[0], dict) else None
        if not entry or not isinstance(entry.get("manifest"), dict):
            continue
        vname = str(((entry.get("version") or {}).get("name")) or "")
        v4 = _parse_mojang_java_version(vname)
        if not v4:
            continue
        comp_clean = re.sub(r"[^A-Za-z0-9._-]", "", str(comp))
        if not comp_clean or comp_clean in (".", ".."):
            continue
        is_snap = "-snapshot" in comp.lower() or "-snapshot" in vname.lower()
        entries.append({"comp": comp_clean, "v4": v4, "vname": vname, "entry": entry, "snap": is_snap})

    def _in_range(c):
        return _range_contains(r, c["v4"])

    in_rng = [c for c in entries if _in_range(c)]
    relaxed = False
    chosen = None
    if r.component:
        exact_comp = [c for c in in_rng if c["comp"] == r.component and not c["snap"]]
        if exact_comp:
            chosen = exact_comp[0]
    if chosen is None and in_rng:
        in_rng.sort(key=lambda c: (1 if c["snap"] else 0, abs(c["v4"][0] - (r.lo[0] or c["v4"][0])), -c["v4"][2], -c["v4"][3]))
        chosen = in_rng[0]
    if chosen is None:
        # 兼容兜底：如 1.6.1 Forge 严格要 Java 7 而 Mojang 已不提供 Java 7 运行时，改用不低于下界的最近新运行时
        higher = [c for c in entries if c["v4"] >= r.lo and not c["snap"]]
        if higher:
            higher.sort(key=lambda c: (c["v4"][0], c["v4"], c["comp"]))
            chosen = higher[0]
            relaxed = True
            log_fn(f"Mojang 清单中没有精确的 {r.label}，改用兼容性最接近的 Java {chosen['v4'][0]} 运行时…")

    if chosen is None:
        raise RuntimeError(
            f"Mojang 官方 Java 运行时列表中没有适配（{r.label}）的版本。"
            "请手动安装对应版本的 64 位 Java 后在「设置」中指定 java.exe，然后重试。"
        )

    comp = chosen["comp"]
    m_url = str(chosen["entry"]["manifest"].get("url") or "").strip()
    m_urls = [u for u in (m_url, m_url.replace("piston-meta.mojang.com", "bmclapi2.bangbang93.com")) if u]
    log_fn(f"正在准备 Java 运行时 {comp}（{chosen['vname']}）文件清单…")
    m_sha1 = str(((chosen["entry"].get("manifest") or {}).get("sha1")) or "").strip().lower()
    if fetch_json_fn is None and fj is _REAL_FETCH_JSON:
        if not re.fullmatch(r"[0-9a-f]{40}", m_sha1):
            raise RuntimeError("Java 运行时清单缺少官方 SHA1 校验值，为安全起见已中止")
        m_obj = fetch_json_verified(m_urls, m_sha1, timeout=20)
    else:
        m_obj = fj(m_urls, timeout=20)
    files_map = (m_obj or {}).get("files") if isinstance(m_obj, dict) else None
    if not isinstance(files_map, dict) or not files_map:
        raise RuntimeError(f"Java {comp} 的运行时文件清单为空")

    base_dir = (mc_root / "runtime" / comp).resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    tasks = []
    seen_dest = set()
    for rel, fobj in files_map.items():
        if not isinstance(fobj, dict):
            continue
        raw = (fobj.get("downloads") or {}).get("raw") if isinstance(fobj.get("downloads"), dict) else None
        if not isinstance(raw, dict):
            continue  # 跳过目录项与符号链接项（PCL 同样只取 downloads.raw）
        rel_posix = str(rel or "").replace("\\", "/")
        parts = rel_posix.split("/")
        if not rel_posix or rel_posix.startswith("/") or ":" in rel_posix or any(p in ("", ".", "..") for p in parts):
            continue
        sha1 = str(raw.get("sha1") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{40}", sha1):
            continue
        if rel_posix.lower() != "bin/javaw.exe" and sha1 in _JAVA_SKIP_SHA1S:
            continue
        u0 = str(raw.get("url") or "").strip()
        u0 = _https_url(u0)
        u_mir = u0.replace("piston-data.mojang.com", "bmclapi2.bangbang93.com")
        urls = []
        for u in (u0, u_mir):
            if u and _check_download_url(u, _allowed_hosts()) and u not in urls:
                urls.append(u)
        if not urls:
            continue
        dest = (base_dir / rel_posix).resolve()
        if not str(dest).lower().startswith(str(base_dir).lower() + os.sep):
            raise RuntimeError(f"Java 运行时清单包含越界路径，已中止：{rel_posix[:60]}")
        dk = str(dest).lower()
        if dk in seen_dest:
            continue
        seen_dest.add(dk)
        sz = max(0, int(raw.get("size") or 0))
        tasks.append((dest, urls, sha1, sz, rel_posix))

    total_files = len(tasks)
    if total_files == 0:
        raise RuntimeError(f"Java {comp} 清单中没有可下载的文件条目")
    total_bytes = sum(t[3] for t in tasks) or (total_files * 1024 * 1024)
    log_fn(f"开始下载 Java {chosen['v4'][0]} 运行时（{total_files} 个文件，约 {total_bytes // (1024 * 1024)} MB，已存在且校验一致的部分会自动跳过）…")

    lock = threading.Lock()
    st_box = {"done_f": 0, "done_b": 0, "cached": 0}
    errors = []
    if progress_cb:
        try:
            progress_cb(0, total_files, 0, total_bytes)
        except Exception:
            pass

    def _one(t):
        dest, urls, sha1, sz, rel_posix = t
        if cancel_check and cancel_check():
            raise CancelledError("已取消下载 Java 运行时")
        already = dest.is_file() and bool(sha1) and _hash_matches(dest, sha1=sha1) and (sz <= 0 or dest.stat().st_size == sz)
        if not already:
            dlf(urls, dest, sha1=sha1, max_bytes=max(sz * 2 + 16 * 1024 * 1024, 32 * 1024 * 1024), timeout=60, cancel_check=cancel_check)
        if sz > 0 and dest.stat().st_size != sz:
            try:
                dest.unlink(missing_ok=True)
            except Exception:
                pass
            raise RuntimeError(f"Java 文件大小校验不一致：{rel_posix}")
        with lock:
            st_box["done_f"] += 1
            st_box["done_b"] += sz or dest.stat().st_size
            if already:
                st_box["cached"] += 1
            df, db = st_box["done_f"], st_box["done_b"]
        if progress_cb:
            try:
                progress_cb(df, total_files, db, total_bytes)
            except Exception:
                pass

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(_one, t) for t in tasks]
        for fut in as_completed(futs):
            if cancel_check and cancel_check():
                for f0 in futs:
                    f0.cancel()
                raise CancelledError("已取消下载 Java 运行时")
            try:
                fut.result()
            except CancelledError:
                for f0 in futs:
                    f0.cancel()
                raise
            except Exception as e:
                errors.append(str(e)[:120])

    if errors:
        raise RuntimeError(
            f"Java 运行时自动下载未全部完成（{len(errors)}/{total_files} 个文件失败，已下好的部分已保留，重试会自动续下）：{errors[0]}"
        )

    javaw = base_dir / "bin" / "javaw.exe"
    java_bin = javaw if javaw.is_file() else (base_dir / "bin" / "java.exe")
    if not java_bin.is_file():
        raise RuntimeError(f"Java 运行时下载完成后未找到可执行文件：{comp}/bin/javaw.exe")
    v4 = _probe_java_version_tuple(java_bin)
    if not v4:
        raise RuntimeError("刚下载的 Java 运行时无法运行（-version 探测失败）")
    if not relaxed and not _range_contains(r, v4):
        raise RuntimeError(f"下载得到的 Java 版本为 {v4[0]}，不在所需区间（{r.label}）内")

    log_fn(f"Java 运行时 {comp} 准备就绪（Java {v4[0]}）")
    return str(java_bin), v4[0]


def ensure_java(vanilla_json: dict | None, mc: str, loader_kind: str = "", loader_version: str = "",
                mc_root=None, preferred_java: str = "", use_settings: bool = True,
                log_fn=None, progress_cb=None, cancel_check=None) -> tuple[str, int]:
    """为指定 MC+加载器找本机匹配 Java；找不到时自动从 Mojang 官方运行时清单下载到 mc_root/runtime/。"""
    req = java_requirement(vanilla_json=vanilla_json, mc_version=mc, loader_kind=loader_kind, loader_version=loader_version)
    roots = [mc_root] if mc_root else []
    found = find_java_in_range(req, extra_roots=roots, preferred_java=preferred_java, use_settings=use_settings)
    if found:
        return found
    if not mc_root:
        raise RuntimeError(f"本机未找到 {req.label}，且未提供客户端目录以自动下载 Java")
    (log_fn or (lambda _s: None))(f"本机未检测到符合要求的 {req.label}，开始自动下载官方 Java 运行时…")
    return download_java_runtime(req, mc_root, log_fn=log_fn, progress_cb=progress_cb, cancel_check=cancel_check)


# ---------------------------------------------------------------------------
# JSON 合并与规则判定
# ---------------------------------------------------------------------------

def _os_name_now() -> str:
    if os.name == "nt" or platform.system().lower() == "windows":
        return "windows"
    if platform.system().lower() == "darwin":
        return "osx"
    return "linux"


def _arch_now() -> str:
    return "x86" if struct.calcsize("P") * 8 == 32 else "amd64"


def _rule_arch_match(arch_raw) -> bool:
    """PCL 原版 `ModMinecraft.vb:1604–1606` 架构规则：64 位下排除 `x86` 与含 `arm` 的值，兼容 `x86_64` 写法。"""
    a = str(arch_raw or "").strip().lower()
    if not a:
        return True
    bits = struct.calcsize("P") * 8
    mach = (platform.machine() or "").lower()
    if bits == 32:
        return a in ("x86", "i386", "i686")
    if mach.startswith(("arm", "aarch")):
        return "arm" in a or a == "aarch64"
    return a != "x86" and "arm" not in a


def rule_allowed(rules, features: dict | None = None) -> bool:
    """Mojang JSON rules 判定：对齐原版 PCL `McJsonRuleCheck`（`ModMinecraft.vb:1580–1630`）并兼容 PSL 特性覆盖。

    - `os.name`：`"unknown"` 为通配（PCL 原样语义）；其余与 `_os_name_now()` 比较；有 `os.version` 时用正则匹配系统版本。
    - `os.arch`：走 `_rule_arch_match`（因此 `x86_64` 在 64 位上允许，`x86`/`arm64` 在 64 位 x86 上拒绝）。
    - `features`：`is_demo_user` 一律不匹配；`quick_play` 键按传入 `features` 值判定（缺省 False——PCL 默认不开
      Quick Play，PSL 自动进服时由 `build_launch_command` 显式传 `is_quick_play_multiplayer=True`）；
      其余特性键若调用方显式提供则按 bool 相等匹配，未提供则遵循 PCL「非 demo/quick_play 不拦截」默认语义。
    - 按列表顺序应用，最后一条命中的规则决定 allow/disallow。
    """
    if not rules:
        return True
    if not isinstance(rules, list):
        return True
    features = features if isinstance(features, dict) else {}
    allowed = False
    os_name = _os_name_now()
    for r in rules:
        if not isinstance(r, dict):
            continue
        match = True
        osr = r.get("os")
        if isinstance(osr, dict):
            if osr.get("name"):
                osn = str(osr["name"]).strip().lower()
                if osn != "unknown" and osn != str(os_name).lower():
                    match = False
            if match and osr.get("version"):
                try:
                    ver_str = platform.version() or platform.release() or ""
                    match = bool(re.search(str(osr["version"]), ver_str))
                except Exception:
                    match = False
            if match and osr.get("arch"):
                match = _rule_arch_match(osr["arch"])
        if match and isinstance(r.get("features"), dict):
            for fk, fv in r["features"].items():
                fkl = str(fk).lower()
                if fkl == "is_demo_user":
                    match = False
                elif "quick_play" in fkl:
                    if bool(features.get(fk, False)) != bool(fv):
                        match = False
                elif fk in features:
                    if bool(features.get(fk)) != bool(fv):
                        match = False
                if not match:
                    break
        if match:
            allowed = (str(r.get("action") or "allow").lower() == "allow")
    return allowed


def _merge_arg_lists(a, b) -> list:
    out = []
    for item in list(a or []) + list(b or []):
        if item is None:
            continue
        out.append(copy.deepcopy(item))
    return out


def _lib_dedup_key(lib: dict):
    """库去重键（参考 PCL Library/Core.cs McLibToken.Name + IsNatives：去掉第 3 段版本号，保留分类器段）。"""
    nm = str(lib.get("name") or "")
    parts = nm.split(":")
    if len(parts) >= 4 and parts[0] and parts[1]:
        return ("cls", parts[0], parts[1], parts[3])
    if len(parts) >= 2 and parts[0] and parts[1]:
        return ("main", parts[0], parts[1])
    art = ((lib.get("downloads") or {}).get("artifact") or {}).get("path")
    return ("path", str(art or id(lib)))


def _lib_version_of(lib: dict) -> str:
    parts = str(lib.get("name") or "").split(":")
    if len(parts) >= 3:
        return parts[2]
    ap = str(((lib.get("downloads") or {}).get("artifact") or {}).get("path") or "")
    return ap.rsplit("/", 2)[-2] if ap.count("/") >= 2 else ""


def _version_cmp_key(ver: str):
    """版本号自然排序键（数字段按整数比较，避免 '9.10' < '9.6' 的字典序误判）。"""
    chunks = re.findall(r"\d+|[^\d]+", str(ver or "").strip())
    out = []
    for c in chunks:
        if c.isdigit():
            out.append((0, int(c), ""))
        else:
            out.append((1, 0, c.lower()))
    return out


def _merge_libraries_lists(*lists) -> list[dict]:
    """按 GA(含分类器) 去重合并库列表：默认后传入的层覆盖同版本项；不同版本按版本号取较高者。

    规则来源：PCL CE `Library/Core.cs` `_DeduplicateMcLibTokens`（按 Name+IsNatives 去重，
    不同版本用 `McVersionComparer.CompareVersionGe` 保留较高版本）与 `JsonCompat.cs` `JsonArray.Merge`。
    """
    libs_out: list[dict] = []
    idx_by_key: dict[tuple, int] = {}
    for group in lists:
        for lib in list(group or []):
            if not isinstance(lib, dict) or not lib.get("name"):
                continue
            k = _lib_dedup_key(lib)
            if k in idx_by_key:
                pos = idx_by_key[k]
                old_v = _lib_version_of(libs_out[pos])
                new_v = _lib_version_of(lib)
                if old_v and new_v and _version_cmp_key(new_v) < _version_cmp_key(old_v):
                    # 新版本更旧（例如某中间父层残留旧版 asm/guava）：保留较高版本，不降级
                    continue
                libs_out[pos] = copy.deepcopy(lib)
            else:
                idx_by_key[k] = len(libs_out)
                libs_out.append(copy.deepcopy(lib))
    return libs_out


def merge_version_json(vanilla: dict, loader: dict, instance_name: str,
                       extra_parents: list[dict] | None = None) -> dict:
    """把加载器 JSON 与（可选的）中间继承层合并到原版 JSON 上并扁平化（移除 inheritsFrom/jar）。

    规则来源（用 Python 标准库独立实现，不逐行翻译源码）：
    - PCL `McInstance.cs` 继承链合并与自引用/递归防护；
    - PCL CE `JsonCompat.cs` `Merge`：非数组字段由子级覆盖父级，数组在继承链上拼接后按库坐标去重；
    - PCL `ModLaunch.vb:1410–1475` 与 CE `ArgumentsGame.cs:36–89`：旧 `minecraftArguments` 与现代
      `arguments.game` 同时存在时都需保留（旧版在前、现代版在后），由启动阶段按键去重时让后出现的现代/子级参数
      覆盖旧值；绝不能用 `dict.fromkeys(ma.split(" "))` 逐词去重（会把重复的 `--tweakClass` 键删掉留下孤儿值）。
    """
    vanilla = copy.deepcopy(vanilla or {})
    loader = copy.deepcopy(loader or {})

    chain_child_to_root: list[dict] = []
    seen_ids: set[str] = set()
    for layer in [loader] + list(extra_parents or []) + [vanilla]:
        if not isinstance(layer, dict) or not layer:
            continue
        lid = str(layer.get("id") or "")
        if lid and lid in seen_ids:
            continue
        if lid:
            seen_ids.add(lid)
        chain_child_to_root.append(layer)
    root_to_child = list(reversed(chain_child_to_root))

    out: dict = {}
    # 非 library/arguments 字段：从根父级向子级覆盖（子级优先级最高）；
    # 注意 releaseTime 绝不取 Forge/NeoForge 加载器 JSON 的构建日期，始终锚定原版 Minecraft 发布日期
    for layer in root_to_child:
        for k, v in layer.items():
            if k in ("libraries", "arguments", "minecraftArguments", "inheritsFrom", "jar", "releaseTime"):
                continue
            if v is not None and v != "":
                out[k] = copy.deepcopy(v)
    if vanilla.get("releaseTime"):
        out["releaseTime"] = copy.deepcopy(vanilla["releaseTime"])
    out["id"] = str(instance_name)
    out.pop("inheritsFrom", None)
    out.pop("jar", None)

    # libraries：父级在前、子级在后（子级更具体的库优先进入位置），同 GA 高版本优先
    out["libraries"] = _merge_libraries_lists(*[
        layer.get("libraries") for layer in root_to_child
    ])

    # JVM 参数：按子→父顺序收集原始条目（规则字典保留到启动时按 features 展开，与 PCL 一致）
    jvm_items: list = []
    for layer in chain_child_to_root:
        la = layer.get("arguments")
        if isinstance(la, dict) and isinstance(la.get("jvm"), list):
            jvm_items.extend(copy.deepcopy(x) for x in la["jvm"] if x is not None)

    # 游戏参数：按「优先级从低到高」排列——父级旧参数 → 子级旧参数 → 父级现代参数 → 子级现代参数，
    # 这样启动阶段 `_dedup_game_tokens`（同 key 后者覆盖前者值、位置保持首次出现）会让子级与现代格式胜出。
    game_items: list = []
    for layer in root_to_child:
        ma = str(layer.get("minecraftArguments") or "").strip()
        if not ma:
            continue
        rel = str(layer.get("releaseTime") or "")[:10]
        # PCL CE `ArgumentsGame.cs:20–22`：2013-06-17 后的旧格式若缺 --height 则补窗口尺寸占位
        if "--height" not in ma and (not rel or rel >= "2013-06-17"):
            ma = ma + " --height ${resolution_height} --width ${resolution_width}"
        game_items.extend(split_java_arguments(ma))
    for layer in root_to_child:
        la = layer.get("arguments")
        if isinstance(la, dict) and isinstance(la.get("game"), list):
            game_items.extend(copy.deepcopy(x) for x in la["game"] if x is not None)

    out["arguments"] = {"jvm": jvm_items, "game": game_items}
    out.pop("minecraftArguments", None)
    return out


# ---------------------------------------------------------------------------
# Maven 坐标与库解析
# ---------------------------------------------------------------------------

def _safe_rel_path(rel: str) -> str:
    s = str(rel or "").replace("\\", "/").lstrip("/")
    parts = s.split("/")
    if not s or any(p in ("", ".", "..") for p in parts) or ":" in s:
        raise ValueError(f"非法库相对路径：{rel!r}")
    return s


def maven_rel_path(name: str) -> str:
    parts = str(name or "").split(":")
    if len(parts) < 3:
        raise ValueError(f"非法 Maven 坐标：{name!r}")
    group, art, ver = parts[0], parts[1], parts[2]
    cls = parts[3] if len(parts) >= 4 and parts[3] else ""
    fname = f"{art}-{ver}{('-' + cls) if cls else ''}.jar"
    return f"{group.replace('.', '/')}/{art}/{ver}/{fname}"


def _lib_urls(artifact: dict | None, lib_url_root: str, rel_path: str, lib_name: str = "") -> list[str]:
    """库下载 URL 链：官方 artifact/repo → Mojang libraries → BMCLAPI /libraries 与 /maven（规则见 dl_mirrors.library_urls）。"""
    return dl_mirrors.library_urls((artifact or {}).get("url"), lib_url_root, rel_path, lib_name=lib_name)


# Mojang 官方针对 FreeType（Minecraft2Shell 漏洞）发布的替换构件坐标与 SHA1/大小（纯公开事实数据）。
# 数据表来源：PCL CE `PCL.Launcher/Resources/lwjgl-native-overrides.json` 与
# `PCL.Launcher.Core/Minecraft/Library/NativeOverrides.cs`（及 VB `ModMinecraft.vb` McFreeTypePatches，Apache-2.0）。
# 这里只提取公开坐标/哈希参数，用 Python 独立实现替换逻辑，不复制 PCL 任何二进制资源；文件仍从 Mojang/BMCLAPI 下载并逐个校验 SHA1。
_FREETYPE_PATCH_TABLE: dict[str, dict] = {
    "org.lwjgl:lwjgl-freetype:3.4.3": {"name": "org.lwjgl:lwjgl-freetype:3.4.3-mojang-2.15.0", "sha1": "134bc57b83e78a7f954a0f078093e319739d42ea", "size": 469281},
    "org.lwjgl:lwjgl-freetype:3.4.3:natives-windows": {"name": "org.lwjgl:lwjgl-freetype:3.4.3-mojang-2.15.0:natives-windows", "sha1": "f85d0f5acaa594f9e93d657f8feff85d6a427b6a", "size": 1190826},
    "org.lwjgl:lwjgl-freetype:3.4.3:natives-windows-arm64": {"name": "org.lwjgl:lwjgl-freetype:3.4.3-mojang-2.15.0:natives-windows-arm64", "sha1": "5f475c76490bb368f235017985d8d9dc6b5b5121", "size": 1043884},
    "org.lwjgl:lwjgl-freetype:3.4.3:natives-linux": {"name": "org.lwjgl:lwjgl-freetype:3.4.3-mojang-2.15.0:natives-linux", "sha1": "f20ae220999240d484896d839694b02c2a655608", "size": 1423204},
    "org.lwjgl:lwjgl-freetype:3.4.3:natives-macos": {"name": "org.lwjgl:lwjgl-freetype:3.4.3-mojang-2.15.0:natives-macos", "sha1": "6a46815640d9ce43533200986a330642a96e9590", "size": 1225020},
    "org.lwjgl:lwjgl-freetype:3.4.3:natives-macos-arm64": {"name": "org.lwjgl:lwjgl-freetype:3.4.3-mojang-2.15.0:natives-macos-arm64", "sha1": "95ef1d3420179187f0b5e1ba947329b539e73412", "size": 1125234},
    "org.lwjgl:lwjgl-freetype:3.4.1": {"name": "org.lwjgl:lwjgl-freetype:3.4.1-mojang-2.15.0.3", "sha1": "adc701da456af7e4efd08385e55428ce986739e8", "size": 465189},
    "org.lwjgl:lwjgl-freetype:3.4.1:natives-windows": {"name": "org.lwjgl:lwjgl-freetype:3.4.1-mojang-2.15.0.3:natives-windows", "sha1": "c9d78fd1df6e7ff7eff4db0126786755a6a19cd9", "size": 1190827},
    "org.lwjgl:lwjgl-freetype:3.4.1:natives-windows-arm64": {"name": "org.lwjgl:lwjgl-freetype:3.4.1-mojang-2.15.0.3:natives-windows-arm64", "sha1": "c97ff519f79011208e5fb8be9bed7743d3b6da51", "size": 1043882},
    "org.lwjgl:lwjgl-freetype:3.4.1:natives-windows-x86": {"name": "org.lwjgl:lwjgl-freetype:3.4.1-mojang-2.15.0.3:natives-windows-x86", "sha1": "cae34fec6b4622218af1e3b14af90fef58df3013", "size": 1000778},
    "org.lwjgl:lwjgl-freetype:3.4.1:natives-linux": {"name": "org.lwjgl:lwjgl-freetype:3.4.1-mojang-2.15.0.3:natives-linux", "sha1": "0a6df23d807a883883eda82941b7d0dc31813259", "size": 1423205},
    "org.lwjgl:lwjgl-freetype:3.4.1:natives-macos": {"name": "org.lwjgl:lwjgl-freetype:3.4.1-mojang-2.15.0.3:natives-macos", "sha1": "5491169c04d6fd9088d7c0e1efa58820ad26d303", "size": 1225021},
    "org.lwjgl:lwjgl-freetype:3.4.1:natives-macos-arm64": {"name": "org.lwjgl:lwjgl-freetype:3.4.1-mojang-2.15.0.3:natives-macos-arm64", "sha1": "8f1c52741cbb1ba5f5a9af7ec122dea7e3f68946", "size": 1125234},
}


def _pick_windows_natives_key(natives_map: dict) -> str | None:
    if not isinstance(natives_map, dict):
        return None
    for want in ("windows", "natives-windows"):
        if natives_map.get(want):
            return str(natives_map[want])
    for k, v in natives_map.items():
        if v and _os_name_now() in str(k).lower():
            return str(v)
    return None


def _apply_freetype_overrides(libraries: list) -> list[dict]:
    """把受 Minecraft2Shell 影响的 LWJGL FreeType 主库与对应分类器替换为 Mojang 官方修复版（内存替换，不改磁盘 JSON）。

    逻辑对应 PCL CE `NativeOverrides.cs` `_ApplyNativeLibraryOverrides` 与 `_TryGetOverride`：
    本地库（hint=local）跳过；标准 `natives` 字典条目同时替换主 artifact 与当前平台 classifiers 项；
    4 段显式 natives 分类器条目整体替换为补丁坐标且不保留 `natives` 字段，避免主 artifact 误入 classpath。
    """
    out: list[dict] = []
    for raw_lib in (libraries or []):
        if not isinstance(raw_lib, dict) or not raw_lib.get("name"):
            out.append(copy.deepcopy(raw_lib) if isinstance(raw_lib, dict) else raw_lib)
            continue
        orig = str(raw_lib.get("name"))
        entry = _FREETYPE_PATCH_TABLE.get(orig)
        if entry is None or raw_lib.get("hint") == "local":
            out.append(copy.deepcopy(raw_lib))
            continue

        lib = copy.deepcopy(raw_lib)
        new_name = str(entry["name"])
        parts = orig.split(":")
        lib_root = "https://libraries.minecraft.net/"
        if len(new_name.split(":")) >= 4:
            # 4 段显式分类器条目（如 ...:3.4.1:natives-windows）
            rel = maven_rel_path(new_name)
            clean = {k: v for k, v in lib.items() if k not in ("name", "downloads", "url", "natives")}
            clean["name"] = new_name
            clean["url"] = lib_root
            clean["downloads"] = {"artifact": {
                "path": rel, "url": f"{lib_root}{rel}",
                "sha1": entry["sha1"], "size": entry["size"],
            }}
            out.append(clean)
            continue

        # 3 段主库条目
        lib["name"] = new_name
        lib["url"] = lib_root
        dl = dict(lib.get("downloads") or {})
        rel = maven_rel_path(new_name)
        dl["artifact"] = {
            "path": rel, "url": f"{lib_root}{rel}",
            "sha1": entry["sha1"], "size": entry["size"],
        }
        nkey_raw = _pick_windows_natives_key(lib.get("natives") or {})
        if nkey_raw:
            arch = "64" if _arch_now() != "x86" else "32"
            nkey = nkey_raw.replace("${arch}", arch)
            centry = (_FREETYPE_PATCH_TABLE.get(f"{orig}:{nkey}")
                      or _FREETYPE_PATCH_TABLE.get(f"{orig}:{nkey_raw}"))
            if centry is None:
                # ${arch} 展开后与表中坐标段写法不同（如 -64 vs -x86/-windows）时，回退匹配基础 windows 分类器
                centry = _FREETYPE_PATCH_TABLE.get(f"{orig}:natives-windows")
            if centry is not None:
                cl_rel = maven_rel_path(str(centry["name"]))
                classifiers = dict(dl.get("classifiers") or {})
                classifiers[nkey] = {
                    "path": cl_rel, "url": f"{lib_root}{cl_rel}",
                    "sha1": centry["sha1"], "size": centry["size"],
                }
                dl["classifiers"] = classifiers
        lib["downloads"] = dl
        out.append(lib)
    return out


def collect_libraries(merged_json: dict, mc_root, features: dict | None = None) -> dict:
    """解析非原生类路径库、Natives 压缩包与对应下载任务。

    同时兼容两种 JSON 形态：
    - Mojang 标准：`natives` 字典 + `downloads.classifiers`；
    - PCL 拍平展开：`name` 为 `group:artifact:version:natives-windows` 且 `downloads.artifact` 指向原生 jar。
    内置 FreeType 安全补丁替换与 OptiFine classpath 置尾规则（放在核心 client.jar 之前的最后一位）。
    """
    libs_root = Path(mc_root) / "libraries"
    tasks: dict[str, dict] = {}
    natives: dict[str, dict] = {}
    classpath: list[str] = []
    optifine_classpaths: list[str] = []
    cp_seen: set[str] = set()

    def _add_task(dest: Path, urls: list, sha1: str, sha512: str, size: int):
        k = str(dest).lower()
        if k not in tasks:
            tasks[k] = {
                "dest": str(dest), "urls": urls, "sha1": sha1 or "",
                "sha512": sha512 or "", "size": int(size or 0),
            }

    def _add_cp(dest: Path, is_optifine: bool):
        k = str(dest).lower()
        if k in cp_seen:
            return
        cp_seen.add(k)
        if is_optifine:
            optifine_classpaths.append(str(dest))
        else:
            classpath.append(str(dest))

    raw_libs = _apply_freetype_overrides(list(merged_json.get("libraries") or []))
    for lib in raw_libs:
        if not isinstance(lib, dict) or not lib.get("name"):
            continue
        if not rule_allowed(lib.get("rules"), features):
            continue
        name = str(lib["name"])
        parts = name.split(":")
        is_optifine_lib = (len(parts) >= 2 and parts[0].lower() == "optifine" and parts[1].lower() == "optifine")
        dl = lib.get("downloads") or {}
        artifact = dl.get("artifact") if isinstance(dl.get("artifact"), dict) else None
        extract = lib.get("extract") or {}
        excludes = [str(x) for x in (extract.get("exclude") or [])] if isinstance(extract, dict) else []
        lib_root = str(lib.get("url") or "")

        # 情形 A：标准 Mojang natives 字典
        if isinstance(lib.get("natives"), dict):
            if artifact:
                ap = _safe_rel_path(artifact.get("path") or maven_rel_path(name))
                dest = libs_root / ap
                _add_task(dest, _lib_urls(artifact, lib_root, ap, lib_name=name), artifact.get("sha1") or "",
                          artifact.get("sha512") or "", int(artifact.get("size") or 0))
                _add_cp(dest, is_optifine_lib)
            nkey = _pick_windows_natives_key(lib["natives"])
            if nkey:
                nkey = nkey.replace("${arch}", "64" if _arch_now() != "x86" else "32")
                cl = (dl.get("classifiers") or {}).get(nkey)
                # 分类器下载项缺失时按 Maven 坐标回退拼出 natives 路径与仓库 URL（参考 PCL `Library/Core.cs:321–352` fallbackPath）
                cl_d = cl if isinstance(cl, dict) else {}
                cpath = _safe_rel_path(
                    (cl_d.get("path") or maven_rel_path(f"{name}:{nkey}")).replace(
                        "${arch}", "64" if _arch_now() != "x86" else "32"
                    )
                )
                ndest = libs_root / cpath
                _add_task(ndest, _lib_urls(cl_d if cl_d else None, lib_root, cpath, lib_name=name),
                          cl_d.get("sha1") or "", cl_d.get("sha512") or "", int(cl_d.get("size") or 0))
                if str(ndest).lower() not in {k for k in natives}:
                    natives[str(ndest).lower()] = {"path": str(ndest), "excludes": excludes}
            continue

        # 情形 B / C：显式 natives 分类器条目，或普通主库（含 mergetool:api 等分类器）
        is_native_entry = (len(parts) >= 4 and parts[3].lower().startswith("natives"))
        if artifact:
            ap = _safe_rel_path(artifact.get("path") or maven_rel_path(name))
        else:
            ap = _safe_rel_path(maven_rel_path(name))
            artifact = {"path": ap, "url": None}
        if not is_native_entry and ap.lower().endswith(".jar"):
            base_nm = ap.rsplit("/", 1)[-1].lower()
            if "-natives-" in base_nm:
                is_native_entry = True
        dest = libs_root / ap
        _add_task(dest, _lib_urls(artifact, lib_root, ap, lib_name=name), artifact.get("sha1") or "",
                  artifact.get("sha512") or "", int(artifact.get("size") or 0))
        if is_native_entry:
            natives[str(dest).lower()] = {"path": str(dest), "excludes": excludes}
        else:
            _add_cp(dest, is_optifine_lib)

    # PCL `ModLaunch.vb:1578`：OptiFine 的 classpath 总是需要放到倒数第二位（即核心 client.jar 之前）
    classpath.extend(optifine_classpaths)
    return {
        "classpath": classpath,
        "natives": list(natives.values()),
        "tasks": list(tasks.values()),
    }


def download_library_tasks(tasks: list[dict], progress_cb=None, cancel_check=None, workers: int = 6) -> None:
    """并行下载客户端库文件（全部经 net_dl 白名单与哈希校验；已存在且 sha1 匹配则秒过）。"""
    todo = []
    for t in tasks:
        dest = Path(t["dest"])
        if dest.is_file() and dest.stat().st_size > 0:
            if not t.get("sha1") and not t.get("sha512"):
                continue
            try:
                ok = _hash_matches(dest, sha1=t.get("sha1") or "", sha512=t.get("sha512") or "")
            except Exception:
                ok = False
            if ok:
                continue
        todo.append(t)
    total = len(tasks)
    done = total - len(todo)
    if progress_cb:
        progress_cb(done, total, "检查游戏运行库")
    if not todo:
        return

    lock = threading.Lock()
    errors = []

    def _one(t):
        if cancel_check and cancel_check():
            raise CancelledError("已取消下载")
        try:
            _dl_file(
                t["urls"], t["dest"], sha1=t.get("sha1") or "", sha512=t.get("sha512") or "",
                max_bytes=max(int(t.get("size") or 0) * 2 + 4 * 1024 * 1024, 64 * 1024 * 1024),
                timeout=45, cancel_check=cancel_check, expected_size=int(t.get("size") or -1),
            )
            return True, None
        except CancelledError:
            raise
        except Exception as e:
            return False, f"{Path(t['dest']).name}: {str(e)[:120]}"

    with ThreadPoolExecutor(max_workers=max(1, min(12, workers))) as pool:
        futs = [pool.submit(_one, t) for t in todo]
        for fut in as_completed(futs):
            if cancel_check and cancel_check():
                raise CancelledError("已取消下载")
            ok, err = fut.result()
            with lock:
                if ok:
                    done += 1
                else:
                    errors.append(err or "未知错误")
                if progress_cb and ((done % 3 == 0) or done == total):
                    progress_cb(done, total, f"下载游戏运行库 {done}/{total}" if not errors else f"下载运行库 {done}/{total}（部分源重试中）")
    if errors:
        raise RuntimeError("部分游戏运行库下载失败：" + "；".join(errors[:3]))


# ---------------------------------------------------------------------------
# 原版版本、官方加载器安装与 JSON 拍平
# ---------------------------------------------------------------------------

def fetch_vanilla_json(mc: str, timeout: float = 20.0) -> dict:
    manifest = fetch_json(["https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"],
                          timeout=timeout, allowed_hosts=("piston-meta.mojang.com",))
    vers = (manifest or {}).get("versions") or []
    entry = next((v for v in vers if isinstance(v, dict) and v.get("id") == mc), None)
    if not entry:
        raise ValueError(f"Minecraft 官方版本清单中找不到版本 {mc}")
    url = str(entry.get("url") or "")
    exp_sha1 = str(entry.get("sha1") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{40}", exp_sha1):
        vj = fetch_json_verified(dl_mirrors.bmclapi_meta_urls(url, mc), expected_sha1=exp_sha1, timeout=timeout)
    else:
        mojang_hosts = ("piston-meta.mojang.com", "piston-data.mojang.com", "launchermeta.mojang.com", "launcher.mojang.com")
        if (urllib.parse.urlparse(url).hostname or "").lower() not in mojang_hosts:
            raise RuntimeError(f"版本清单未提供 {mc} 的官方 SHA1 校验值，为安全起见拒绝从非官方镜像获取版本 JSON")
        vj = fetch_json([url], timeout=timeout, allowed_hosts=mojang_hosts)
    if not isinstance(vj, dict) or not vj.get("mainClass"):
        raise RuntimeError(f"Minecraft {mc} 版本 JSON 内容无效")
    return vj


def _ensure_launcher_profiles(mc_root: Path) -> None:
    mc_root = Path(mc_root)
    mc_root.mkdir(parents=True, exist_ok=True)
    lp = mc_root / "launcher_profiles.json"
    if not lp.exists():
        _atomic_write_text(lp, json.dumps({"profiles": {}, "launcherVersion": {"name": "PSL"}}, ensure_ascii=False))


def prepare_vanilla_root(vanilla_json: dict, mc: str, mc_root, progress_cb=None, cancel_check=None) -> dict:
    """把原版 JSON 与客户端 jar 下载到 mc_root/versions/<mc>/（官方安装器 --install-client 前置条件）。"""
    mc_root = Path(mc_root)
    vdir = mc_root / "versions" / mc
    vdir.mkdir(parents=True, exist_ok=True)
    vjson_path = vdir / f"{mc}.json"
    _atomic_write_text(vjson_path, json.dumps(vanilla_json, ensure_ascii=False, indent=2))
    _ensure_launcher_profiles(mc_root)

    client_dl = ((vanilla_json.get("downloads") or {}).get("client") or {})
    if not client_dl.get("url"):
        raise RuntimeError("原版 JSON 缺少 client 下载地址")
    urls = dl_mirrors.bmclapi_client_jar_urls(mc, client_dl["url"])
    if progress_cb:
        progress_cb("正在准备游戏核心 jar…")
    _dl_file(
        urls, vdir / f"{mc}.jar", sha1=client_dl.get("sha1") or "",
        max_bytes=128 * 1024 * 1024, timeout=60, cancel_check=cancel_check,
    )
    return {"version_json_path": str(vjson_path), "client_jar": str(vdir / f"{mc}.jar")}


def _maven_installer_sha1(jar_urls: list[str]) -> str:
    txt = _fetch_text_first([u + ".sha1" for u in jar_urls], max_bytes=4096, timeout=8)
    if txt:
        m = re.search(r"[0-9a-fA-F]{40}", txt)
        if m:
            return m.group(0).lower()
    return ""


def _find_installed_loader_json(mc_root: Path, kind: str, lver: str, installer_path: Path, before: set[str]) -> dict:
    versions_dir = Path(mc_root) / "versions"
    # 1) install_profile.json 里的精确 version 名称（如 neoforge-21.1.192 或 1.20.1-forge-47.2.0）
    prof_ver = ""
    try:
        with zipfile.ZipFile(installer_path) as z:
            if "install_profile.json" in z.namelist():
                prof = json.loads(z.read("install_profile.json").decode("utf-8"))
                prof_ver = str(prof.get("version") or "")
    except Exception:
        pass

    candidates: list[Path] = []
    if prof_ver:
        candidates.append(versions_dir / prof_ver / f"{prof_ver}.json")
    after_all = sorted(versions_dir.glob("*/*.json"), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    new_files = [p for p in after_all if str(p) not in before]
    lv_low = str(lver).lower()
    k_low = str(kind).lower()

    def _matches(p: Path) -> bool:
        folder = p.parent.name.lower()
        return lv_low and lv_low in folder

    ordered = []
    for p in list(candidates) + [p for p in new_files if _matches(p)] + [p for p in after_all if _matches(p)] + new_files:
        if p not in ordered:
            ordered.append(p)
    for p in ordered:
        try:
            if p.is_file():
                d = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(d, dict) and d.get("mainClass"):
                    return d
        except Exception:
            continue
    raise RuntimeError(f"{kind} 安装器执行完成但未找到生成的客户端 JSON（{lver}）")


def _preseed_installer_libraries(installer_path, mc_root, kind: str, mc: str, lver: str,
                                 log_fn=None, cancel_check=None) -> dict:
    """镜像预拉取安装器外部依赖库与 MOJMAPS 映射文件（参考 PCL CE `LoaderInstallerInstall.cs` `AnalyzeLibraries`）。

    对应原文件 322–405 行的核心思路（纯 Python 独立实现，不调用 PCL 的 forge-installer.jar / wrapper）：
    - 读取安装器内 `install_profile.json` / `version.json` 的 libraries，走国内镜像并发下载、逐个校验 SHA1/大小，
      写入 `mc_root/libraries`；随后官方 Java 安装器执行时会直接命中本地缓存，不再逐个慢速连海外 Maven 拉库；
    - 剔除由安装器自身构建/打补丁的目标 jar（`{kind}-{mc}-{lver}.jar` / `-client.jar` / `-universal.jar`），
      避免把未修补的 universal 预置进库目录导致官方安装器误判已完成；
    - `data.MOJMAPS.client` 对应的客户端映射文件按 `client_mappings` 官方哈希与 BMCLAPI/MirrorZ 镜像预下载；
    - 预拉取属于加速步骤，个别失败只记日志不阻断后续官方安装器本身重试补齐。
    """
    log_fn = log_fn or (lambda _s: None)
    mc_root = Path(mc_root)
    max_json = 32 * 1024 * 1024

    def _read_zip_json(zf, name):
        if name not in zf.namelist():
            return {}
        try:
            info = zf.getinfo(name)
            if info.file_size > max_json:
                return {}
            d = json.loads(zf.read(name).decode("utf-8-sig"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    with zipfile.ZipFile(installer_path) as zf:
        install_profile = _read_zip_json(zf, "install_profile.json")
        version_json = _read_zip_json(zf, "version.json")

    vi = install_profile.get("versionInfo") if isinstance(install_profile.get("versionInfo"), dict) else {}
    seed_libs = _merge_libraries_lists(
        version_json.get("libraries"),
        install_profile.get("libraries"),
        vi.get("libraries"),
    )

    prefix = f"{str(kind).lower()}-{str(mc).lower()}-{str(lver).lower()}"
    lib_info = collect_libraries({"libraries": seed_libs}, mc_root)
    tasks = []
    for t in lib_info.get("tasks") or []:
        base = Path(str(t.get("dest") or "")).name.lower()
        if not base or not t.get("urls"):
            continue
        if base in (f"{prefix}.jar", f"{prefix}-client.jar", f"{prefix}-universal.jar"):
            continue
        if base.endswith("-installer.jar"):
            continue
        tasks.append(t)

    preseeded = 0
    if tasks:
        log_fn(f"正在通过国内镜像预拉取 {len(tasks)} 个加载器运行库（带哈希校验，已存在自动跳过）…")
        try:
            download_library_tasks(tasks, cancel_check=cancel_check, workers=6)
            preseeded = len(tasks)
        except CancelledError:
            raise
        except Exception as e:
            log_fn(f"部分运行库镜像预拉取未完成，官方安装器将继续自动补齐：{str(e)[:100]}")

    mappings_seeded = False
    data_obj = version_json.get("data") if isinstance(version_json.get("data"), dict) else install_profile.get("data")
    mojmaps = (data_obj or {}).get("MOJMAPS") if isinstance(data_obj, dict) else None
    mclient = (mojmaps or {}).get("client") if isinstance(mojmaps, dict) else None
    if mclient:
        try:
            ms = str(mclient).strip().strip("[]")
            if "@" in ms:
                orig_coord, mtype = [x.strip() for x in ms.split("@", 1)]
                if re.fullmatch(r"[A-Za-z0-9._-]{1,32}", mtype or ""):
                    vj_path = mc_root / "versions" / str(mc) / f"{mc}.json"
                    vj = json.loads(vj_path.read_text(encoding="utf-8-sig")) if vj_path.is_file() else {}
                    cmap = ((vj.get("downloads") or {}).get("client_mappings") or {})
                    mrel = maven_rel_path(orig_coord)
                    m_rel = (mrel[:-4] + f"-mappings.{mtype}") if mrel.lower().endswith(".jar") else mrel
                    m_dest = mc_root / "libraries" / _safe_rel_path(m_rel)
                    m_sha1 = str(cmap.get("sha1") or "")
                    if not m_dest.is_file() or (m_sha1 and not _hash_matches(m_dest, sha1=m_sha1)):
                        official_m = str(cmap.get("url") or "")
                        m_urls = []
                        if official_m.startswith("https://piston-data.mojang.com"):
                            b_url = "https://bmclapi2.bangbang93.com" + official_m[len("https://piston-data.mojang.com"):]
                            m_urls.extend([b_url] + dl_mirrors.mirrorz_bmclapi_urls(b_url, nths=(0, 6)))
                        if official_m:
                            m_urls.append(official_m)
                        if m_urls:
                            _dl_file(m_urls, m_dest, sha1=m_sha1, max_bytes=64 * 1024 * 1024,
                                     timeout=60, cancel_check=cancel_check)
                    mappings_seeded = m_dest.is_file()
        except CancelledError:
            raise
        except Exception:
            pass

    return {"tasks": len(tasks), "preseeded": preseeded, "mappings": mappings_seeded}


def run_loader_client_install(kind: str, lver: str, mc: str, mc_root, work_dir, java_exe,
                              log_fn=None, cancel_check=None) -> dict:
    """安装 Forge/NeoForge 客户端（调官方 --install-client）或拉取 Fabric profile JSON，返回加载器版本 JSON。

    安装器与元数据 URL 顺序参考 PCL CE `LoaderInstallerInstall.cs:221–227, 290–294`：BMCLAPI 镜像在前、官方源在后。
    """
    kind = str(kind or "").lower()
    lver = str(lver or "").strip()
    mc_root = Path(mc_root)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    log_fn = log_fn or (lambda _s: None)

    if kind == "fabric":
        log_fn("正在拉取 Fabric 客户端配置…")
        prof = fetch_json([
            f"https://bmclapi2.bangbang93.com/fabric-meta/v2/versions/loader/{mc}/{lver}/profile/json",
            f"https://meta.fabricmc.net/v2/versions/loader/{mc}/{lver}/profile/json",
        ], timeout=20)
        if not isinstance(prof, dict) or not prof.get("mainClass"):
            raise RuntimeError("Fabric profile JSON 无效")
        return prof

    if kind == "neoforge":
        rel = f"net/neoforged/neoforge/{lver}/neoforge-{lver}-installer.jar"
        official_base = "https://maven.neoforged.net/releases/"
        urls = [f"https://bmclapi2.bangbang93.com/maven/{rel}", official_base + rel]
    elif kind == "forge":
        coord = f"{mc}-{lver}" if not lver.startswith(f"{mc}-") else lver
        lver_clean = coord.split("-", 1)[1] if coord.startswith(f"{mc}-") else lver
        rel = f"net/minecraftforge/forge/{mc}-{lver_clean}/forge-{mc}-{lver_clean}-installer.jar"
        official_base = "https://maven.minecraftforge.net/"
        urls = [f"https://bmclapi2.bangbang93.com/maven/{rel}", official_base + rel]
        lver = lver_clean
    else:
        raise ValueError(f"暂不支持的模组加载器类型：{kind}（支持 NeoForge / Forge / Fabric）")

    installer_path = work_dir / f"{kind}-{lver}-installer.jar"
    # SHA1 只能从官方 Maven 拉取（镜像同时控制 jar 和 sha1 时，镜像哈希形同虚设）；拉不到绝不执行
    sha1 = _maven_installer_sha1([official_base + rel])
    if not re.fullmatch(r"[0-9a-f]{40}", str(sha1 or "").strip().lower()):
        raise RuntimeError(f"暂时无法从官方 Maven 获取 {kind.title()} 安装器 SHA1 校验值，为安全起见未下载/运行安装器，请检查网络后重试")
    sha1 = str(sha1).strip().lower()

    log_fn(f"正在下载 {kind.title()} {lver} 官方安装器…")
    _dl_file(urls, installer_path, sha1=sha1, max_bytes=128 * 1024 * 1024, timeout=60, cancel_check=cancel_check)

    # 校验安装器包结构与入口类（与 server/loader_install.py 同一安全标准：两个文件都必须存在）
    from .loader_install import verify_installer_archive
    ok_arc, why_arc = verify_installer_archive(installer_path, rel, "")
    if not ok_arc:
        installer_path.unlink(missing_ok=True)
        raise ValueError("下载的安装器校验失败：" + why_arc)

    # 先用国内镜像把安装器外部依赖库预拉取到 libraries/（带 SHA1 校验），让官方安装器内部直接命中缓存
    _preseed_installer_libraries(installer_path, mc_root, kind, mc, lver, log_fn=log_fn, cancel_check=cancel_check)

    _ensure_launcher_profiles(mc_root)
    versions_dir = mc_root / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    before = {str(p) for p in versions_dir.glob("*/*.json")}

    java_console = Path(java_exe)
    if java_console.name.lower() == "javaw.exe":
        j2 = java_console.with_name("java.exe")
        if j2.is_file():
            java_console = j2

    log_path = work_dir / f"{kind}-client-install-{int(time.time())}.log"
    cmd = [
        str(java_console),
        "-Djava.net.preferIPv4Stack=true",
        "-Djava.awt.headless=true",
        "-jar", str(installer_path),
        "--install-client", str(mc_root),
    ]
    log_fn(f"正在运行官方安装器安装 {kind.title()} 客户端（首次需下载若干依赖，请稍候）…")
    with open(log_path, "wb") as lf:
        proc = subprocess.Popen(
            cmd, cwd=str(mc_root), stdout=lf, stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
        deadline = time.time() + 900
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            if cancel_check and cancel_check():
                try:
                    proc.kill()
                except Exception:
                    pass
                raise CancelledError("已取消安装")
            if time.time() > deadline:
                try:
                    proc.kill()
                except Exception:
                    pass
                raise RuntimeError("官方客户端安装超时（15 分钟未完成）")
            time.sleep(0.5)

    if rc != 0:
        tail = ""
        try:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-1600:]
        except Exception:
            pass
        raise RuntimeError(f"{kind.title()} 客户端安装失败（退出码 {rc}）：{tail.strip()[-600:]}")

    loader_json = _find_installed_loader_json(mc_root, kind, lver, installer_path, before)
    log_fn(f"{kind.title()} 客户端环境安装完成")
    return loader_json


def _safe_version_id(vid: str) -> bool:
    s = str(vid or "").strip()
    if not s or len(s) > 128 or s.startswith(".") or ".." in s:
        return False
    return not any(c in s for c in ("/", "\\", ":", "\x00"))


def resolve_inheritance_parents(loader_json: dict, mc_root, vanilla_json: dict | None = None,
                                max_depth: int = 16) -> list[dict]:
    """沿 `inheritsFrom` 从磁盘 `versions/<id>/<id>.json` 解析中间父层（按子→父顺序返回）。

    规则参考 PCL `McInstance.cs:512–546` 与 `Library/Core.cs:93–129`：
    - 遇到空 `inheritsFrom`、等于原版 id 或循环引用即停止；自引用/互引用不会死循环；
    - 超过 `max_depth` 或读取到非 `dict` / 含非法路径字符的版本 id 时抛出清晰异常，防止脏配置静默丢参；
    - 不修改任何磁盘文件。
    """
    mc_root = Path(mc_root)
    van_id = str((vanilla_json or {}).get("id") or "")
    seen: set[str] = set()
    cur_folder_id = str((loader_json or {}).get("id") or "")
    if cur_folder_id:
        seen.add(cur_folder_id)
    out: list[dict] = []

    nxt = str((loader_json or {}).get("inheritsFrom") or "").strip()
    depth = 0
    while nxt:
        if not _safe_version_id(nxt):
            raise RuntimeError(f"加载器 JSON 的 inheritsFrom 包含非法版本目录名：{nxt!r}")
        # 自引用忽略（PCL `McInstance.cs:519–525`）；原版父级由 vanilla_json 统一合并
        if (cur_folder_id and nxt == cur_folder_id) or (van_id and nxt == van_id):
            break
        if nxt in seen:
            raise RuntimeError(f"检测到版本继承循环（inheritsFrom 指向已出现过的 {nxt}）")
        if depth >= max_depth:
            raise RuntimeError(f"版本继承层级过深（超过 {max_depth} 层，疑似异常配置）")
        seen.add(nxt)
        pjson = mc_root / "versions" / nxt / f"{nxt}.json"
        if not pjson.is_file():
            raise RuntimeError(f"继承链父级版本 JSON 不存在：versions/{nxt}/{nxt}.json")
        try:
            pdata = json.loads(pjson.read_text(encoding="utf-8-sig"))
        except Exception as e:
            raise RuntimeError(f"父级版本 JSON 解析失败（{nxt}）：{e}") from e
        if not isinstance(pdata, dict):
            raise RuntimeError(f"父级版本 JSON 内容无效（{nxt}）")
        out.append(pdata)
        depth += 1
        cur_folder_id = nxt
        nxt = str(pdata.get("inheritsFrom") or "").strip()
    return out


def ensure_instance_client_json_and_jar(mc_root, instance_dir, instance_name: str, vanilla_json: dict, loader_json: dict) -> dict:
    """生成实例目录下的拍平 `<instance_name>.json`，并把对应核心 jar 放到 `<instance_name>.jar`。

    升级点（规则来源 PCL `McInstance.cs` / `Library/Core.cs` `_ResolveMcLibRealInstance` 与 `_AddClientJarToken`）：
    - 支持从磁盘解析中间多级 `inheritsFrom`（带循环/非法 id/深度防护），再与原版 JSON 合并；
    - 若合并前链上出现 `"jar": "<version_id>"` 字段，按它定位客户端核心版本；否则优先使用原版/真实核心版本目录中的 jar；
    - 客户端 jar 下载回退链加入 BMCLAPI 镜像优先（不再只回退单一官方 URL）。
    """
    mc_root = Path(mc_root)
    instance_dir = Path(instance_dir)
    instance_dir.mkdir(parents=True, exist_ok=True)
    mc = str(vanilla_json.get("id") or "")
    extra_parents = resolve_inheritance_parents(loader_json, mc_root, vanilla_json)

    jar_id = ""
    for layer in [loader_json] + extra_parents:
        cand = str((layer or {}).get("jar") or "").strip()
        if cand and _safe_version_id(cand):
            jar_id = cand
            break

    src_jar: Path | None = None
    client_dl: dict = {}
    if jar_id:
        # `jar` 字段指定了客户端核心版本目录
        jdir = mc_root / "versions" / jar_id
        src_jar = jdir / f"{jar_id}.jar"
        jjson_p = jdir / f"{jar_id}.json"
        if jjson_p.is_file():
            try:
                jd = json.loads(jjson_p.read_text(encoding="utf-8-sig"))
                if isinstance(jd, dict):
                    client_dl = (jd.get("downloads") or {}).get("client") or {}
            except Exception:
                pass
        if not client_dl and jar_id == mc:
            client_dl = (vanilla_json.get("downloads") or {}).get("client") or {}
    else:
        # 依次找第一个本地已有 jar 或明确给出 client 下载地址的版本层（通常是原版 vanilla 层）
        for layer in [loader_json] + extra_parents + [vanilla_json]:
            lid = str((layer or {}).get("id") or mc or "")
            if not _safe_version_id(lid):
                continue
            pjar = mc_root / "versions" / lid / f"{lid}.jar"
            dl_c = (layer.get("downloads") or {}).get("client") or {}
            if pjar.is_file():
                src_jar, client_dl = pjar, (dl_c if dl_c else (client_dl or ((vanilla_json.get("downloads") or {}).get("client") or {})))
                break
            if dl_c.get("url") or dl_c.get("sha1"):
                src_jar, client_dl = pjar, dl_c
                break
        if src_jar is None:
            src_jar = mc_root / "versions" / mc / f"{mc}.jar"
            client_dl = (vanilla_json.get("downloads") or {}).get("client") or {}

    merged = merge_version_json(vanilla_json, loader_json, instance_name, extra_parents=extra_parents)
    _atomic_write_text(instance_dir / f"{instance_name}.json", json.dumps(merged, ensure_ascii=False, indent=2))

    dst_jar = instance_dir / f"{instance_name}.jar"
    exp_sha1 = str(client_dl.get("sha1") or (vanilla_json.get("downloads") or {}).get("client", {}).get("sha1") or "")
    if not dst_jar.is_file() or (exp_sha1 and not _hash_matches(dst_jar, sha1=exp_sha1)):
        if src_jar is not None and src_jar.is_file():
            shutil.copy2(str(src_jar), str(dst_jar))
        else:
            dl_url = str(client_dl.get("url") or "")
            if not dl_url:
                raise RuntimeError("缺少客户端核心 jar，无法继续")
            van_client = (vanilla_json.get("downloads") or {}).get("client") or {}
            bm_urls = dl_mirrors.bmclapi_client_jar_urls(jar_id or mc, dl_url)
            urls_ordered = [u for u in bm_urls if "bmclapi2.bangbang93.com" in u] + [u for u in bm_urls if "bmclapi2.bangbang93.com" not in u]
            _dl_file(urls_ordered, dst_jar, sha1=str(client_dl.get("sha1") or van_client.get("sha1") or ""),
                     max_bytes=128 * 1024 * 1024)
    return merged


# ---------------------------------------------------------------------------
# Assets 与 Natives 与 Logging
# ---------------------------------------------------------------------------

def _minimal_log4j_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Configuration status="WARN"><Appenders>'
        '<Console name="SysOut" target="SYSTEM_OUT"><PatternLayout pattern="[%d{HH:mm:ss} %level] %msg%n"/></Console>'
        '</Appenders><Loggers><Root level="info"><AppenderRef ref="SysOut"/></Root></Loggers></Configuration>'
    )


def prepare_logging_config(vanilla_json: dict, mc_root) -> str:
    mc_root = Path(mc_root)
    cl = ((vanilla_json.get("logging") or {}).get("client") or {})
    f0 = cl.get("file") or {}
    fid = str(f0.get("id") or "client-psl.xml")
    fid_safe = re.sub(r"[^0-9A-Za-z._-]", "", fid) or "client-psl.xml"
    dest = mc_root / "assets" / "log_configs" / fid_safe
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        if f0.get("url"):
            try:
                _dl_file(dl_mirrors.bmclapi_meta_urls(f0["url"]), dest, sha1=f0.get("sha1") or "", max_bytes=2 * 1024 * 1024, timeout=20)
            except Exception:
                _atomic_write_text(dest, _minimal_log4j_xml())
        else:
            _atomic_write_text(dest, _minimal_log4j_xml())
    return str(dest)


def _safe_asset_rel(key) -> str | None:
    """资源索引对象名（如 `minecraft/sounds/...`）的路径安全校验：拒绝盘符、绝对路径与 `..` 穿越。"""
    s = str(key or "").replace("\\", "/")
    if not s or s.startswith("/") or ":" in s or "\x00" in s:
        return None
    parts = [p for p in s.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return None
    for p in parts:
        if p.endswith(".") or p.endswith(" ") or len(p) > 200:
            return None
    return "/".join(parts)


def _link_or_copy(src: Path, dst: Path):
    """同盘优先硬链接（秒级且零额外占用），不支持硬链接或目标已存在时回退覆盖复制。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(str(src), str(dst))
        return
    except FileExistsError:
        try:
            if src.stat().st_size == dst.stat().st_size and os.path.samefile(str(src), str(dst)):
                return
        except Exception:
            pass
        try:
            dst.unlink(missing_ok=True)
        except Exception:
            pass
        try:
            os.link(str(src), str(dst))
            return
        except Exception:
            pass
    except Exception:
        pass
    shutil.copy2(str(src), str(dst))


def ensure_assets(vanilla_json: dict, mc_root, log_fn=None, cancel_check=None, instance_dir=None) -> dict:
    """下载 assetIndex 并并行补齐资源对象，处理索引根级 `virtual` / `map_to_resources` 落盘规则。

    落盘规则（参考 PCL2-CE `Minecraft/GameAssets/GameAssets.cs:147–164`，独立 Python 实现）：
    - `map_to_resources == true` → `<instance_dir>/resources/<对象路径>`（用实例独立目录，非共享 `mc_root`）；
    - `virtual == true` → `<mc_root>/assets/virtual/legacy/<对象路径>`（与 `build_launch_command` 的 `${game_assets}` 对齐）；
    - 默认 → `<mc_root>/assets/objects/<hh>/<hash>`。
    虚拟/映射资源统一先把哈希对象下到 `objects` 池（同一 hash 只下一份、SHA1 强校验），再本地硬链接/复制到目标路径。
    个别非关键资源失败不阻断进服。
    """
    log_fn = log_fn or (lambda _s: None)
    mc_root = Path(mc_root)
    inst_root = Path(instance_dir) if instance_dir is not None else mc_root
    ai = vanilla_json.get("assetIndex") or {}
    idx_id = str(ai.get("id") or vanilla_json.get("assets") or "legacy")
    assets_root = mc_root / "assets"
    idx_path = assets_root / "indexes" / f"{idx_id}.json"
    idx_path.parent.mkdir(parents=True, exist_ok=True)

    if ai.get("url"):
        if not idx_path.exists() or (ai.get("sha1") and not _hash_matches(idx_path, sha1=ai["sha1"])):
            _dl_file(dl_mirrors.bmclapi_meta_urls(ai["url"]), idx_path, sha1=ai.get("sha1") or "", max_bytes=32 * 1024 * 1024, timeout=40, cancel_check=cancel_check)
    if not idx_path.is_file():
        raise RuntimeError("资源索引 assetIndex 不可用")

    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    objects = (idx or {}).get("objects") or {}
    is_map = (idx or {}).get("map_to_resources") is True
    is_virtual = (not is_map) and ((idx or {}).get("virtual") is True)

    objects_root = assets_root / "objects"
    pool_have: dict[str, tuple[int, Path]] = {}
    pool_missing: dict[str, tuple[int, Path]] = {}
    place_items: list[tuple[Path, int, str]] = []  # (目标路径, 期望大小, hash)
    total = len(objects)
    skipped_unsafe = 0

    for name, meta in objects.items():
        h = str((meta or {}).get("hash") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{40}", h):
            continue
        sz = int((meta or {}).get("size") or 0)
        pool_p = objects_root / h[:2] / h
        ok_pool = pool_p.is_file() and (sz <= 0 or pool_p.stat().st_size == sz)
        if ok_pool:
            pool_have[h] = (sz, pool_p)
        else:
            pool_missing.setdefault(h, (sz, pool_p))

        if is_map or is_virtual:
            rel = _safe_asset_rel(name)
            if not rel:
                skipped_unsafe += 1
                continue
            base_dir = (inst_root / "resources") if is_map else (assets_root / "virtual" / "legacy")
            dst = (base_dir / Path(*rel.split("/"))).resolve()
            base_res = base_dir.resolve()
            if str(dst).lower().startswith(str(base_res).lower() + os.sep):
                place_items.append((dst, sz, h))
            else:
                skipped_unsafe += 1

    unique_total = len(pool_have) + len(pool_missing)
    have = len(pool_have)
    log_fn(f"资源文件：共 {unique_total} 个，本机已有 {have} 个，需下载 {len(pool_missing)} 个")
    missing_n = len(pool_missing)

    def _fetch_obj(h: str, sz: int, p: Path, urls: list[str]) -> bool:
        mb = max(sz * 3 + 1024 * 1024, 16 * 1024 * 1024)
        _dl_file(urls, p, sha1=h, max_bytes=mb, timeout=30, cancel_check=cancel_check, expected_size=sz)
        return True

    still_failed = []
    if missing_n:
        # 第 1 轮（官方 CDN 优先）
        missing_items = [(h, sz, p) for h, (sz, p) in pool_missing.items()]
        remaining = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = {pool.submit(_fetch_obj, h, sz, p, dl_mirrors.asset_object_urls(h)): (h, sz) for (h, sz, p) in missing_items}
            completed = 0
            for fut in as_completed(futs):
                if cancel_check and cancel_check():
                    raise CancelledError("已取消下载")
                item = futs[fut]
                try:
                    if not fut.result():
                        remaining.append(item)
                except Exception:
                    remaining.append(item)
                completed += 1
                if completed % 60 == 0 or completed == missing_n:
                    log_fn(f"正在下载游戏资源 {completed}/{missing_n}（镜像补充 {len(remaining)} 项）…")

        # 第 2 轮：剩余项镜像优先再试一次
        if remaining:
            with ThreadPoolExecutor(max_workers=6) as pool:
                futs = {pool.submit(_fetch_obj, h, sz, pool_missing[h][1], list(reversed(dl_mirrors.asset_object_urls(h)))): (h, sz) for (h, sz) in remaining}
                for fut in as_completed(futs):
                    try:
                        if not fut.result():
                            still_failed.append(futs[fut])
                    except Exception:
                        still_failed.append(futs[fut])

    # 本地把对象池映射到 virtual/legacy 或实例 resources 目录（已在位的快速跳过）
    place_failed = 0
    placed = 0
    for dst, sz, h in place_items:
        if dst.is_file() and (sz <= 0 or dst.stat().st_size == sz):
            continue
        pool_p = objects_root / h[:2] / h
        if not pool_p.is_file() or (sz > 0 and pool_p.stat().st_size != sz):
            place_failed += 1
            continue
        try:
            _link_or_copy(pool_p, dst)
            if sz <= 0 or dst.stat().st_size == sz:
                placed += 1
            else:
                place_failed += 1
        except Exception:
            place_failed += 1
    if place_items or skipped_unsafe:
        log_fn(f"虚拟/映射资源已就位 {len(place_items) - place_failed}/{len(place_items)} 项")

    return {
        "total": total, "missing": missing_n,
        "failed": len(still_failed) + place_failed,
        "placed": placed, "index_id": idx_id,
    }


def _choose_natives_dir(instance_dir, instance_name: str) -> Path:
    """Natives 目录选择（参考 PCL `GameLaunch.Natives` `Natives.cs:101–119`）：
    默认 `<instance_dir>/<instance_name>-natives`；若路径含中文等非 ASCII 字符（朋友把软件放在中文目录下），
    自动回退到纯 ASCII 的独立目录（按实例路径哈希隔离），避免 Windows 下 LWJGL/JNI 加载 dll 失败闪退。
    """
    preferred = Path(instance_dir) / f"{instance_name}-natives"
    try:
        if str(preferred).isascii():
            return preferred
    except Exception:
        pass
    tag = hashlib.sha1(str(Path(instance_dir).resolve()).encode("utf-8", errors="ignore")).hexdigest()[:12]
    candidates = [
        Path(tempfile.gettempdir()) / "psl-natives" / tag,
        Path(os.environ.get("ProgramData") or "C:/ProgramData") / "PSL" / "natives" / tag,
    ]
    for c in candidates:
        try:
            if str(c).isascii():
                c.mkdir(parents=True, exist_ok=True)
                return c
        except Exception:
            continue
    return preferred


def extract_natives(natives_list: list[dict], instance_dir, instance_name: str, log_fn=None) -> str:
    """把原生压缩包里的 `.dll`（非 Windows 含 `.so`/`.dylib`）解压到实例 natives 目录。

    - 带 zip-slip 路径穿越防护、`META-INF/` 与 `extract.exclude` 排除；非 ASCII 路径自动回退到纯 ASCII 目录。
    - 解压完成后清理该专属目录中本次未出现的旧原生动态库（防切换 LWJGL/Forge 版本后新旧 dll 混用冲突），
      占用中的文件跳过不阻断启动（同 PCL `Natives.cs` `_CleanupStaleNatives`）。
    """
    log_fn = log_fn or (lambda _s: None)
    ndir = _choose_natives_dir(instance_dir, instance_name)
    ndir.mkdir(parents=True, exist_ok=True)
    ndir_res = ndir.resolve()
    exts = (".dll", ".so", ".dylib") if os.name != "nt" else (".dll",)
    count = 0
    kept: set[str] = set()
    for item in natives_list:
        p = Path(item["path"])
        if not p.is_file():
            continue
        excludes = [str(x).lower() for x in (item.get("excludes") or [])]
        try:
            with zipfile.ZipFile(p) as z:
                for info in z.infolist():
                    fn = info.filename.replace("\\", "/")
                    if not fn or info.is_dir():
                        continue
                    low = fn.lower()
                    if low.startswith("meta-inf/") or not low.endswith(exts):
                        continue
                    if any(low.startswith(ex) for ex in excludes if ex):
                        continue
                    target = (ndir / fn).resolve()
                    if not str(target).lower().startswith(str(ndir_res).lower() + os.sep):
                        continue
                    kept.add(os.path.normcase(str(target)))
                    target.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        if target.is_file() and target.stat().st_size == info.file_size:
                            count += 1
                            continue
                        with z.open(info) as src, open(target, "wb") as out:
                            shutil.copyfileobj(src, out)
                        count += 1
                    except PermissionError:
                        # 游戏运行中原生 dll 被锁定时保留旧文件（同 PCL）
                        continue
        except zipfile.BadZipFile:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
            raise RuntimeError(f"原生库文件损坏：{p.name}")

    # 清理残留的过期动态库（只删本实例专属目录下的原生库扩展名文件，不动其他文件与子目录结构）
    if kept:
        try:
            for f in ndir.rglob("*"):
                try:
                    if not f.is_file() or f.suffix.lower() not in exts:
                        continue
                    key = os.path.normcase(str(f.resolve()))
                except Exception:
                    continue
                if key not in kept:
                    try:
                        f.unlink(missing_ok=True)
                        log_fn(f"已清理过期原生库残留：{f.name}")
                    except (PermissionError, OSError):
                        log_fn(f"旧原生库正被占用，跳过清理：{f.name}")
        except Exception:
            pass
    return str(ndir)


# ---------------------------------------------------------------------------
# authlib-injector 与登录账号票据
# ---------------------------------------------------------------------------

def ensure_authlib_injector(game_root, timeout: float = 30.0) -> str:
    """下载并用官方 latest.json 公布的 SHA256 强校验 authlib-injector.jar，返回本地 jar 路径。"""
    meta = fetch_json([
        "https://authlib-injector.yushi.moe/artifact/latest.json",
        "https://bmclapi2.bangbang93.com/mirrors/authlib-injector/artifact/latest.json",
    ], timeout=15)
    url = str(meta.get("download_url") or "").strip()
    sha256 = str(((meta.get("checksums") or {}).get("sha256")) or "").strip().lower()
    if not url or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise RuntimeError("authlib-injector 官方元数据缺少有效下载地址或 SHA256")
    url = _https_url(url)
    mir = url.replace("https://authlib-injector.yushi.moe", "https://bmclapi2.bangbang93.com/mirrors/authlib-injector")
    urls = [url, mir] if mir != url else [url]

    folder = Path(game_root) / "authlib-injector"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "authlib-injector.jar"
    if dest.is_file() and _sha256_file(dest) == sha256:
        return str(dest)

    # 先下到带哈希后缀的临时路径，通过 net_dl 校验完整性后自行核对官方 SHA256 再原子替换
    tmp_dl = folder / f"authlib-injector-{sha256[:16]}.dl"
    _dl_file(urls, tmp_dl, max_bytes=64 * 1024 * 1024, timeout=timeout, overwrite=True)
    if _sha256_file(tmp_dl) != sha256:
        tmp_dl.unlink(missing_ok=True)
        raise RuntimeError("authlib-injector 下载文件 SHA256 校验失败，已丢弃")
    os.replace(str(tmp_dl), str(dest))
    return str(dest)


def _find_current_account():
    st = accounts._load_store()
    arr = [a for a in (st.get("accounts") or []) if isinstance(a, dict) and a.get("id")]
    aid = str(st.get("active_id") or "")
    acc = next((a for a in arr if str(a.get("id")) == aid), None)
    if not acc and arr:
        acc = arr[0]
    return acc


def account_public_summary() -> dict:
    """给前端展示的脱敏登录账号摘要（绝不含 access_token / refresh_token）。"""
    try:
        acc = _find_current_account()
        if not isinstance(acc, dict):
            return {"found": False, "name": "", "type": "", "label": "未登录账号（点击左上角头像登录）"}
        is_ms = (acc.get("type") == "microsoft")
        has_tok = bool(str(acc.get("access_token") or "").strip())
        label = (f"微软正版 · {acc.get('name') or ''}" if is_ms else f"皮肤站（{acc.get('server_name') or '第三方'}）· {acc.get('name') or ''}")
        if not has_tok:
            label += "（票据待刷新）"
        return {
            "found": True,
            "name": str(acc.get("name") or ""),
            "type": "msa" if is_ms else "yggdrasil",
            "label": label,
            "has_token": has_tok,
        }
    except Exception:
        return {"found": False, "name": "", "type": "", "label": "账号状态读取失败"}


def prepare_launch_account(mc_root) -> dict:
    """内部使用：读取当前活动账号并确保票据可用（必要时刷新），返回启动参数所需字段（绝不外泄到接口）。"""
    acc = _find_current_account()
    if not isinstance(acc, dict):
        raise RuntimeError("尚未登录游戏账号：请先点击窗口左上角头像，登录微软正版或第三方皮肤站账号后再启动。")

    is_ms = (acc.get("type") == "microsoft")
    aid = str(acc.get("id") or "")
    now = time.time()
    refreshed_at = float(acc.get("refreshed_at") or 0)
    # 票据过旧（微软 >20h、Yggdrasil >2h）或缺失时主动刷新一次；刷新失败若仍有 token 先尝试现有票据
    need_refresh = (not acc.get("access_token")) or (is_ms and now - refreshed_at > 20 * 3600) or ((not is_ms) and now - refreshed_at > 2 * 3600)
    if need_refresh and aid:
        try:
            accounts.refresh_account(aid)
            acc = _find_current_account() or acc
        except Exception:
            pass

    access_token = str(acc.get("access_token") or "").strip()
    uuid_hex = re.sub(r"[^0-9a-fA-F]", "", str(acc.get("uuid") or ""))[:32].lower()
    name = str(acc.get("name") or "").strip()
    if not name or not uuid_hex or not access_token:
        raise RuntimeError("游戏登录票据不完整，请点击左上角头像重新登录后再启动。")

    out = {
        "type": "msa" if is_ms else "yggdrasil",
        "name": name,
        "uuid": uuid_hex,
        "access_token": access_token,
        # PCL ModLaunch.vb:1525 与 CE ArgumentsGame.cs:217：${user_type} 对微软/第三方一律填 msa（#1221）
        "user_type": "msa",
        "client_id": str(acc.get("client_id") or "0") or "0",
        "authlib_base": "",
        "authlib_jar": "",
        "ygg_prefetched_b64": "",
    }
    if not is_ms:
        base = str(acc.get("server_url") or "").strip().rstrip("/")
        if not base:
            raise RuntimeError("第三方皮肤站缺少服务器地址，请重新登录该皮肤站账号。")
        if base.endswith("/authserver"):
            base = base[: -len("/authserver")]
        out["authlib_base"] = base
        out["authlib_jar"] = ensure_authlib_injector(mc_root)
        # 预取认证服务器元数据（authlib-injector 官方推荐 prefetched，避免游戏内再次请求）；失败不阻断（agent 会自行拉取）
        txt = _fetch_text_first([base], max_bytes=2 * 1024 * 1024, timeout=10)
        if txt:
            out["ygg_prefetched_b64"] = base64.b64encode(txt.encode("utf-8")).decode("ascii")
    return out


# ---------------------------------------------------------------------------
# 启动命令组装、servers.dat 与 javaw 拉起
# ---------------------------------------------------------------------------

def _expand_rule_items(items, features: dict | None = None) -> list[str]:
    out = []
    for item in (items or []):
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            if not rule_allowed(item.get("rules"), features):
                continue
            val = item.get("value")
            if isinstance(val, str):
                out.append(val)
            elif isinstance(val, list):
                out.extend(str(x) for x in val if x is not None)
    return out


def _fix_module_path_token(token: str, libs_dir: str) -> str:
    """将 -p / --module-path 值中相对的 libraries/... 段转为 mc_root 下绝对路径（保持分隔符 ; 连接）。"""
    if not token:
        return token
    sep = ";" if os.name == "nt" else ":"
    segs = token.split(sep)
    changed = False
    out = []
    libs_norm = libs_dir.replace("\\", "/").rstrip("/")
    for s in segs:
        ss = s.strip()
        low = ss.replace("\\", "/")
        if low.startswith("libraries/") or low.startswith("./libraries/"):
            rel = low.split("libraries/", 1)[1]
            out.append(libs_norm + "/" + rel)
            changed = True
        else:
            out.append(s)
    return sep.join(out) if changed else token


def split_java_arguments(arg: str) -> list[str]:
    """把 `minecraftArguments` 等单行字符串切分为 argv 元素列表（供 `Popen(list)` 直接使用）。

    参考 PCL `ModLaunch.vb:1585–1614` `SplitJavaArguments`（换行合并为单个空格、`\\"` 转义双引号、双引号内空格不拆分）。
    差异说明：PCL 最后仍拼回一整条命令行字符串因此保留外层引号；本函数产出 Python argv 列表（由 subprocess 自动加引号），
    故剥掉仅起定界作用的引号、保留值内部空格与转义出的字面引号，避免路径被二次包裹引号。
    """
    s = re.sub(r"[\r\n]+", " ", str(arg or "")).strip()
    if not s:
        return []
    tokens: list[str] = []
    cur: list[str] = []
    started = False
    in_quotes = False
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            j = i
            while j < n and s[j] == "\\":
                j += 1
            nbs = j - i
            if j < n and s[j] == '"':
                cur.append("\\" * (nbs // 2))
                started = True
                if nbs % 2 == 1:
                    cur.append('"')
                else:
                    in_quotes = not in_quotes
                i = j + 1
            else:
                cur.append("\\" * nbs)
                started = True
                i = j
            continue
        if c == '"':
            in_quotes = not in_quotes
            started = True
            i += 1
            continue
        if c in (" ", "\t") and not in_quotes:
            if cur or started:
                tokens.append("".join(cur))
                cur = []
                started = False
            i += 1
            continue
        cur.append(c)
        started = True
        i += 1
    if cur or started:
        tokens.append("".join(cur))
    return tokens


def _vb_leading_val_nonzero(rest: str) -> bool:
    """对应 PCL 中 VB `Val(s) <> 0` 判定：取前导数值部分；非数值或数值为 0 均返回 False。"""
    m = re.match(r"^[\s]*[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?", str(rest or ""))
    if not m:
        return False
    try:
        return float(m.group(0).replace("d", "e").replace("D", "E")) != 0.0
    except Exception:
        return False


def _is_next_flag_token(s: str) -> bool:
    """PCL `DeduplicateJavaArguments` 中的「下一个 token 是否新参数」判定：
    `s.StartsWith("-") AndAlso Val(s.AfterFirst("-")) = 0` —— 因此 `-50` 等负数会被识别为值而非 flag！
    """
    st = str(s or "")
    return st.startswith("-") and not _vb_leading_val_nonzero(st[1:])


def deduplicate_java_arguments(args: list[str], is_jvm_args: bool) -> list[str]:
    """按 PCL `ModLaunch.vb:1618–1656` `DeduplicateJavaArguments` 规则独立实现参数去重：
    - 非 `-` 开头、末尾无后继、或后继是新 flag（负数不算新 flag）时按单参数处理：完全相同的单参数只保留一次；
    - 键值对 `--key value`：游戏参数除 `--tweakClass` 外，相同 key 以**新值覆盖旧值**（保留首次出现位置）；
      `--tweakClass`（允许多个不同值并存）与 JVM 参数只丢弃**键与值都完全相同**的重复对。
    """
    out: list[str] = []
    i = 0
    n = len(args)
    while i < n:
        key = str(args[i])
        if (not key.startswith("-")) or (i + 1 >= n) or _is_next_flag_token(str(args[i + 1])):
            i += 1
            if key not in out:
                out.append(key)
            continue
        value = str(args[i + 1])
        i += 2
        skip_add = False
        # VB `For j = 0 To Result.Count - 2` 上界为 len(out)-2（含），对应 Python range(0, len(out)-1)
        for j in range(0, max(0, len(out) - 1)):
            if out[j] != key:
                continue
            if not is_jvm_args and key != "--tweakClass":
                out[j + 1] = value
                skip_add = True
                break
            if out[j + 1] == value:
                skip_add = True
                break
        if not skip_add:
            out.append(key)
            out.append(value)
    return out


def _dedup_jvm_tokens(tokens: list[str]) -> list[tuple[str, ...]]:
    """JVM 参数去重并保持为分组 tuple 列表（供调用方过滤 `-Xmx` 与展开），剔除 PCL 指定的 256M 直接内存上限。"""
    cleaned_in = [str(t) for t in (tokens or []) if t is not None and str(t) != ""]
    flat = deduplicate_java_arguments(cleaned_in, is_jvm_args=True)
    result: list[tuple[str, ...]] = []
    i = 0
    n = len(flat)
    while i < n:
        t = flat[i]
        if t.startswith("-") and i + 1 < n and not _is_next_flag_token(flat[i + 1]):
            grp: tuple[str, ...] = (t, flat[i + 1])
            i += 2
        else:
            grp = (t,)
            i += 1
        if grp[0].lower() == "-xx:maxdirectmemorysize=256m":
            continue
        if len(grp) == 2 and grp[0].lower() == "-xx:maxdirectmemorysize" and grp[1] == "256M":
            continue
        result.append(grp)
    return result


def _fix_optifine_tweak_tokens(game_tokens: list[str], merged_json: dict, classpath: list[str]) -> list[str]:
    """OptiFine + Forge/LiteLoader 环境下把 `optifine.OptiFineForgeTweaker` 去重并放到 tweakClass 末尾。

    规则来源：PCL `ModLaunch.vb:1453–1471` 与 CE `ArgumentsGame.cs:91–131` `_FixOptiFineTweakClass`。
    与 PCL 的差异：①仅做内存参数修正，绝不改写用户磁盘上的版本 JSON 文件；②若旧 JSON 已同时包含
    `OptiFineTweaker` 与 `OptiFineForgeTweaker`，先把两者全部剔除再统一追加一次 `OptiFineForgeTweaker`，杜绝重复。
    """
    tokens = [str(t) for t in (game_tokens or [])]
    tweak_vals: list[str] = []
    i = 0
    while i < len(tokens):
        if tokens[i] == "--tweakClass" and i + 1 < len(tokens):
            tweak_vals.append(tokens[i + 1])
            i += 2
            continue
        for tname in ("optifine.OptiFineTweaker", "optifine.OptiFineForgeTweaker"):
            if tokens[i] == f"--tweakClass {tname}":
                tweak_vals.append(tname)
        i += 1

    lib_names = [str(l.get("name") or "").lower() for l in (merged_json.get("libraries") or []) if isinstance(l, dict)]
    mc_low = str(merged_json.get("mainClass") or "").lower()
    has_loader = (
        any(("forge" in v.lower()) or ("liteloader" in v.lower()) or ("fml.common" in v.lower()) for v in tweak_vals)
        or "bootstraplauncher" in mc_low or "forge" in mc_low or "liteloader" in mc_low or "fmlclient" in mc_low
        or any(n.startswith(("net.minecraftforge:forge:", "net.neoforged:neoforge:", "com.mumfrey:liteloader:")) or ":forge:" in n for n in lib_names)
    )
    has_optifine = (
        any("optifine" in v.lower() for v in tweak_vals)
        or any("optifine" in n for n in lib_names)
        or any("optifine" in Path(str(c)).name.lower() for c in (classpath or []))
    )
    if not (has_loader and has_optifine):
        return tokens

    bad_vals = {"optifine.OptiFineTweaker", "optifine.OptiFineForgeTweaker"}
    bad_inline = {"--tweakClass optifine.OptiFineTweaker", "--tweakClass optifine.OptiFineForgeTweaker"}
    out: list[str] = []
    j = 0
    while j < len(tokens):
        t = tokens[j]
        if t == "--tweakClass" and j + 1 < len(tokens) and tokens[j + 1] in bad_vals:
            j += 2
            continue
        if t in bad_inline or t in ("--tweakClass=optifine.OptiFineTweaker", "--tweakClass=optifine.OptiFineForgeTweaker"):
            j += 1
            continue
        out.append(t)
        j += 1
    out.extend(["--tweakClass", "optifine.OptiFineForgeTweaker"])
    return out


def _supports_quick_play(merged_json: dict, raw_game_list: list) -> bool:
    """是否支持 `--quickPlayMultiplayer`（PCL `Arguments.cs:355` / `ModLaunch.vb:1485`：`releaseTime > 2023-04-04`）。

    以 `releaseTime` 为最高权威（防止老版本或魔改 JSON 自带 quickPlay 参数块却在运行时因不认识该参数报错）；
    仅在缺少有效 `releaseTime` 时回退到参数表特征或版本号 `>= 1.20` 判定。
    """
    # 版本号明确低于 1.20（如 1.12.2、1.16.5）时直接否决，双保险防止任何时间戳污染导致老 MC 收到未知参数
    vid_m = re.match(r"^1\.(\d+)(?:\.\d+)?(?:-|$)", str(merged_json.get("id") or ""))
    if vid_m and int(vid_m.group(1)) < 20:
        return False
    rel = str(merged_json.get("releaseTime") or "")[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", rel):
        return rel > "2023-04-04"
    for x in (raw_game_list or []):
        vals = (x.get("value") if isinstance(x, dict) and isinstance(x.get("value"), list)
                else [x.get("value")] if isinstance(x, dict) else [x])
        for v in vals or []:
            if "--quickPlayMultiplayer" in str(v or ""):
                return True
    m = re.match(r"^1\.(\d+)(?:\.(\d+))?", str(merged_json.get("id") or ""))
    if m:
        return int(m.group(1)) >= 20
    return False


def _split_server_target(target: str) -> tuple[str, str]:
    """把 `host:port` 拆成 `(--server, --port)` 两段（无端口默认 25565，兼容 `[IPv6]:port`）。"""
    s = str(target or "").strip()
    if s.startswith("[") and "]" in s:
        host, _, rest = s[1:].partition("]")
        port = rest[1:] if rest.startswith(":") and rest[1:] else "25565"
        return host, port
    if s.count(":") == 1:
        h, p = s.split(":", 1)
        return h, (p if p else "25565")
    return s, "25565"


def build_launch_command(merged_json: dict, mc_root, instance_dir, instance_name: str, java_path: str,
                         account: dict, classpath: list[str], natives_dir: str, mem_gb: int = 4,
                         log4j_path: str = "", server_target: str = "") -> tuple[list[str], str]:
    """返回 (Popen 参数列表, mainClass)。参数全部作为独立 list 元素传递（不手加引号）。

    本函数内的参数去重、TweakClass 修正、自动进服与占位符规则均参考 PCL `ModLaunch.vb` / `ArgumentsGame.cs`，
    对缓存实例每次启动都会执行（即使朋友端走的是已拍平 JSON 的快速通道也能立即受益）。
    """
    mc_root = Path(mc_root).resolve()
    instance_dir = Path(instance_dir).resolve()
    libs_dir = str(mc_root / "libraries")

    raw_game = merged_json.get("arguments", {}).get("game") if isinstance(merged_json.get("arguments"), dict) else None
    raw_jvm = merged_json.get("arguments", {}).get("jvm") if isinstance(merged_json.get("arguments"), dict) else None
    raw_game_list = raw_game if isinstance(raw_game, list) else []

    supports_qp = _supports_quick_play(merged_json, raw_game_list) if server_target else False
    features = {"is_quick_play_multiplayer": bool(server_target and supports_qp)}

    jvm_items = raw_jvm if isinstance(raw_jvm, list) else []
    jvm_raw = _expand_rule_items(jvm_items, features)
    game_expanded = _expand_rule_items(raw_game_list, features)
    # 混合形态兼容：父级旧 minecraftArguments 先排，现代 arguments.game 后排，使现代/子级参数在按键去重时覆盖旧值
    legacy_tokens = split_java_arguments(str(merged_json.get("minecraftArguments") or "")) if merged_json.get("minecraftArguments") else []

    cp_all = list(classpath or []) + [str(instance_dir / f"{instance_name}.jar")]
    cp_str = os.pathsep.join(dict.fromkeys(cp_all))

    primary_jar_path = str((instance_dir / f"{instance_name}.jar").resolve())
    rep = {
        "${auth_player_name}": account.get("name") or "",
        "${auth_uuid}": account.get("uuid") or "",
        "${auth_access_token}": account.get("access_token") or "",
        "${accessToken}": account.get("access_token") or "",
        "${access_token}": account.get("access_token") or "",
        "${auth_session}": account.get("access_token") or "",
        # PCL `ModLaunch.vb:1525`：${user_type} 恒为 msa（issue #1221）
        "${user_type}": "msa",
        # PCL `ModLaunch.vb:1526`：${primary_jar} 指向实例主 jar（#6942）
        "${primary_jar}": primary_jar_path,
        "${user_properties}": "{}",
        "${clientid}": str(account.get("client_id") or "0"),
        "${client_id}": str(account.get("client_id") or "0"),
        "${auth_xuid}": "0",
        "${xuid}": "0",
        "${version_name}": str(instance_name),
        "${version_type}": str(merged_json.get("type") or "release"),
        "${game_directory}": str(instance_dir),
        "${assets_root}": str(mc_root / "assets"),
        "${assets_index_name}": str((merged_json.get("assetIndex") or {}).get("id") or merged_json.get("assets") or "legacy"),
        "${game_assets}": str(mc_root / "assets" / "virtual" / "legacy"),
        "${natives_directory}": str(natives_dir),
        "${library_directory}": libs_dir,
        "${libraries_directory}": libs_dir,
        "${classpath}": cp_str,
        "${classpath_separator}": os.pathsep,
        "${launcher_name}": "PSL",
        "${launcher_version}": "1.0",
        "${resolution_width}": "854",
        "${resolution_height}": "480",
        "${path}": str(log4j_path or ""),
        "${quickPlayMultiplayer}": str(server_target or ""),
        "${quickPlaySingleplayer}": "",
        "${quickPlayRealms}": "",
        "${quickPlayPath}": "",
    }

    def _sub(s: str) -> str:
        out = str(s)
        for k, v in rep.items():
            if k in out:
                out = out.replace(k, v)
        out = re.sub(r"\$\{[A-Za-z0-9_]+\}", "", out)
        return out

    jvm_tokens = [_sub(t) for t in jvm_raw]
    for i in range(1, len(jvm_tokens)):
        if jvm_tokens[i - 1] in ("-p", "--module-path") or jvm_tokens[i].startswith("libraries/"):
            jvm_tokens[i] = _fix_module_path_token(jvm_tokens[i], libs_dir)

    # 第三方皮肤站 authlib-injector：插到 JVM 参数最前（-p/-cp 之前；去重后仍保持 cmd[1] 为 agent）
    if account.get("type") == "yggdrasil":
        agent_arg = f"-javaagent:{account.get('authlib_jar')}={account.get('authlib_base')}"
        auth_jvm = [
            agent_arg,
            "-Dauthlibinjector.side=client",
            "-Djavax.net.ssl.trustStoreType=WINDOWS-ROOT",
        ]
        if account.get("ygg_prefetched_b64"):
            auth_jvm.append(f"-Dauthlibinjector.yggdrasil.prefetched={account['ygg_prefetched_b64']}")
        jvm_tokens = auth_jvm + jvm_tokens

    dedup_groups = _dedup_jvm_tokens(jvm_tokens)
    jvm_final: list[str] = []
    for grp in dedup_groups:
        if grp[0].lower().startswith("-xmx"):
            continue
        jvm_final.extend(grp)

    # PCL `Arguments.cs` SecretLaunchJvmArgs 的通用安全/网络兜底（只往后部追加，绝不影响 authlib 位于 cmd[1]）
    jvm_prop_keys = {t.split("=", 1)[0].lower() for t in jvm_final if t.startswith("-D")}
    if "-dlog4j2.formatmsgnolookups" not in jvm_prop_keys:
        jvm_final.append("-Dlog4j2.formatMsgNoLookups=true")
    if "-djava.net.preferipv4stack" not in jvm_prop_keys:
        jvm_final.append("-Djava.net.preferIPv4Stack=true")

    game_final = [_sub(t) for t in (legacy_tokens + game_expanded)]

    # 清理空的可选 flag 值对（如空 --clientId / --xuid），避免启动器参数解析器报空值
    cleaned_game: list[str] = []
    i = 0
    while i < len(game_final):
        cur = game_final[i]
        if cur.startswith("-") and i + 1 < len(game_final) and game_final[i + 1] == "":
            i += 2
            continue
        if cur == "":
            if cleaned_game and cleaned_game[-1].startswith("--"):
                cleaned_game.pop()
            i += 1
            continue
        cleaned_game.append(cur)
        i += 1

    # OptiFine + Forge/LiteLoader TweakClass 修正（内存内），随后按 PCL 规则做按键去重
    cleaned_game = _fix_optifine_tweak_tokens(cleaned_game, merged_json, classpath)
    cleaned_game = deduplicate_java_arguments(cleaned_game, is_jvm_args=False)

    # 自动进服（PCL `Arguments.cs:353–364` / `ModLaunch.vb:1483–1498`）：
    # 2023-04-04 之后（1.20+）传 --quickPlayMultiplayer；更早版本传 --server host --port port（默认 25565）。
    if server_target:
        st = str(server_target)
        if supports_qp:
            if "--quickPlayMultiplayer" not in cleaned_game:
                cleaned_game.extend(["--quickPlayMultiplayer", st])
        elif "--server" not in cleaned_game:
            shost, sport = _split_server_target(st)
            cleaned_game.extend(["--server", shost, "--port", sport])

    main_class = str(merged_json.get("mainClass") or "").strip()
    if not main_class:
        raise RuntimeError("版本 JSON 缺少 mainClass，无法启动游戏")

    java_p = Path(java_path)
    javaw_p = java_p.with_name("javaw.exe") if java_p.name.lower() == "java.exe" else java_p
    exe = str(javaw_p if javaw_p.is_file() else java_p)

    mem = max(2, min(16, int(mem_gb or 4)))
    cmd = [exe] + jvm_final + [f"-Xmx{mem}G", main_class] + cleaned_game
    return cmd, main_class


def default_memory_gb(mc_root_libs_dir: Path | None = None) -> int:
    try:
        import ctypes
        class _MEMSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        st = _MEMSTATUSEX()
        st.dwLength = ctypes.sizeof(_MEMSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        total_gb = int(st.ullTotalPhys // (1024 ** 3))
        return max(3, min(6, total_gb // 3))
    except Exception:
        return 4


def write_servers_dat(instance_dir, server_name: str, server_addr: str) -> bool:
    """若实例目录尚无 servers.dat，写入一个标准未压缩 NBT servers.dat，让多人游戏列表里直接有房主的服。

    已存在 servers.dat 时绝不覆盖（保护朋友自己添加的服务器列表）。NBT 格式为公开字节规范。
    """
    p = Path(instance_dir) / "servers.dat"
    if p.exists():
        return False
    try:
        def _utf(s: str) -> bytes:
            b = str(s).encode("utf-8")[:64]
            return struct.pack(">H", len(b)) + b

        buf = bytearray()
        buf += b"\x0a" + _utf("")          # 根 TAG_Compound（无名）
        buf += b"\x09" + _utf("servers")   # TAG_List "servers"
        buf += b"\x0a" + struct.pack(">i", 1)  # 列表元素类型 TAG_Compound，长度 1
        # 单个服务器 compound 负载
        buf += b"\x08" + _utf("name") + _utf(str(server_name or "房主的服务器")[:24])
        buf += b"\x08" + _utf("ip") + _utf(server_addr)
        buf += b"\x01" + _utf("acceptTextures") + b"\x01"
        buf += b"\x00"                     # 服务器条目 TAG_End
        buf += b"\x00"                     # 根 TAG_End
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(p) + ".tmp")
        tmp.write_bytes(bytes(buf))
        os.replace(str(tmp), str(p))
        return True
    except Exception:
        return False


def launch_game(cmd: list[str], instance_dir, java_exe: str, mc_root, log_fn=None) -> subprocess.Popen:
    log_fn = log_fn or (lambda _s: None)
    instance_dir = Path(instance_dir)
    logs_dir = instance_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "psl-latest.log"
    env = os.environ.copy()
    env["appdata"] = str(mc_root)
    java_bin = str(Path(java_exe).resolve().parent)
    env["PATH"] = java_bin + os.pathsep + env.get("PATH", "")

    log_fn(f"正在启动 Minecraft（工作目录 {instance_dir.name}）…")
    lf = open(log_path, "ab", buffering=0)
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(instance_dir), env=env,
            stdout=lf, stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
    finally:
        # Popen 成功后子进程已继承文件句柄，父进程可立即关闭自己的句柄副本
        lf.close()
    return proc
