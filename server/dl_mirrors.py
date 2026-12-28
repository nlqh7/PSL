# -*- coding: utf-8 -*-
"""MC 下载源与镜像 URL 规则层（纯函数，无网络请求，供名片构建与客户端下载共用）。

规则来源与致谢（协议地址、域名映射与路径替换公式属于事实性协议数据；本文件为独立 Python 实现）：
- 参考 PCL / PCL2（`Modules/Minecraft/ModDownload.vb` 的 `DlSourceAssetsGet` / `DlSourceLibraryGet` /
  `DlSourceLauncherOrMetaGet` / `DlSourceModGet` 以及 `ResourceVersion.vb` 的 `ParseCurseForgeDownloadUrls`）
  与 PCL2-CE 对应实现（PCL 实现思路与规则致谢：龙腾猫跃 / PCL Community 贡献者）。
- 实测校验补充（2026-12-28 直连验证）：
  1) `edge.forgecdn.net` 对部分文件会返回 404，而 `mediafilez.forgecdn.net` 返回 206，因此 mediafilez 链必须保留；
  2) Python `urllib` 不允许 URL 含裸空格，MCIM 镜像地址中的文件名也必须做百分号编码
     （PCL 注释「MCIM 源不支持 URL 编码后的文件名」针对的是 VB `System.Uri` 二次转义场景；在 Python 栈中对
     `urllib.parse.unquote` 还原一次后再 `quote` 编码一次可保证不重复编码，实测 `%20` 经 MCIM 302 跳转返回 206）。
"""
from __future__ import annotations

import urllib.parse

MCIM_HOST = "https://mod.mcimirror.top"
BMCLAPI_HOST = "https://bmclapi2.bangbang93.com"
MIRRORZ_HOST = "https://mirrors.cernet.edu.cn"

# 公共 Maven 仓库根（对这些仓库的库启用镜像优先与 Mojang 兜底；非此列表的自定义仓库不多打 Mojang 404）
_PUBLIC_MAVEN_HOSTS = (
    "libraries.minecraft.net", "maven.minecraftforge.net", "maven.neoforged.net", "maven.fabricmc.net",
)

FORGECDN_HOSTS = ("edge.forgecdn.net", "mediafilez.forgecdn.net", "media.forgecdn.net")
MCIM_FORGECDN_HOSTS = ("edge.forgecdn.net", "mediafilez.forgecdn.net", "media.forgecdn.net")


def _https(u: str) -> str:
    s = str(u or "").strip()
    if s.lower().startswith("http://"):
        return "https://" + s[7:]
    return s


def _dedup(seq) -> list[str]:
    out, seen = [], set()
    for x in seq or ():
        s = str(x or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _norm_forgecdn_filename(u: str) -> str:
    """规范化 URL 末段文件名：先 unquote 再 quote 一次，保证空格/中文等只编码一次，不会双重 %25。"""
    s = _https(u)
    if not s:
        return ""
    sp = urllib.parse.urlsplit(s)
    segs = sp.path.split("/")
    if segs and segs[-1]:
        segs[-1] = urllib.parse.quote(urllib.parse.unquote(segs[-1]), safe="")
        return urllib.parse.urlunsplit((sp.scheme, sp.netloc, "/".join(segs), sp.query, ""))
    return s


def forgecdn_file_relpath(file_id: int | str, file_name: str) -> str:
    """CurseForge CDN 固定路径格式 `/files/{fileId//1000}/{fileId%1000}/{fileName}`（只编码一次，不双重 %25）。"""
    fid = int(file_id or 0)
    fn = str(file_name or "").strip().replace("\\", "/").split("/")[-1]
    if fid <= 0 or not fn:
        return ""
    fn_dec = urllib.parse.unquote(fn)
    return f"/files/{fid // 1000}/{fid % 1000}/{urllib.parse.quote(fn_dec, safe='')}"


def mcim_mod_urls(url: str) -> list[str]:
    """PCL `DlSourceModGet` 规则：把模组相关 API/CDN 地址映射到 MCIM 镜像（返回去重后的镜像 URL 列表）。"""
    u = _https(url)
    if not u:
        return []
    pairs = (
        ("https://api.modrinth.com", MCIM_HOST + "/modrinth"),
        ("https://staging-api.modrinth.com", MCIM_HOST + "/modrinth"),
        ("https://cdn.modrinth.com", MCIM_HOST),
        ("https://api.curseforge.com", MCIM_HOST + "/curseforge"),
        ("https://edge.forgecdn.net", MCIM_HOST),
        ("https://mediafilez.forgecdn.net", MCIM_HOST),
        ("https://media.forgecdn.net", MCIM_HOST),
    )
    out = []
    for src, dst in pairs:
        if u.startswith(src):
            out.append(_norm_forgecdn_filename(dst + u[len(src):]))
    return _dedup(out)


def parse_curseforge_download_urls(url: str, file_id: int | str = 0, file_name: str = "") -> list[str]:
    """PCL `ResourceVersion.ParseCurseForgeDownloadUrls`（ResourceVersion.vb:414–421）5 路表达式 + 多源增强。

    - PCL 原版 5 路表达式：mediafilez（含 overwolf 修正）、mediafilez 直换、overwolf 修正、media->edge、原地址。
      注意原版这 5 路 Distinct 后，对 `edge` 输入只会得到 `mediafilez` 与 `edge` 两个不同官方 URL（其余是重复项）。
    - `downloadUrl` 为空但已知 `fileId` 与 `fileName` 时，按 `edge.forgecdn.net/files/...` 拼出兜底直链（同 PCL CE `BuildCurseForgeDownloadUrls`）。
    - 工程增强（实测校验）：保留原地址 `u0` 为第 1 条，随后补 `mediafilez`（实测部分文件 `edge` 404 而 `mediafilez` 206）、
      MCIM 镜像（异构源，放在第 3 条避免连续死磕 forgecdn），再补第三官方域 `media.forgecdn.net` 与其余变体。
      所有 forgecdn URL 文件名统一 unquote 后 quote 一次，杜绝裸空格（urllib InvalidURL）和双重 `%25`。
    - 非 forgecdn 地址（如 Modrinth CDN）保留原地址并追加对应 MCIM 镜像。
    """
    base_u = _norm_forgecdn_filename(url) if url else ""
    rel = forgecdn_file_relpath(file_id, file_name)
    if not base_u and rel:
        base_u = "https://edge.forgecdn.net" + rel
    u0 = base_u
    if not u0:
        return []

    # PCL 原版 5 路表达式（顺序按原版 1..5；u0 已在第 1 位故这里把 u0 提首不影响原地址优先）
    b1 = u0.replace("-service.overwolf.wtf", ".forgecdn.net").replace("://edge.", "://mediafilez.").replace("://media.", "://mediafilez.")
    b2 = u0.replace("://edge.", "://mediafilez.").replace("://media.", "://mediafilez.")
    b3 = u0.replace("-service.overwolf.wtf", ".forgecdn.net")
    b4 = u0.replace("://media.", "://edge.")
    b5 = u0
    official_urls = _dedup(_norm_forgecdn_filename(x) for x in (u0, b1, b2, b3, b4, b5))

    # 基于主直链的 CDN 三兄弟（edge / mediafilez / media）全量补齐，增加不同 CDN 入口的可选性
    canon_hosts = ("edge.forgecdn.net", "mediafilez.forgecdn.net", "media.forgecdn.net")
    extra_cdn = []
    for h in canon_hosts:
        for base in official_urls:
            pu = urllib.parse.urlsplit(base)
            bh = (pu.hostname or "").lower()
            if bh in canon_hosts and bh != h:
                extra_cdn.append(urllib.parse.urlunsplit((pu.scheme, h, pu.path, pu.query, "")))
                break
    official_urls = _dedup(list(official_urls) + extra_cdn)

    mirrors = []
    for x in official_urls:
        for m in mcim_mod_urls(x):
            mirrors.append(m)
    if rel:
        mirrors.append(MCIM_HOST + rel)
    mirrors = _dedup(mirrors)

    mediafilez_first = next((u for u in official_urls if "://mediafilez." in u), "")
    official_tail = [u for u in official_urls if u not in (u0, mediafilez_first)]
    seq = [u0] + ([mediafilez_first] if mediafilez_first else []) + mirrors[:1] + official_tail + mirrors[1:]
    return _dedup(seq)[:8]


def bmclapi_meta_urls(url: str, mc: str = "") -> list[str]:
    """PCL `DlSourceLauncherOrMetaGet`：Mojang 元数据域名替换为 BMCLAPI，并附带 BMCLAPI 版本 JSON 端点兜底。"""
    u = _https(url)
    out = [u] if u else []
    for h in ("https://piston-data.mojang.com", "https://piston-meta.mojang.com", "https://launcher.mojang.com", "https://launchermeta.mojang.com"):
        if u.startswith(h):
            out.append(BMCLAPI_HOST + u[len(h):])
    if mc:
        out.append(f"{BMCLAPI_HOST}/version/{urllib.parse.quote(str(mc), safe='')}/json")
    return _dedup(out)


def bmclapi_client_jar_urls(mc: str, official_url: str = "") -> list[str]:
    out = [_https(official_url)] if official_url else []
    if mc:
        q = urllib.parse.quote(str(mc), safe="")
        out.append(f"{BMCLAPI_HOST}/version/{q}/client")
    return _dedup(out)


def mirrorz_bmclapi_urls(bmclapi_url: str, nths=(0, 6, 8)) -> list[str]:
    """PCL `MirrorZUrlGet` 规则（PCL2-CE `DownloadSources.cs`）：
    把 BMCLAPI 地址的 `/maven/` 或 `/libraries/` 前缀去掉，拼到 MirrorZ `/bmclapi/` 根并附 `?nth={n}` 高校节点参数。

    2026-12-28 实测（curl 直连）：
    - `https://mirrors.cernet.edu.cn/bmclapi/net/fabricmc/...?nth=0` 0.09s 返回 302 → `mirror.nyist.edu.cn/bmclapi/...` 206；
      带 `/maven` 前缀的变体跟跳后反而 404，因此这里严格去掉 `/maven/`、`/libraries/` 前缀。
    - `nth=3/4/5` 会落到 USTC（不支持 Range，对分段请求直接返回 200 全量流），默认 `nths` 选支持 206 分段的节点。
    """
    u = _https(bmclapi_url)
    if not u.startswith(BMCLAPI_HOST + "/"):
        return []
    path = u[len(BMCLAPI_HOST):]
    stripped = False
    for pref in ("/maven/", "/libraries/"):
        if path.startswith(pref):
            path = path[len(pref):]
            stripped = True
            break
    if not stripped:
        path = path.lstrip("/")
    if not path or "?" in path:
        return []
    out = []
    for n in nths:
        try:
            ni = int(n)
        except Exception:
            continue
        if 0 <= ni <= 9:
            out.append(f"{MIRRORZ_HOST}/bmclapi/{path}?nth={ni}")
    return _dedup(out)


def optifine_mirror_url(rel_path: str) -> str:
    """PCL `Library/Net.cs` `_AddOptiFineMirrorUrl`：optifine/OptiFine/<mc>_... 本地库映射到 BMCLAPI 特殊路径。

    - 目录首段 `<mc>` + `/` + 文件名（`-` 换 `_`），前缀 `/maven/com/optifine/`；
    - 含 `_pre` 时把 `com/optifine/` 改为 `com/optifine/preview_`。
    """
    s = str(rel_path or "").replace("\\", "/").lstrip("/")
    low = s.lower()
    idx = low.find("optifine/optifine")
    if idx < 0:
        return ""
    sub = s[idx + len("optifine/optifine"):]
    parts = [p for p in sub.split("/") if p]
    if len(parts) < 2:
        return ""
    mc_ver = parts[0].split("_")[0]
    fname = parts[-1].replace("-", "_")
    base = f"/maven/com/optifine/{mc_ver}/{fname}"
    if "_pre" in base:
        base = base.replace("com/optifine/", "com/optifine/preview_")
    return BMCLAPI_HOST + base


def library_urls(artifact_url: str | None, repo_root: str, rel_path: str, lib_name: str = "") -> list[str]:
    """Maven 库候选下载 URL 链（规则参考 PCL `DlSourceLibraryGet`、`DownloadSources.Order` 与 `Library/Net.cs`）。

    - 默认镜像优先（对应 PCL `PreferMojang=false` 默认策略）：实测官方 Fabric Maven 1 字节握手约 2.8s，
      BMCLAPI 约 0.34s，MirrorZ 约 0.09s；所有下载最终都以官方 SHA1/SHA512 逐字节校验，镜像只是传输通道。
    - 自定义第三方仓库（非 Mojang/Forge/NeoForge/Fabric 公共仓）：自定义 `repo_root` 与 `artifact_url` 优先，
      且**不追加 `libraries.minecraft.net` 兜底**（PCL `_AddMojangLibraryFallback`：避免自定义私货库白打一次 Mojang 404）。
    - OptiFine 库命中 `optifine/OptiFine/...` 时追加 PCL 的 BMCLAPI `/maven/com/optifine/...` 特殊镜像地址。
    """
    rel = str(rel_path or "").replace("\\", "/").lstrip("/")
    if not rel:
        return []

    # 自定义仓库判定
    repo_host = ""
    if repo_root:
        try:
            repo_host = (urllib.parse.urlsplit(_https(str(repo_root))).hostname or "").lower()
        except Exception:
            repo_host = ""
    art_host = ""
    if artifact_url:
        try:
            art_host = (urllib.parse.urlsplit(_https(str(artifact_url))).hostname or "").lower()
        except Exception:
            art_host = ""

    is_public_lib = (not repo_host or any(repo_host == h or repo_host.endswith("." + h) for h in _PUBLIC_MAVEN_HOSTS)) and (
        not art_host or any(art_host == h or art_host.endswith("." + h) for h in _PUBLIC_MAVEN_HOSTS + ("bmclapi2.bangbang93.com", "mirrors.cernet.edu.cn", "mcsw.io"))
    )

    is_mod_maven = any(k in (lib_name or "") or k in rel for k in ("minecraftforge", "fabricmc", "neoforged", "fabric-"))
    b_primary = f"{BMCLAPI_HOST}/{'maven' if is_mod_maven else 'libraries'}/{rel}"
    b_second = f"{BMCLAPI_HOST}/{'libraries' if is_mod_maven else 'maven'}/{rel}"

    official = []
    if artifact_url:
        official.append(_https(str(artifact_url)))
    if repo_root:
        official.append(_https(str(repo_root).rstrip("/") + "/" + rel))
    if is_public_lib:
        official.append(f"https://libraries.minecraft.net/{rel}")

    if not is_public_lib:
        # 自定义仓库：先自定义源，再公共镜像兜底，不塞 Mojang 官方 libraries 404
        mirrors_tail = [b_primary] + mirrorz_bmclapi_urls(b_primary, nths=(0, 6)) + [b_second]
        seq = official + mirrors_tail
    else:
        mirrors_first = [b_primary] + mirrorz_bmclapi_urls(b_primary, nths=(0, 6, 8)) + [b_second]
        seq = mirrors_first + official

    opti_u = optifine_mirror_url(rel)
    if opti_u:
        seq.append(opti_u)
    return _dedup(seq)


def asset_object_urls(sha1: str) -> list[str]:
    h = str(sha1 or "").lower().strip()
    if len(h) != 40:
        return []
    return [
        f"https://resources.download.minecraft.net/{h[:2]}/{h}",
        f"{BMCLAPI_HOST}/assets/{h[:2]}/{h}",
    ]
