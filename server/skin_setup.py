# -*- coding: utf-8 -*-
"""离线联机模式与皮肤 / UUID 保护引导（后端真实逻辑，全部可验证、先备份、不假报成功）。

支持两种皮肤/身份方案（按实例精确 MC 版本 + 加载器匹配，安装前校验 jar 内 mod 描述符）：
- TrueUUID：正版玩家保留真实 UUID 与官方皮肤，普通离线玩家可进，阻止冒名已验证过的名字；
  同一个 jar 需同时放进服务端与每位朋友的客户端 mods（自动生成分发目录与说明）。
- SkinsRestorer：服务端皮肤恢复插件（离线玩家可用 /skin 换肤）；仅当其官方有精确兼容的
  NeoForge/Fabric 构建时安装（例如 NeoForge 1.21.1 无官方构建，绝不误装 Bukkit 版插件）。
"""
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from .config import load_settings
from .props import read_props, write_props
from .net_dl import fetch_bytes, download_verified, host_allowed

API_BASE = "https://api.modrinth.com/v2"
_OPTIONS_CACHE = {"key": "", "ts": 0, "data": None}
_OPTIONS_TTL_OK = 600       # 成功查询缓存 10 分钟，避免来回切页频繁重查
_OPTIONS_TTL_FAIL = 8       # 网络失败最多短暂记 8 秒，恢复后自动重试不被锁死

SKIN_PROJECTS = {
    "trueuuid": {
        "project": "trueuuid", "name": "TrueUUID", "mod_substr": "trueuuid",
        "need_client_copy": True,
        "summary": "服务端+朋友客户端都放同一个 jar：正版保留真实 UUID/皮肤，离线可进，防止冒名已验证过的玩家名",
    },
    "skinsrestorer": {
        "project": "skinsrestorer", "name": "SkinsRestorer", "mod_substr": "skinsrestorer",
        "need_client_copy": False,
        "summary": "只需服务端安装：离线玩家可用 /skin 命令换皮肤（仅限有精确加载器版本构建的 MC 版本）",
    },
}


def instance_loader_mc(mgr):
    inst = mgr.inst() or {}
    loader_raw = str(inst.get("loader") or "").lower()
    loader_slug = ""
    if "neoforge" in loader_raw:
        loader_slug = "neoforge"
    elif "forge" in loader_raw:
        loader_slug = "forge"
    elif "fabric" in loader_raw:
        loader_slug = "fabric"
    mc = str(inst.get("mc") or "").strip()
    sd = mgr.server_dir()
    if not loader_slug or not mc:
        try:
            candidates = sorted(list(sd.glob("libraries/net/neoforged/neoforge/*/win_args.txt")))
            candidates += sorted(list(sd.glob("libraries/net/minecraftforge/forge/*/win_args.txt")))
            for p in candidates:
                rel = str(p.relative_to(sd)).replace("\\", "/")
                m = re.match(r"libraries/net/neoforged/neoforge/([^/]+)/win_args\.txt", rel, re.I)
                if m:
                    loader_slug = loader_slug or "neoforge"
                    ver = m.group(1)
                    mm = re.match(r"^(\d+\.\d+(?:\.\d+)?)", ver)
                    if not mc and mm:
                        mc = mm.group(1)
                    break
                m = re.match(r"libraries/net/minecraftforge/forge/([^/]+)/win_args\.txt", rel, re.I)
                if m:
                    loader_slug = loader_slug or "forge"
                    mm = re.match(r"^(\d+\.\d+(?:\.\d+)?)-", m.group(1))
                    if not mc and mm:
                        mc = mm.group(1)
                    break
        except Exception:
            pass
    loader_label = {"neoforge": "NeoForge", "forge": "Forge", "fabric": "Fabric"}.get(loader_slug, loader_slug or "未知")
    return loader_slug, mc, loader_label


def _http_json(url, timeout=12):
    raw = fetch_bytes(url, timeout=timeout, max_bytes=8 * 1024 * 1024)
    return json.loads(raw.decode("utf-8", errors="replace"))


def find_compatible_version(project_slug, loader_slug, mc_version):
    """从 Modrinth 按精确 loader + game_version 查询可用构建；返回 (ok, version_dict_or_none, error)。"""
    import urllib.parse
    if not loader_slug or not mc_version:
        return False, None, "未能确认实例的加载器或 Minecraft 版本"
    params = urllib.parse.urlencode({
        "loaders": json.dumps([loader_slug]),
        "game_versions": json.dumps([mc_version]),
    })
    api_base = API_BASE.rstrip("/")
    try:
        arr = _http_json(f"{api_base}/project/{project_slug}/version?{params}", timeout=6)
    except Exception as e:
        return False, None, f"连接 Modrinth 查询兼容版本失败：{e}"
    for v in (arr or []):
        if loader_slug not in (v.get("loaders") or []) or mc_version not in (v.get("game_versions") or []):
            continue
        files = v.get("files") or []
        f0 = next((f for f in files if f.get("primary") and str(f.get("filename", "")).endswith(".jar")), None)
        if not f0:
            f0 = next((f for f in files if str(f.get("filename", "")).endswith(".jar")), None)
        if not f0:
            continue
        url = f0.get("url") or ""
        if not host_allowed(url):
            continue
        fname = str(f0.get("filename") or "")
        if fname != os.path.basename(fname):
            continue
        hashes = f0.get("hashes") or {}
        if not (hashes.get("sha512") or hashes.get("sha1")):
            continue
        return True, {
            "version_id": v.get("id") or "", "version_number": v.get("version_number") or "",
            "version_type": v.get("version_type") or "release", "filename": fname,
            "size": int(f0.get("size") or 0), "url": url,
            "sha512": hashes.get("sha512") or "", "sha1": hashes.get("sha1") or "",
        }, ""
    return True, None, ""


def _mod_ids_in_descriptor(jar_path, loader_slug=None):
    """读取 jar 内加载器 mod 描述符中的 modId 列表；没有加载器描述符返回空列表（Bukkit 插件就是这种情况）。"""
    try:
        with zipfile.ZipFile(jar_path) as z:
            names = set(z.namelist())
            ids = set()
            for entry in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
                if entry in names:
                    # 若指定了 loader，非 neoforge 加载器不要把 forge/neoforge 描述符当 fabric
                    txt = z.read(entry)[:1024 * 1024].decode("utf-8", errors="replace")
                    for m in re.finditer(r'modId\s*=\s*["\']([^"\']+)["\']', txt):
                        ids.add(m.group(1).strip().lower())
            if "fabric.mod.json" in names:
                fd = json.loads(z.read("fabric.mod.json")[:1024 * 1024].decode("utf-8", errors="replace"))
                if fd.get("id"):
                    ids.add(str(fd["id"]).strip().lower())
            if loader_slug == "neoforge":
                return list(ids) if ("META-INF/neoforge.mods.toml" in names or "META-INF/mods.toml" in names) else []
            if loader_slug == "forge":
                return list(ids) if "META-INF/mods.toml" in names else []
            if loader_slug == "fabric":
                return list(ids) if "fabric.mod.json" in names else []
            return list(ids)
    except Exception:
        return []


def _find_existing_mod(mgr, mod_substr, loader_slug):
    """在 mods/ 与 mods_disabled/ 查找同 modId 模组，避免重复安装。"""
    sd = mgr.server_dir()
    for sub, disabled in (("mods", False), ("mods_disabled", True)):
        d = sd / sub
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.jar")):
            ids = _mod_ids_in_descriptor(p, loader_slug)
            if any(mod_substr in mid for mid in ids):
                return {"path": p, "filename": p.name, "disabled": disabled}
    return None


def skin_options(mgr, force=False):
    loader_slug, mc_version, loader_label = instance_loader_mc(mgr)
    key = f"{mgr.inst().get('id')}|{loader_slug}|{mc_version}"
    now = time.time()
    cache_ttl = _OPTIONS_TTL_OK if (_OPTIONS_CACHE["data"] and not _OPTIONS_CACHE["data"].get("_net_fail")) else _OPTIONS_TTL_FAIL
    if not force and _OPTIONS_CACHE["data"] and _OPTIONS_CACHE["key"] == key and now - _OPTIONS_CACHE["ts"] < cache_ttl:
        d = dict(_OPTIONS_CACHE["data"])
        d.pop("_net_fail", None)
        props = read_props(mgr.server_dir())
        d["online_mode"] = props.get("online-mode")
        d["whitelist"] = props.get("white-list")
        d["busy"] = mgr.is_running()
        return d
    result = {"ok": True, "instance_id": mgr.inst().get("id"), "instance_name": mgr.inst().get("name"),
              "mc_version": mc_version, "loader": loader_slug, "loader_label": loader_label,
              "busy": mgr.is_running(), "options": {}, "warnings": []}
    can_query = bool(loader_slug in ("neoforge", "forge", "fabric") and mc_version)
    if not can_query:
        for mode, meta in SKIN_PROJECTS.items():
            result["options"][mode] = {
                "available": None, "name": meta["name"], "summary": meta["summary"],
                "reason": "未能确认当前实例的加载器或 MC 版本，请先核对实例信息",
            }
    else:
        from concurrent.futures import ThreadPoolExecutor
        q_modes = list(SKIN_PROJECTS.items())
        # 两个 Modrinth 查询并行发起，减少用户等待时间
        with ThreadPoolExecutor(max_workers=len(q_modes)) as ex:
            futs = {ex.submit(find_compatible_version, meta["project"], loader_slug, mc_version): (mode, meta)
                    for mode, meta in q_modes}
            for fut, (mode, meta) in futs.items():
                try:
                    ok_q, ver, err = fut.result(timeout=14)
                except Exception as e:
                    ok_q, ver, err = False, None, f"查询超时：{e}"
                if not ok_q:
                    result["options"][mode] = {"available": None, "name": meta["name"], "summary": meta["summary"],
                                               "reason": err, "short_reason": "网络查询未成功，点右上角重试"}
                elif not ver:
                    if mode == "skinsrestorer" and loader_slug in ("neoforge", "forge"):
                        note = f"官方暂无 {loader_label} {mc_version} 构建（NeoForge 版从 MC 1.21.6 起才有）"
                        short = f"暂无 {loader_label} {mc_version} 构建"
                    elif mode == "trueuuid":
                        note = f"TrueUUID 暂无精确匹配 {loader_label} + MC {mc_version} 的版本（该模组只发布精确目标版本）"
                        short = f"暂无适配 MC {mc_version} 的版本"
                    else:
                        note, short = f"Modrinth 上暂无 {loader_label} + {mc_version} 的兼容版本", "暂无兼容版本"
                    result["options"][mode] = {"available": False, "name": meta["name"], "summary": meta["summary"],
                                               "reason": note, "short_reason": short}
                else:
                    result["options"][mode] = {
                        "available": True, "name": meta["name"], "summary": meta["summary"],
                        "version_number": ver["version_number"], "filename": ver["filename"],
                        "need_client_copy": meta["need_client_copy"],
                    }
    has_net_fail = any(v.get("available") is None and loader_slug in ("neoforge", "forge", "fabric") and mc_version
                       for v in result["options"].values())
    if loader_slug == "neoforge" and mc_version and not result["options"].get("skinsrestorer", {}).get("available"):
        if result["options"].get("trueuuid", {}).get("available"):
            result["warnings"].append("当前实例推荐选 TrueUUID：原生匹配本版本，且同时保护正版 UUID/皮肤与冒名验证。")
    props = read_props(mgr.server_dir())
    result["online_mode"] = props.get("online-mode")
    result["whitelist"] = props.get("white-list")
    cache_copy = dict(result)
    cache_copy["_net_fail"] = has_net_fail
    _OPTIONS_CACHE.update({"key": key, "ts": now, "data": cache_copy})
    return result


def _write_props_verified(sd: Path, updates):
    write_props(sd, updates)
    got = read_props(sd)
    for k, v in updates.items():
        if str(got.get(k)) != str(v):
            raise IOError(f"写入 {k} 后校验不一致")


def apply_offline_setup(mgr, data):
    ok_op, err_op = mgr._begin_op("offline_skin_setup")
    if not ok_op:
        return {"ok": False, "code": "busy", "error": err_op}
    steps = []
    warnings = []
    props_updated = False
    backup_path = ""
    try:
        mgr._refresh()
        if mgr.status in ("running", "starting", "stopping") or mgr.is_running():
            return {"ok": False, "error": "服务器正在运行或启动/停止中，不能修改验证模式或安装皮肤模组；请先停止服务器"}
        req_inst = str(data.get("instance_id") or "").strip()
        active_id = mgr.inst().get("id")
        if req_inst and req_inst != active_id:
            return {"ok": False, "error": "目标实例与当前选中实例不一致，未修改任何文件（请先切换实例）"}
        sd = mgr.server_dir().resolve()
        if not sd.is_dir():
            return {"ok": False, "error": f"实例目录不存在：{sd}"}

        online_raw = data.get("online_mode", None)
        whitelist_raw = data.get("whitelist", None)
        skin_mode = str(data.get("skin_mode") or "none").strip().lower()
        if skin_mode not in ("none", "trueuuid", "skinsrestorer"):
            return {"ok": False, "error": "未知的皮肤方案"}

        updates = {}
        if online_raw is not None:
            updates["online-mode"] = "true" if bool(online_raw) else "false"
        if whitelist_raw is not None:
            updates["white-list"] = "true" if bool(whitelist_raw) else "false"

        if updates:
            pfile = sd / "server.properties"
            try:
                if pfile.exists():
                    ts = time.strftime("%Y%m%d-%H%M%S")
                    backup_path = str(sd / f"server.properties.bak-{ts}")
                    # 同秒重名不覆盖旧备份
                    n = 1
                    while Path(backup_path).exists():
                        backup_path = str(sd / f"server.properties.bak-{ts}-{n}")
                        n += 1
                    shutil.copy2(str(pfile), backup_path)
                _write_props_verified(sd, updates)
                props_updated = True
                label_parts = []
                if "online-mode" in updates:
                    label_parts.append(f"online-mode={updates['online-mode']}")
                if "white-list" in updates:
                    label_parts.append(f"white-list={updates['white-list']}")
                detail = "已写入 " + "、".join(label_parts)
                if backup_path:
                    detail += f"（原配置已备份为 {Path(backup_path).name}）"
                steps.append({"key": "properties", "ok": True, "label": "修改 server.properties", "detail": detail})
                if updates.get("online-mode") == "false":
                    warnings.append("已关闭正版验证（online-mode=false）：未装 TrueUUID 等验证保护时，任何人可用任意离线名字进入并冒名存档/背包/OP 权限。")
            except Exception as e:
                steps.append({"key": "properties", "ok": False, "label": "修改 server.properties", "detail": str(e)})

        distribution_dir = ""
        skin_step_detail = ""
        if skin_mode != "none":
            meta = SKIN_PROJECTS[skin_mode]
            loader_slug, mc_version, loader_label = instance_loader_mc(mgr)
            existing = _find_existing_mod(mgr, meta["mod_substr"], loader_slug)
            try:
                if existing:
                    if existing["disabled"]:
                        en = mgr.restore_mods_from_disabled([existing["filename"]])
                        if not en.get("ok"):
                            raise RuntimeError("模组在禁用目录中且启用失败：" + str(en.get("error") or "恢复失败"))
                        skin_step_detail = f"已有 {existing['filename']}（原本处于禁用状态），已为你重新启用，未重复下载"
                    else:
                        skin_step_detail = f"服务端 mods 已存在 {existing['filename']}，未重复下载或覆盖"
                    modid_files = [existing["filename"]]
                else:
                    ok_q, ver, err_q = find_compatible_version(meta["project"], loader_slug, mc_version)
                    if not ok_q:
                        raise RuntimeError(err_q)
                    if not ver:
                        raise RuntimeError(
                            f"Modrinth 上暂无匹配 {loader_label} + MC {mc_version} 的 {meta['name']} 官方构建，未安装任何 jar。"
                            + ("（SkinsRestorer NeoForge 版仅从 1.21.6 起；本版本可选 TrueUUID）" if skin_mode == "skinsrestorer" else "")
                        )
                    mods_dir = sd / "mods"
                    mods_dir.mkdir(parents=True, exist_ok=True)
                    tmp_dir = Path(tempfile.mkdtemp(prefix="mcsc_skin_"))
                    try:
                        tmp_jar = tmp_dir / ver["filename"]
                        download_verified([ver["url"]], tmp_jar, sha512=ver["sha512"], sha1=ver["sha1"], timeout=90)
                        desc_ids = _mod_ids_in_descriptor(tmp_jar, loader_slug)
                        if not any(meta["mod_substr"] in mid for mid in desc_ids):
                            raise RuntimeError(
                                f"下载到的 {ver['filename']} 内没有 {loader_label} 的模组描述符（可能是其他平台插件），已拒绝放进 mods 文件夹")
                        dest = mods_dir / ver["filename"]
                        if dest.exists():
                            raise RuntimeError(f"目标文件已存在但未匹配到 {meta['name']}，拒绝覆盖：{ver['filename']}")
                        shutil.move(str(tmp_jar), str(dest))
                    finally:
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                    modid_files = [ver["filename"]]
                    skin_step_detail = f"已下载 {ver['filename']}（SHA512/SHA1 与 {loader_label} mod 描述符校验通过）放入服务端 mods/"

                # TrueUUID：额外准备朋友客户端分发目录与说明
                if meta["need_client_copy"] and modid_files:
                    src_jar = next((sd / "mods" / f for f in modid_files if (sd / "mods" / f).exists()), None)
                    if src_jar:
                        dist = sd / "朋友客户端请放入-mods"
                        dist.mkdir(exist_ok=True)
                        dst_jar = dist / src_jar.name
                        if not dst_jar.exists() or dst_jar.stat().st_size != src_jar.stat().st_size:
                            shutil.copy2(str(src_jar), str(dst_jar))
                        distribution_dir = str(dist)
                        readme = (
                            "【朋友客户端也要装这个模组才能进服】\r\n\r\n"
                            f"1. 把这个文件放进朋友游戏客户端的 mods 文件夹（必须和客户端 MC {mc_version}、{loader_label} 匹配）：\r\n"
                            f"   {src_jar.name}\r\n"
                            "2. 服务端已设为 online-mode=false 以允许离线玩家加入，但 TrueUUID 会做真实会话验证：\r\n"
                            "   - 正版玩家：自动保留真实 UUID、正版名字大小写和官方皮肤；\r\n"
                            "   - 普通离线玩家：可以正常进入；但不能冒名顶替已经用正版验证过的名字（防止盗号/冒名拿 OP 和背包）。\r\n"
                            "3. 朋友的游戏必须也装同一个 TrueUUID jar，否则会因缺少模组被拒绝进入。\r\n"
                            "4. 客户端专用模组（例如光影、钠等）仍按朋友客户端自己的版本装，不要塞进服务端。\r\n"
                        )
                        (dist / "朋友使用说明.txt").write_text(readme, encoding="utf-8")
                        skin_step_detail += f"；已生成分发目录「{dist.name}」（含同名 jar 和说明）"
                steps.append({"key": "skin_mod", "ok": True, "label": f"安装 {meta['name']}", "detail": skin_step_detail})
            except Exception as e:
                steps.append({"key": "skin_mod", "ok": False, "label": f"安装 {meta['name']}", "detail": str(e)})

        all_ok = bool(steps) and all(s["ok"] for s in steps)
        return {
            "ok": all_ok, "partial": (not all_ok and any(s["ok"] for s in steps)),
            "steps": steps, "warnings": warnings, "props": read_props(sd),
            "props_updated": props_updated, "backup": backup_path,
            "distribution_dir": distribution_dir,
            "distribution_relpath": ("朋友客户端请放入-mods" if distribution_dir else ""), "instance_id": active_id,
            "restart_note": "服务器当前处于停止状态；配置与模组将在下次启动时生效。" if all_ok else "部分步骤未成功，请查看下方逐项结果（已成功的部分不会被悄悄回滚掩盖）",
        }
    finally:
        mgr._end_op()
