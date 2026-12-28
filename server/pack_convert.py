# -*- coding: utf-8 -*-
"""Modrinth 客户端整合包（.mrpack）转换为可启动服务端。

核心流程（任一必需步骤失败即按本次新增路径精确回滚，绝不碰原包与已有目录）：
1. 识别 modrinth.index.json：MC 版本、加载器版本、服务端所需模组及官方哈希、下载 URL。
2. 显式确认后下载官方 NeoForge/Forge 安装器并无头安装服务端（绝不运行整合包内脚本/安装器）。
3. 下载服务端模组（跳过 env.server=unsupported 与纯资源包等非模组条目），校验 SHA512/SHA1。
4. 按序应用 overrides/ 与 server-overrides/（跳过 eula.txt 与脚本，不代签 EULA）。
5. 可选辅助模组预设（Lithium / FerriteCore / Chunky）按精确 MC+加载器匹配后安装，失败如实列出。
"""
import json
import os
import re
import shutil
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from .net_dl import host_allowed, fetch_bytes, download_verified, DownloadError
from .loader_install import (normalize_loader_slug, download_official_installer,
                             run_official_installer, installer_relpath)
from .config import load_settings
from . import packs as pk

MRPACK_MOD_MAX_BYTES = 512 * 1024 ** 2
MRPACK_MAX_MODS = 2000
HELPER_PRESETS = {
    "lithium": {"project": "lithium", "slug": "lithium", "name": "锂 (Lithium)", "prefix": "lithium"},
    "ferrite-core": {"project": "ferrite-core", "slug": "ferrite-core", "name": "FerriteCore 内存优化", "prefix": "ferrite"},
    "chunky": {"project": "chunky", "slug": "chunky", "name": "Chunky 区块预生成", "prefix": "chunky"},
}
_PROGRESS_LOCK = threading.Lock()
_PROGRESS = {
    "active": False, "phase": "", "done": 0, "total": 0, "bytes_text": "",
    "message": "", "started_at": 0, "updated_at": 0,
}


def get_init_progress():
    with _PROGRESS_LOCK:
        return dict(_PROGRESS)


def _set_progress(**kw):
    with _PROGRESS_LOCK:
        _PROGRESS.update(kw)
        _PROGRESS["updated_at"] = time.time()


def parse_mrpack_index_text(text):
    """解析并校验 .mrpack 索引；只读，不访问网络或写盘。"""
    out = {"ok": False, "error": "", "name": "", "version_id": "", "mc": "",
           "loader": "", "loader_version": "", "files": [], "stats": {}}
    try:
        idx = json.loads(text or "")
    except Exception as e:
        out["error"] = f"modrinth.index.json 不是有效 JSON：{e}"
        return out
    if not isinstance(idx, dict) or "files" not in idx or not isinstance(idx.get("files"), list):
        out["error"] = "modrinth.index.json 缺少有效的 files 列表"
        return out
    deps = idx.get("dependencies") or {}
    if not isinstance(deps, dict):
        deps = {}
    mc = str(deps.get("minecraft") or "").strip()
    nf_ver = str(deps.get("neoforge") or "").strip()
    fg_ver = str(deps.get("forge") or "").strip()
    fb_ver = str(deps.get("fabric-loader") or "").strip()
    if nf_ver:
        loader, lv = "NeoForge", nf_ver
    elif fg_ver:
        loader, lv = "Forge", fg_ver
    elif fb_ver:
        loader, lv = "Fabric", fb_ver
    else:
        loader, lv = "", ""

    server_files = []
    skipped_client_only = 0
    skipped_non_mod = []
    invalid = []
    for f in idx.get("files") or []:
        if not isinstance(f, dict):
            invalid.append("非对象 file 条目")
            continue
        raw_path = str(f.get("path") or "")
        # 内联最小路径清洗（避免导入 packs 引起环依赖）
        clean = _clean_rel(raw_path)
        if not clean:
            invalid.append("越界或非法路径: " + raw_path[:60])
            continue
        low = clean.lower()
        env = f.get("env") or {}
        if isinstance(env, dict) and str(env.get("server") or "").lower() == "unsupported":
            skipped_client_only += 1
            continue
        # 非 mods/*.jar 条目（例如客户端资源包/光影包）服务端不需要，跳过并计数说明
        if not (low.startswith("mods/") and low.endswith(".jar")):
            if len(skipped_non_mod) < 8:
                skipped_non_mod.append(clean[:120])
            else:
                skipped_non_mod.append("__more__")
            continue
        hashes = f.get("hashes") or {}
        sha512 = str(hashes.get("sha512") or "").strip().lower()
        sha1 = str(hashes.get("sha1") or "").strip().lower()
        if (not sha512 and not sha1) or (sha512 and not re.match(r"^[0-9a-f]{128}$", sha512)) or (not sha512 and sha1 and not re.match(r"^[0-9a-f]{40}$", sha1)):
            invalid.append(f"{clean} 缺少合法 SHA512/SHA1 哈希")
            continue
        urls = []
        for u in (f.get("downloads") or []):
            u = str(u or "").strip()
            if host_allowed(u):
                urls.append(u)
        if not urls:
            invalid.append(f"{clean} 没有白名单内的下载地址")
            continue
        size = int(f.get("fileSize") or 0)
        if size > MRPACK_MOD_MAX_BYTES:
            invalid.append(f"{clean} 超过单文件大小上限")
            continue
        if len(server_files) >= MRPACK_MAX_MODS:
            invalid.append("服务端模组文件数超过上限")
            break
        server_files.append({"path": clean, "filename": clean.split("/")[-1], "urls": urls[:4],
                             "sha512": sha512, "sha1": sha1, "size": max(0, size)})
    non_mod_more = skipped_non_mod.count("__more__")
    skipped_non_mod = [x for x in skipped_non_mod if x != "__more__"]
    out.update({
        "ok": not invalid and bool(mc) and bool(loader),
        "error": ("；".join(invalid[:4]) if invalid else ("" if mc and loader else "索引缺少明确的 minecraft 版本或加载器依赖")),
        "name": str(idx.get("name") or "").strip(),
        "version_id": str(idx.get("versionId") or "").strip(),
        "mc": mc, "loader": loader, "loader_version": lv,
        "loader_slug": normalize_loader_slug(loader),
        "files": server_files,
        "stats": {
            "server_mods": len(server_files), "skipped_client_only": skipped_client_only,
            "skipped_non_mod_count": len(skipped_non_mod) + (100 if non_mod_more else 0),
            "skipped_non_mod_sample": skipped_non_mod,
        },
    })
    return out


def _clean_rel(name):
    if not name or "\x00" in name:
        return None
    n = str(name).replace("\\", "/")
    while n.startswith("./"):
        n = n[2:]
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        return None
    parts = []
    for p in n.split("/"):
        if p in ("", "."):
            continue
        if not pk._safe_win_segment(p):
            return None
        parts.append(p)
    return "/".join(parts)


def _extract_overrides_from_archive(fp, prefix, resolved):
    """把整合包 overrides/ 与 server-overrides/ 提取到服务端目录（后者优先）。

    安全约束：禁解压越界、禁符号链接、禁覆盖 libraries/ 与 Java 启动参数文件（防 @argfile 注入 -javaagent）、
    禁非 mods/ 路径 .jar、禁脚本与可执行文件；并限制总条目数与声明/实际解压字节上限（防压缩炸弹）。
    返回 {"count": 提取文件数, "skipped_scripts": 跳过脚本数}。
    """
    extracted_ov = 0
    skipped_scripts = 0
    extra_exec_exts = (".exe", ".msi", ".scr", ".hta", ".lnk", ".com")
    protected_names = {"eula.txt", "user_jvm_args.txt", "mcsc_jvm_args.txt",
                       "restore_journal.json", "launcher_profiles.json"}
    resolved = Path(resolved)
    with zipfile.ZipFile(fp) as z:
        all_files = [i for i in z.infolist() if not i.is_dir()]
        if len(all_files) > pk.PACK_MAX_ENTRIES:
            raise ValueError(f"包内条目过多（{len(all_files)}），已拒绝解压")
        declared_total = sum(max(0, int(i.file_size or 0)) for i in all_files)
        if declared_total > pk.PACK_MAX_TOTAL:
            raise ValueError("压缩包解压后总体积超过安全上限，疑似压缩炸弹，已拒绝解压")
        ov_entries = []
        for info in all_files:
            if info.file_size > pk.PACK_MAX_SINGLE:
                raise ValueError("包内单文件体积超过安全上限，已拒绝解压")
            clean = pk._clean_zip_name(info.filename)
            if clean is None or pk._is_symlink_info(info):
                raise ValueError("包内存在不安全条目：" + info.filename[:80])
            rel = clean[len(prefix):] if prefix and clean.startswith(prefix) else clean
            low = rel.lower()
            if low.startswith("overrides/"):
                ov_entries.append((0, info, rel[len("overrides/"):]))
            elif low.startswith("server-overrides/"):
                ov_entries.append((1, info, rel[len("server-overrides/"):]))
        ov_entries.sort(key=lambda x: x[0])
        written_total = 0
        for _, info, sub in ov_entries:
            sub_clean = _clean_rel(sub)
            if not sub_clean or sub_clean.startswith("__MACOSX/") or sub_clean.endswith(".DS_Store"):
                continue
            low_sub = sub_clean.lower()
            if (low_sub.startswith("libraries/") or low_sub == "libraries"
                    or low_sub in protected_names
                    or low_sub.endswith(pk.SCRIPT_EXTS) or low_sub.endswith(extra_exec_exts)
                    or (low_sub.endswith(".jar") and not (low_sub.startswith("mods/") or low_sub.startswith("mods_disabled/")))):
                if low_sub.endswith(pk.SCRIPT_EXTS):
                    skipped_scripts += 1
                continue
            dest = resolved.joinpath(*sub_clean.split("/"))
            if not str(dest.resolve()).lower().startswith(str(resolved.resolve()).lower() + os.sep):
                raise ValueError("覆盖文件越界：" + sub_clean)
            dest.parent.mkdir(parents=True, exist_ok=True)
            written_one = 0
            with open(dest, "wb") as out, z.open(info) as zin:
                while True:
                    chunk = zin.read(1024 * 256)
                    if not chunk:
                        break
                    written_one += len(chunk)
                    written_total += len(chunk)
                    if written_one > pk.PACK_MAX_SINGLE or written_total > pk.PACK_MAX_TOTAL:
                        raise ValueError("覆盖包实际解压体积超过安全上限，已中止并回滚")
                    out.write(chunk)
            extracted_ov += 1
    return {"count": extracted_ov, "skipped_scripts": skipped_scripts}


def mrpack_can_init(parsed):
    if not parsed.get("ok"):
        return False, parsed.get("error") or "索引无效"
    if parsed.get("loader_slug") not in ("neoforge", "forge"):
        return False, f"{parsed.get('loader') or '未知加载器'} 客户端包暂不支持自动安装服务端（当前支持 NeoForge / Forge）"
    if not parsed.get("files"):
        return False, "整合包索引中未找到服务端模组文件"
    try:
        installer_relpath(parsed["loader"], parsed["loader_version"], parsed["mc"])
    except ValueError as e:
        return False, str(e)
    return True, ""


def _snapshot(target: Path):
    files, dirs = set(), set()
    if not target.exists():
        return files, dirs
    for p in target.rglob("*"):
        if p.is_dir():
            dirs.add(p)
        else:
            files.add(p)
    return files, dirs


def _absorb_new(target: Path, before, created_files, created_dirs):
    af, ad = _snapshot(target)
    bf, bd = before
    for f in (af - bf):
        if f not in created_files:
            created_files.append(f)
    for d in sorted((ad - bd), key=lambda x: len(x.parts)):
        if d not in created_dirs:
            created_dirs.append(d)


def _install_helper_mods(mods_dir: Path, mc_version: str, loader_slug: str, selected, progress_cb=None):
    results = []
    existing = {p.name.lower() for p in mods_dir.glob("*.jar")} if mods_dir.exists() else set()
    for key in selected:
        spec = HELPER_PRESETS.get(key)
        if not spec:
            results.append({"id": key, "name": key, "ok": False, "error": "不在支持的服务端辅助模组预设列表内"})
            continue
        if progress_cb:
            progress_cb(f"正在匹配辅助模组：{spec['name']}")
        import urllib.parse
        qs = urllib.parse.urlencode({
            "loaders": json.dumps([loader_slug]),
            "game_versions": json.dumps([mc_version]),
        })
        try:
            arr = json.loads(fetch_bytes(
                f"https://api.modrinth.com/v2/project/{spec['project']}/version?{qs}", timeout=12).decode("utf-8"))
        except Exception as e:
            results.append({"id": key, "name": spec["name"], "ok": False, "error": f"查询 Modrinth 兼容版本失败：{e}"})
            continue
        chosen = None
        for v in (arr or []):
            files = v.get("files") or []
            f0 = next((f for f in files if f.get("primary") and str(f.get("filename", "")).endswith(".jar")), None)
            if f0 and mc_version in (v.get("game_versions") or []) and loader_slug in (v.get("loaders") or []):
                chosen = (v, f0)
                break
        if not chosen:
            results.append({"id": key, "name": spec["name"], "ok": False,
                            "error": f"Modrinth 上暂无 {mc_version} + {loader_slug} 的兼容构建，未安装（未伪造成功）"})
            continue
        v, f0 = chosen
        fname = str(f0.get("filename") or "")
        if not fname.endswith(".jar") or fname != os.path.basename(fname):
            results.append({"id": key, "name": spec["name"], "ok": False, "error": "模组文件名不合法"})
            continue
        if fname.lower() in existing or any(n.startswith(spec["prefix"]) for n in existing):
            results.append({"id": key, "name": spec["name"], "ok": True, "skipped": True,
                            "detail": f"整合包已包含同类模组（{fname}），已跳过避免重复"})
            continue
        url = f0.get("url") or ""
        hashes = f0.get("hashes") or {}
        try:
            download_verified([url], mods_dir / fname, sha512=hashes.get("sha512") or "",
                              sha1=hashes.get("sha1") or "", timeout=60)
            existing.add(fname.lower())
            results.append({"id": key, "name": spec["name"], "ok": True,
                            "detail": f"已安装 {v.get('version_number') or fname}（SHA512 校验通过）"})
        except Exception as e:
            results.append({"id": key, "name": spec["name"], "ok": False, "error": str(e)})
    return results


def init_mrpack_into_target(fp, res, data, mgr, resolved: Path, existed: bool):
    """调用方需已持有 packs._PACK_INIT_LOCK 并完成目标目录非空/保护检查。"""
    from . import packs as pk
    name = (data.get("name") or "").strip()
    stage_id = (data.get("stage_id") or "").strip()
    selected_helpers = [h for h in (data.get("helper_mods") or []) if isinstance(h, str)]

    # 必需：显式允许下载并执行官方加载器安装器（测试通过注入 _installer_hooks 隔离执行，不走网络与真实安装器）
    hooks = data.get("_installer_hooks") or {}
    if not hooks and data.get("allow_loader_install") is not True:
        return {"ok": False, "code": "need_loader_consent",
                "error": "初始化客户端整合包需要下载并运行官方加载器安装器；请先勾选同意官方安装器说明后再初始化"}

    with zipfile.ZipFile(fp) as z:
        idx_text = None
        prefix = res.get("source", {}).get("wrapper_prefix") or ""
        for info in z.infolist():
            clean = pk._clean_zip_name(info.filename)
            if not clean or info.is_dir():
                continue
            rel = clean[len(prefix):] if prefix and clean.startswith(prefix) else clean
            if rel.lower() == "modrinth.index.json":
                idx_text = z.read(info).decode("utf-8", errors="replace")
                break
        parsed = parse_mrpack_index_text(idx_text)
    can, reason = mrpack_can_init(parsed)
    if not can:
        return {"ok": False, "error": reason}

    mc_version = (data.get("mc_version") or "").strip() or parsed["mc"]
    loader_slug = parsed["loader_slug"]
    loader_title = "NeoForge" if loader_slug == "neoforge" else "Forge"
    loader_version = parsed["loader_version"]
    cfg = load_settings()
    java_path = (data.get("java_path") or "").strip() or cfg.get("java_path", "")
    jp = pk._java_probe(java_path)
    if jp.get("status") != "ok":
        return {"ok": False, "code": "java_missing", "error": f"Java 不可用，未开始下载：{jp.get('detail')}；请先在环境设置中配置 Java 21 路径"}
    need_java = pk._required_java(mc_version)
    if need_java and jp.get("major") and jp["major"] < need_java:
        return {"ok": False, "code": "java_version",
                "error": f"该整合包 MC {mc_version} 通常需要 Java {need_java}，当前 Java 主版本为 {jp['major']}（{jp.get('version')}）；请先在环境设置更换 Java"}

    created_root = False
    created_files = []
    created_dirs = []
    missing_anc = []
    p = resolved.parent
    while not p.exists():
        missing_anc.append(p)
        p = p.parent

    def _rollback():
        errs = []
        try:
            _absorb_new(resolved, before, created_files, created_dirs)
        except Exception:
            pass
        for cp in reversed(created_files):
            try:
                if Path(cp).is_file():
                    Path(cp).unlink(missing_ok=True)
            except Exception as e:
                errs.append(f"{Path(cp).name}: {e}")
        for d in sorted(created_dirs, key=lambda x: -len(Path(x).parts)):
            try:
                Path(d).rmdir()
            except Exception:
                pass
        if created_root and resolved.exists():
            # 兜底：本次新建的根目录内若有漏记的空目录则一并移除（只 rmdir 空目录，绝不删未登记文件）
            try:
                for d in sorted([x for x in resolved.rglob("*") if x.is_dir()], key=lambda x: -len(x.parts)):
                    try:
                        d.rmdir()
                    except Exception:
                        pass
                resolved.rmdir()
            except Exception as e:
                try:
                    left = [str(x.relative_to(resolved)) for x in list(resolved.rglob('*'))[:8]]
                except Exception:
                    left = []
                errs.append(f"目标根目录未能移除：{e}（残留：{', '.join(left) or '未知'}）")
        for anc in missing_anc:
            try:
                anc.rmdir()
            except Exception:
                pass
        return errs

    warnings = []
    steps = []
    helper_results = []
    download_stats = {"files": 0, "bytes": 0}
    t0 = time.time()
    work_tmp = Path(tempfile.mkdtemp(prefix="mcsc_mrpack_"))
    _set_progress(active=True, phase="准备", done=0, total=1, bytes_text="", message="校验索引与目标目录",
                  started_at=time.time())

    try:
        before = _snapshot(resolved)
        if not existed:
            resolved.mkdir(parents=True, exist_ok=False)
            created_root = True
        resolved.resolve()  # 确认可写

        # 1. 官方加载器服务端
        _set_progress(phase="加载器服务端", done=0, total=1, message=f"准备官方 {loader_title} {loader_version} 服务端安装器")
        try:
            if "download_installer" in hooks:
                inst_info = hooks["download_installer"](loader_slug, loader_version, mc_version, work_tmp)
            else:
                inst_info = download_official_installer(
                    loader_slug, loader_version, mc_version, work_dir=work_tmp,
                    timeout=120)
            steps.append({"key": "installer_download", "ok": True, "detail": "官方安装器已下载（" + inst_info.get("hash_note", "") + "）"})
        except Exception as e:
            _absorb_new(resolved, before, created_files, created_dirs)
            raise RuntimeError(f"下载官方加载器安装器失败：{e}")

        _set_progress(phase="加载器服务端", done=0, total=1, message=f"运行官方 {loader_title} 安装器生成服务端（这一步可能需要几分钟下载库文件）")
        try:
            if "run_installer" in hooks:
                ok_run, run_info = hooks["run_installer"](java_path, inst_info["path"], resolved, mc_version, loader_version)
            else:
                ok_run, run_info = run_official_installer(java_path, inst_info["path"], resolved, timeout=1200)
        finally:
            _absorb_new(resolved, before, created_files, created_dirs)
        if not ok_run:
            raise RuntimeError("官方加载器安装器未能生成服务端：" + str(run_info.get("error")) +
                               ("；" + (run_info.get("output_tail") or "")[-500:] if run_info.get("output_tail") else ""))
        win_args_rel = run_info.get("win_args") or ""
        if not win_args_rel or not (resolved / win_args_rel).is_file():
            raise RuntimeError("官方安装器完成后未找到 win_args.txt")
        steps.append({"key": "loader_install", "ok": True, "detail": f"{loader_title} {loader_version} 服务端已安装，启动参数 {win_args_rel}"})
        _set_progress(phase="加载器服务端", done=1, total=1, message="服务端加载器安装完成")

        # 2. 下载 .mrpack 中的服务端模组（校验哈希、不覆盖、并发 4）
        files = parsed["files"]
        mods_dir = resolved / "mods"
        mods_dir.mkdir(parents=True, exist_ok=True)
        before_dl = _snapshot(resolved)
        done_cnt = 0
        dl_lock = threading.Lock()
        total_bytes_expected = sum(int(f.get("size") or 0) for f in files)

        def _dl_one(item):
            dest = resolved.joinpath(*item["path"].split("/"))
            # 二次校验路径在目标目录内
            if not str(dest.resolve()).lower().startswith(str(resolved.resolve()).lower() + os.sep):
                raise DownloadError(f"模组路径越界：{item['path']}")
            rel_dir = dest.parent
            made = []
            cur = rel_dir
            while cur != resolved and not cur.exists():
                made.append(cur)
                cur = cur.parent
            for d in reversed(made):
                try:
                    d.mkdir()
                except FileExistsError:
                    pass
            r = download_verified(item["urls"], dest, sha512=item["sha512"], sha1=item["sha1"],
                                  timeout=90, max_bytes=MRPACK_MOD_MAX_BYTES)
            return item, r

        try:
            if "download_file" in hooks:
                for item in files:
                    dest = resolved.joinpath(*item["path"].split("/"))
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    r = hooks["download_file"](item, dest)
                    if not r or r.get("ok") is False:
                        raise DownloadError(f"{item['filename']} 下载失败（测试注入）")
                    created_files.append(dest)
                    done_cnt += 1
                    _set_progress(phase="整合包模组", done=done_cnt, total=len(files),
                                  message=f"下载服务端模组 {done_cnt}/{len(files)}：{item['filename']}")
            else:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    futs = {pool.submit(_dl_one, it): it for it in files}
                    for fut in as_completed(futs):
                        it = futs[fut]
                        try:
                            _, r = fut.result()
                            with dl_lock:
                                created_files.append(Path(r["path"]))
                                download_stats["files"] += 1
                                download_stats["bytes"] += int(r.get("size") or 0)
                                done_cnt += 1
                                _set_progress(phase="整合包模组", done=done_cnt, total=len(files),
                                              message=f"下载服务端模组 {done_cnt}/{len(files)}：{it['filename']}（SHA512/SHA1 已校验）")
                        except Exception as e:
                            for other in futs:
                                other.cancel()
                            raise RuntimeError(f"整合包模组 {it['filename']} 下载或哈希校验失败：{e}（为保证完整性已停止并回滚）")
        finally:
            _absorb_new(resolved, before_dl, created_files, created_dirs)
        if download_stats["files"] == 0 and files and hooks:
            download_stats["files"] = len(files)

        # 3. overrides / server-overrides
        before_ov = _snapshot(resolved)
        extracted_ov = 0
        skipped_scripts = 0
        try:
            ov_info = _extract_overrides_from_archive(fp, prefix, resolved)
            extracted_ov = ov_info["count"]
            skipped_scripts = ov_info["skipped_scripts"]
        finally:
            _absorb_new(resolved, before_ov, created_files, created_dirs)
        steps.append({"key": "overrides", "ok": True,
                      "detail": f"已应用配置覆盖 {extracted_ov} 个文件（跳过 EULA 与 {skipped_scripts} 个脚本，绝不执行包内脚本）"})

        # 4. 可选辅助模组（失败不毁掉已装好的服务端，但逐项如实报告）
        if selected_helpers:
            before_hp = _snapshot(resolved)
            try:
                helper_results = _install_helper_mods(
                    mods_dir, mc_version, loader_slug, selected_helpers,
                    progress_cb=lambda msg: _set_progress(phase="辅助模组", done=0, total=len(selected_helpers), message=msg))
            finally:
                _absorb_new(resolved, before_hp, created_files, created_dirs)
            ok_helpers = sum(1 for h in helper_results if h.get("ok"))
            for h in helper_results:
                if not h.get("ok"):
                    warnings.append(f"辅助模组未安装：{h.get('name')} — {h.get('error')}")
            steps.append({"key": "helper_mods", "ok": ok_helpers == len(selected_helpers),
                          "detail": f"辅助模组：{ok_helpers}/{len(selected_helpers)} 个可用已装（未匹配到精确版本的不会硬塞）"})

        # 5. 注册实例（失败回滚本次全部内容）
        _set_progress(phase="注册实例", done=0, total=1, message="正在写入实例列表")
        loader_full = f"{loader_title} {loader_version}".strip()
        instance_payload = {
            "name": name or parsed.get("name") or (Path(fp).stem.replace(".mrpack", "")) or "新整合包服务器",
            "dir": str(resolved), "pack": parsed.get("version_id") or parsed.get("name") or "",
            "mc": mc_version, "loader": loader_full, "launch_arg_file": win_args_rel,
            "client_mods_dir": (data.get("client_mods_dir") or "").strip(),
            "mem_mode": data.get("mem_mode") or "manual", "mem_gb": int(data.get("mem_gb") or 8),
            "backup_interval_min": 0, "backup_keep": 10, "pre_start": "", "post_stop": "",
        }
        added = mgr.add_instance(instance_payload)
        if not added.get("ok"):
            raise RuntimeError("实例记录创建失败：" + str(added.get("error")))

        st = parsed["stats"]
        if st.get("skipped_client_only"):
            warnings.append(f"已按整合包标记跳过 {st['skipped_client_only']} 个纯客户端模组/资源（服务端不需要）")
        warnings.append("尚未代签 EULA、未启动服务端；首次开服前请显式同意 EULA，并确认离线/正版与皮肤设置。")
        _set_progress(active=False, phase="完成", done=1, total=1, message="整合包服务端初始化完成")

        sid = (data.get("stage_id") or "").strip()
        if sid and pk.PACK_STAGE_RE.match(sid):
            try:
                (pk.PACK_STAGING / sid).unlink(missing_ok=True)
            except Exception:
                pass
        return {
            "ok": True, "instance": added.get("instance"), "target_dir": str(resolved),
            "kind": "client_pack_mrpack",
            "extracted": {"files": len(created_files), "bytes": download_stats["bytes"], "overrides_files": extracted_ov},
            "pack_mods": {"installed": download_stats["files"] or len(files), "skipped_client_only": st.get("skipped_client_only", 0)},
            "helper_mods": helper_results,
            "steps": steps, "warnings": warnings, "checks": res.get("checks", []),
            "elapsed_s": round(time.time() - t0, 1),
            "next_steps": [
                "实例已创建但未启动；不会运行整合包内脚本、不会代写 eula=true。",
                "如需离线玩家进服与皮肤/UUID 保护，可在「服务器规则 -> 离线联机与皮肤」一键配置。",
                "首次开服前在首屏按提示显式同意 EULA。",
            ],
        }
    except Exception as e:
        rb_errors = _rollback()
        note = "" if not rb_errors else "；回滚时有路径未能清理：" + "、".join(rb_errors[:3])
        _set_progress(active=False, phase="已回滚", done=0, total=0, message=f"初始化失败已回滚：{str(e)[:160]}")
        return {"ok": False, "error": f"整合包初始化失败，已回滚本次写入（原包与已有目录未动）：{e}{note}",
                "rolled_back": not rb_errors, "steps_completed": steps, "helper_mods": helper_results}
    finally:
        shutil.rmtree(work_tmp, ignore_errors=True)
        with _PROGRESS_LOCK:
            _PROGRESS["active"] = False
