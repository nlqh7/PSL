# -*- coding: utf-8 -*-
"""本轮补全功能的隔离回归测试（全部在临时目录内；绝不触碰真实 world/mods/server.properties，不签 EULA）。

覆盖：
1. 模组目录中文名/分类扩展与 mods() 缓存顺序
2. net_dl 哈希校验、不覆盖提交、URL 白名单
3. mod_ops 定位 jar、回收站删除（注入 recycler）、路径越界/运行中拒绝
4. clean_memory 失败不假报 ok、保护关键进程
5. skin_setup 备份先行、instance_id 校验、运行中拒绝、Bukkit 插件拒装、TrueUUID 分发目录
6. .mrpack 客户端整合包转服务端（真实本地 HTTP 下载 + SHA512 校验 + hook 安装器）、
   不签 EULA、不执行脚本、跳过纯客户端项、未同意官方安装器拒绝、辅助模组失败不回滚基础、
   模组下载失败与安装器失败精确回滚且原包不动、CurseForge manifest.json 仍拒绝自动转换。

运行：python tests/test_feature_completion.py
"""
import hashlib
import http.server
import io
import json
import shutil
import socket
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_LOCAL_JAVA21 = Path(r"D:\Java21\jdk-21.0.13.1+2\bin\java.exe")
JAVA21 = str(_LOCAL_JAVA21) if _LOCAL_JAVA21.is_file() else (shutil.which("java") or sys.executable)


def sha512_hex(b):
    return hashlib.sha512(b).hexdigest()


def sha1_hex(b):
    return hashlib.sha1(b).hexdigest()


class LocalFileServer:
    def __init__(self, files: dict):
        self.files = files
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                key = self.path.lstrip("/")
                if key not in outer.files:
                    self.send_response(404)
                    self.end_headers()
                    return
                body = outer.files[key]
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()

    def url(self, name):
        return f"http://127.0.0.1:{self.port}/{name}"


def make_neoforge_jar_bytes(mod_id="trueuuid", extra_mods=False):
    toml = f'modLoader="javafml"\nloaderVersion="[21,)"\n[[mods]]\nmodId="{mod_id}"\nversion="1.3.0"\ndisplayName="{mod_id}"\n'
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as z:
        z.writestr("META-INF/neoforge.mods.toml", toml)
    return bio.getvalue()


def make_bukkit_jar_bytes():
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as z:
        z.writestr("plugin.yml", "name: SkinsRestorer\nmain: net.skinsrestorer.bukkit.SkinsRestorer\nversion: 15.0\n")
    return bio.getvalue()


def write_mrpack(path: Path, mod_files, overrides=None):
    idx = {
        "formatVersion": 1,
        "game": "minecraft",
        "versionId": "1.0.0",
        "name": "隔离测试整合包",
        "files": mod_files,
        "dependencies": {"minecraft": "1.21.1", "neoforge": "21.1.192"},
    }
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("modrinth.index.json", json.dumps(idx))
        for name, content in (overrides or {}).items():
            z.writestr(name, content)


def setup_iso(tmp: Path):
    iso = tmp / "app"
    shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
    srv = tmp / "srv_default"
    (srv / "mods").mkdir(parents=True)
    (srv / "mods_disabled").mkdir()
    (srv / "server.properties").write_text("server-port=25565\nonline-mode=true\nwhite-list=false\nlevel-name=world\n", encoding="utf-8")
    (tmp / "world_sentinel").write_text("DO-NOT-TOUCH", encoding="utf-8")
    (srv / "eula.txt")  # 默认不存在
    cl = tmp / "client_mods"
    cl.mkdir()
    settings = {
        "http_port": 17987,
        "server_dir": str(srv),
        "client_mods_dir": str(cl),
        "java_path": JAVA21,
        "launch_arg_file": "args.txt",
        "auto_clean_before_start": False,
    }
    (iso / "settings.json").write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    inst = {
        "active": "default",
        "list": [{
            "id": "default", "name": "隔离实例", "dir": str(srv), "client_mods_dir": str(cl),
            "mc": "1.21.1", "loader": "NeoForge 21.1.192", "mem_mode": "manual", "mem_gb": 4,
            "launch_arg_file": "args.txt", "backup_interval_min": 0,
        }],
    }
    (iso / "instances.json").write_text(json.dumps(inst, ensure_ascii=False), encoding="utf-8")
    sys.path.insert(0, str(iso))
    from server.manager import ServerManager
    mgr = ServerManager()
    return mgr, srv


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_newfeat_")).resolve()
    try:
        mgr, srv = setup_iso(tmp)
        from server import net_dl, mod_ops, mod_catalog, pack_convert, skin_setup, sysinfo
        from server import packs

        # 1. 中文名与分类
        zh, cat = mod_catalog.lookup_known("appleskin", "appleskin-forge-1.21.1")
        assert zh == "苹果皮" and cat, (zh, cat)
        assert mod_catalog.MOD_SLUG_ZH.get("lithium") == "锂" and mod_catalog.project_zh_title("lithium", "Lithium") == "锂 | Lithium"
        assert mod_catalog.infer_category("unknownmodxyz", "unknownmodxyz") in ("实用", "优化", "性能优化", "其他", "玩法", "装饰", "科技") or isinstance(mod_catalog.infer_category("x", "x"), str)

        # mods() 缓存顺序：第二次调用未变文件时不重复解析 jar
        jar1 = srv / "mods" / "appleskin-1.21.1-1.0.jar"
        jar1.write_bytes(make_neoforge_jar_bytes("appleskin"))
        calls = {"n": 0}
        mgr_mod = sys.modules[type(mgr).__module__]
        orig_meta = mgr_mod._read_jar_meta

        def counting_meta(*a, **kw):
            calls["n"] += 1
            return orig_meta(*a, **kw)
        mgr_mod._read_jar_meta = counting_meta
        mgr.mods()
        first_calls = calls["n"]
        calls["n"] = 0
        mgr.mods()
        assert calls["n"] == 0 and first_calls >= 1, (first_calls, calls["n"])
        # 往禁用目录加 jar 后缓存应立即失效
        (srv / "mods_disabled" / "cachedisabled-1.0.jar").write_bytes(make_neoforge_jar_bytes("cachedisabled"))
        m_dis = mgr.mods()
        assert any(x["name"].startswith("cachedisabled") for x in m_dis["disabled_entries"]), "禁用目录新增后缓存未失效"
        mgr_mod._read_jar_meta = orig_meta

        # 2. net_dl 本地 HTTP 下载 + 哈希 + 不覆盖 + 白名单
        assert net_dl.host_allowed("http://127.0.0.1:1234/a.jar")
        assert net_dl.host_allowed("https://cdn.modrinth.com/data/abc/versions/1/a.jar")
        assert not net_dl.host_allowed("http://cdn.modrinth.com/data/a.jar"), "非 localhost 禁止明文 http"
        assert not net_dl.host_allowed("https://evil.example.com/a.jar")
        blob = b"hello-mod-bytes-123"
        with LocalFileServer({"good.jar": blob}) as ls:
            dest = tmp / "dl_good.jar"
            r = net_dl.download_verified([ls.url("good.jar")], dest, sha512=sha512_hex(blob), sha1=sha1_hex(blob))
            assert dest.read_bytes() == blob
            # 同名拒绝覆盖
            dest.write_bytes(b"EXISTING")
            try:
                net_dl.download_verified([ls.url("good.jar")], dest, sha512=sha512_hex(blob))
                raise AssertionError("同名文件被覆盖了")
            except net_dl.DownloadError:
                pass
            assert dest.read_bytes() == b"EXISTING"
            # 哈希不匹配拒绝且不留下 .part
            bad = tmp / "badhash.jar"
            try:
                net_dl.download_verified([ls.url("good.jar")], bad, sha512="0" * 128)
                raise AssertionError("错误哈希未拦截")
            except net_dl.DownloadError:
                pass
            assert not bad.exists() and not Path(str(bad) + ".part").exists()

        # 3. mod_ops：定位 jar、路径越界、回收站删除与运行中拒绝
        seen_paths = []
        r_open = mod_ops.open_mod_location(mgr, {"filename": jar1.name, "_opener": lambda p: seen_paths.append(p)})
        assert r_open["ok"] and seen_paths[0] == jar1.resolve(), r_open
        assert mod_ops.open_mod_location(mgr, {"filename": "../server.properties"})["ok"] is False
        assert mod_ops.open_mod_location(mgr, {"filename": "missing.jar"})["ok"] is False

        recycle_bin = tmp / "fake_recycle_bin"
        recycle_bin.mkdir()

        def fake_recycler(p: Path):
            shutil.move(str(p), str(recycle_bin / p.name))
            return True, "已移入测试回收站"

        del_target = srv / "mods" / "todelete-1.0.jar"
        del_target.write_bytes(b"delete-me")
        # 运行中拒绝
        mgr.status = "running"
        r_del_running = mod_ops.delete_mod_recycle(mgr, {"filename": del_target.name, "_recycler": fake_recycler})
        assert r_del_running["ok"] is False and del_target.exists(), r_del_running
        mgr.status = "stopped"
        r_del = mod_ops.delete_mod_recycle(mgr, {"filename": del_target.name, "_recycler": fake_recycler})
        assert r_del["ok"] and not del_target.exists() and (recycle_bin / del_target.name).exists(), r_del
        # 回收站不可用时不硬删、不假报成功
        fail_target = srv / "mods" / "keepme-1.0.jar"
        fail_target.write_bytes(b"keep-me")
        r_faildel = mod_ops.delete_mod_recycle(mgr, {"filename": fail_target.name, "_recycler": lambda p: (False, "回收站不可用")})
        assert r_faildel["ok"] is False and fail_target.exists()

        # 4. clean_memory 失败不假报成功
        orig_run = sysinfo.subprocess.run

        class FakeCP:
            returncode = 1
            stdout = ""

        sysinfo.subprocess.run = lambda *a, **kw: FakeCP()
        try:
            cm = sysinfo.clean_memory(exclude_pids={1234})
            assert cm["ok"] is False and cm["freed_mb"] == 0 and cm["error"], cm
        finally:
            sysinfo.subprocess.run = orig_run

        # 5. skin_setup：运行中拒绝 / instance 不匹配 / TrueUUID 全流程 + Bukkit 插件拒装
        props_before = (srv / "server.properties").read_bytes()
        r_mis = skin_setup.apply_offline_setup(mgr, {"instance_id": "other-instance", "online_mode": False})
        assert r_mis["ok"] is False and not r_mis.get("props_updated") and (srv / "server.properties").read_bytes() == props_before, r_mis
        mgr.status = "running"
        r_live = skin_setup.apply_offline_setup(mgr, {"instance_id": "default", "online_mode": False, "skin_mode": "trueuuid"})
        assert r_live["ok"] is False and (srv / "server.properties").read_bytes() == props_before
        mgr.status = "stopped"

        # 构造皮肤模组 jar 并 mock 版本匹配与下载
        tu_jar = make_neoforge_jar_bytes("trueuuid")
        orig_fcv = skin_setup.find_compatible_version
        orig_dv = skin_setup.download_verified

        def fake_fcv(slug, loader, mc):
            assert slug in ("trueuuid", "skinsrestorer")
            assert loader == "neoforge" and mc == "1.21.1", (loader, mc)
            return True, {
                "id": "v1", "version_number": "1.3.0", "filename": "trueuuid-1.3.0-neoforge-1.21.1.jar",
                "url": "https://cdn.modrinth.com/test.jar", "sha512": sha512_hex(tu_jar), "sha1": sha1_hex(tu_jar),
            }, ""

        def fake_dv(urls, dest, sha512="", sha1="", **kw):
            Path(dest).write_bytes(tu_jar)
            return {"ok": True, "path": str(dest)}

        skin_setup.find_compatible_version = fake_fcv
        skin_setup.download_verified = fake_dv
        try:
            r_skin = skin_setup.apply_offline_setup(mgr, {
                "instance_id": "default", "online_mode": False, "whitelist": True, "skin_mode": "trueuuid",
            })
            assert r_skin["ok"] is True, r_skin
            assert r_skin["backup"] and Path(r_skin["backup"]).exists(), "未生成配置备份"
            bak_txt = Path(r_skin["backup"]).read_text(encoding="utf-8")
            assert "online-mode=true" in bak_txt, "备份不是修改前的原配置"
            props_now = (srv / "server.properties").read_text(encoding="utf-8")
            assert "online-mode=false" in props_now and "white-list=true" in props_now
            assert (srv / "mods" / "trueuuid-1.3.0-neoforge-1.21.1.jar").exists()
            dist = srv / "朋友客户端请放入-mods"
            assert (dist / "trueuuid-1.3.0-neoforge-1.21.1.jar").exists() and (dist / "朋友使用说明.txt").exists()
            assert r_skin["distribution_relpath"] == "朋友客户端请放入-mods"

            # SkinsRestorer 下到 Bukkit 插件 jar 必须拒装且不能放进 mods/
            buk_jar = make_bukkit_jar_bytes()
            skin_setup.find_compatible_version = lambda *a: (True, {
                "id": "b1", "version_number": "15.0", "filename": "SkinsRestorer-bukkit.jar",
                "url": "https://cdn.modrinth.com/b.jar", "sha512": sha512_hex(buk_jar), "sha1": sha1_hex(buk_jar),
            }, "")

            def fake_dv_buk(urls, dest, **kw):
                Path(dest).write_bytes(buk_jar)
                return {"ok": True}

            skin_setup.download_verified = fake_dv_buk
            r_buk = skin_setup.apply_offline_setup(mgr, {"instance_id": "default", "skin_mode": "skinsrestorer"})
            assert r_buk["ok"] is False and r_buk["partial"] is False, r_buk
            assert not (srv / "mods" / "SkinsRestorer-bukkit.jar").exists(), "Bukkit 插件被塞进了服务端 mods！"

            # 无匹配版本时返回 ok:False 并写明原因，不塞任何 jar
            skin_setup.find_compatible_version = lambda *a: (False, None, "无精确构建")
            r_none = skin_setup.apply_offline_setup(mgr, {"instance_id": "default", "skin_mode": "skinsrestorer"})
            assert r_none["ok"] is False and not r_none["partial"]
            skin_step = next(s for s in r_none["steps"] if s["key"] == "skin_mod")
            assert "无精确构建" in skin_step["detail"]
        finally:
            skin_setup.find_compatible_version = orig_fcv
            skin_setup.download_verified = orig_dv

        # 6. .mrpack 客户端整合包转换
        # 6a. identify 分类
        mod1_bytes = b"MOD-SERVER-ONE-PAYLOAD"
        mod2_bytes = b"MOD-SERVER-TWO-PAYLOAD"
        m1_name, m2_name = "mod1-1.0.jar", "mod2-1.0.jar"
        mp_path = tmp / "SamplePack-1.0.0.mrpack"
        files_idx = [
            {"path": f"mods/{m1_name}", "hashes": {"sha512": sha512_hex(mod1_bytes), "sha1": sha1_hex(mod1_bytes)},
             "env": {"client": "optional", "server": "required"}, "downloads": ["PLACEHOLDER_1"], "fileSize": len(mod1_bytes)},
            {"path": f"mods/{m2_name}", "hashes": {"sha512": sha512_hex(mod2_bytes), "sha1": sha1_hex(mod2_bytes)},
             "env": {"client": "required", "server": "optional"}, "downloads": ["PLACEHOLDER_2"], "fileSize": len(mod2_bytes)},
            {"path": "mods/clientonly.jar", "hashes": {"sha512": sha512_hex(b"CLIENT"), "sha1": sha1_hex(b"CLIENT")},
             "env": {"client": "required", "server": "unsupported"}, "downloads": ["http://127.0.0.1/clientonly.jar"], "fileSize": 6},
        ]
        write_mrpack(mp_path, files_idx, overrides={
            "overrides/config/pack-common.toml": "mode = 'server'\n",
            "overrides/eula.txt": "eula=true\n",          # 包内试图代签 eula —— 必须被拒绝写入
            "overrides/start-server.bat": "@echo off\r\nstart cmd.exe\r\n",
            "client-overrides/options.txt": "clientOnlySetting=true\n",
            "server-overrides/config/server-only.toml": "srv = true\n",
        })
        # 把真实下载地址填进 downloads
        with LocalFileServer({m1_name: mod1_bytes, m2_name: mod2_bytes}) as ls:
            files_idx[0]["downloads"] = [ls.url(m1_name)]
            files_idx[1]["downloads"] = [ls.url(m2_name)]
            write_mrpack(mp_path, files_idx, overrides={
                "overrides/config/pack-common.toml": "mode = 'server'\n",
                "overrides/eula.txt": "eula=true\n",
                "overrides/start-server.bat": "@echo off\r\nstart cmd.exe\r\n",
                "client-overrides/options.txt": "clientOnlySetting=true\n",
                "server-overrides/config/server-only.toml": "srv = true\n",
            })
            src_sha_before = hashlib.sha256(mp_path.read_bytes()).hexdigest()
            ident = packs.pack_identify({"path": str(mp_path)})
            assert ident["ok"] and ident["kind"] == "client_pack_mrpack" and ident["init_supported"], (ident.get("kind"), ident.get("init_reason"))
            assert ident["detected"]["mrpack_server_mods"] == 2 and ident["detected"]["mrpack_client_only_skipped"] == 1, ident["detected"]
            assert ident["detected"]["init_mode"] == "mrpack_convert"

            # 未勾选同意官方安装器：拒绝且目标目录不创建
            no_consent_dir = tmp / "out_no_consent"
            r_nc = packs.pack_init({"path": str(mp_path), "target_dir": str(no_consent_dir), "name": "无同意测试", "java_path": JAVA21}, mgr)
            assert r_nc["ok"] is False and r_nc.get("code") == "need_loader_consent", r_nc
            assert not no_consent_dir.exists(), "未同意官方安装器时却创建了目录"

            # hook：模拟官方安装器生成 libraries/.../win_args.txt（在临时目标目录内）
            def hook_dl_inst(loader_slug, loader_version, mc_version, work_tmp):
                assert loader_slug == "neoforge" and mc_version == "1.21.1"
                p = Path(work_tmp) / "neoforge-installer.jar"
                p.write_bytes(b"fake-installer-jar")
                return {"path": str(p), "hash_note": "测试安装器占位"}

            def hook_run_inst_ok(java_path, inst_path, target_dir, mc, lv):
                win_rel = f"libraries/net/neoforged/neoforge/{lv}/win_args.txt"
                w = Path(target_dir) / win_rel
                w.parent.mkdir(parents=True, exist_ok=True)
                w.write_text("--mods @libraries/args.txt\n", encoding="utf-8")
                (Path(target_dir) / "libraries" / "partial.jar").write_bytes(b"lib")
                return True, {"win_args": win_rel}

            # 6b. 成功转换（全新目标目录）
            ok_target = tmp / "servers_root" / "created" / "PackServerA"
            r_init = packs.pack_init({
                "path": str(mp_path), "target_dir": str(ok_target), "name": "转换服A",
                "allow_loader_install": True, "java_path": JAVA21, "helper_mods": [],
                "_installer_hooks": {"download_installer": hook_dl_inst, "run_installer": hook_run_inst_ok},
            }, mgr)
            assert r_init["ok"] is True, r_init
            assert (ok_target / m1_name.replace("mods/", "") and (ok_target / "mods" / m1_name).read_bytes() == mod1_bytes)
            assert (ok_target / "mods" / m2_name).read_bytes() == mod2_bytes
            assert not (ok_target / "mods" / "clientonly.jar").exists(), "纯客户端模组被装进了服务端"
            assert (ok_target / "config" / "pack-common.toml").read_text(encoding="utf-8") == "mode = 'server'\n"
            assert (ok_target / "config" / "server-only.toml").exists(), "server-overrides 未应用"
            assert not (ok_target / "options.txt").exists(), "client-overrides 被误应用到服务端"
            assert not (ok_target / "eula.txt").exists(), "代签了包内的 eula.txt！"
            assert not (ok_target / "start-server.bat").exists(), "把 .bat 脚本写进了目标目录！"
            assert (ok_target / "libraries" / "net" / "neoforged" / "neoforge" / "21.1.192" / "win_args.txt").exists()
            assert hashlib.sha256(mp_path.read_bytes()).hexdigest() == src_sha_before, "源 .mrpack 被修改了"
            # 新实例已注册在隔离 instances.json 中
            insts_txt = (tmp / "app" / "instances.json").read_text(encoding="utf-8")
            assert "PackServerA" in insts_txt or "转换服A" in insts_txt

            # 6c. 模组下载哈希失败 -> 精确回滚，目标根目录已不存在（原本不存在）
            bad_idx = list(files_idx)
            bad_idx[0] = dict(bad_idx[0], hashes={"sha512": "f" * 128, "sha1": bad_idx[0]["hashes"]["sha1"]})
            mp_bad = tmp / "BadHashPack.mrpack"
            write_mrpack(mp_bad, bad_idx)
            rb_target = tmp / "should_be_rolled_back"
            r_rb = packs.pack_init({
                "path": str(mp_bad), "target_dir": str(rb_target), "name": "失败回滚测试",
                "allow_loader_install": True, "java_path": JAVA21, "helper_mods": [],
                "_installer_hooks": {"download_installer": hook_dl_inst, "run_installer": hook_run_inst_ok},
            }, mgr)
            assert r_rb["ok"] is False and r_rb.get("rolled_back") is True, r_rb
            assert not rb_target.exists(), f"回滚后目标目录仍存在: {list(rb_target.rglob('*')) if rb_target.exists() else ''}"
            assert "PackServerA" in (tmp / "app" / "instances.json").read_text(encoding="utf-8")

            # 6d. 预存在的空目录回滚后仍保留为空目录，且不清空未知文件
            pre_empty = tmp / "pre_existed_empty"
            pre_empty.mkdir()
            r_rb2 = packs.pack_init({
                "path": str(mp_bad), "target_dir": str(pre_empty), "name": "预存在空目录",
                "allow_loader_install": True, "java_path": JAVA21,
                "_installer_hooks": {"download_installer": hook_dl_inst, "run_installer": hook_run_inst_ok},
            }, mgr)
            assert r_rb2["ok"] is False and r_rb2.get("rolled_back") is True, r_rb2
            assert pre_empty.exists() and not any(pre_empty.iterdir()), f"预存在空目录回滚异常: {list(pre_empty.iterdir())}"

            # 6e. 非空目录拒绝覆盖，且目录内文件原样保留
            non_empty = tmp / "non_empty_target"
            non_empty.mkdir()
            sentinel = non_empty / "KEEP.txt"
            sentinel.write_text("KEEP", encoding="utf-8")
            r_ne = packs.pack_init({
                "path": str(mp_path), "target_dir": str(non_empty), "name": "非空",
                "allow_loader_install": True, "java_path": JAVA21,
            }, mgr)
            assert r_ne["ok"] is False and sentinel.read_text(encoding="utf-8") == "KEEP"

            # 6f. 官方安装器返回失败但已写部分文件 -> 部分文件也被精确回滚
            def hook_run_inst_fail(java_path, inst_path, target_dir, mc, lv):
                junk = Path(target_dir) / "junk_partial" / "x.bin"
                junk.parent.mkdir(parents=True, exist_ok=True)
                junk.write_bytes(b"junk")
                return False, {"error": "模拟安装器中途失败", "output_tail": "boom"}

            fail_inst_target = tmp / "fail_installer_dir"
            r_fi = packs.pack_init({
                "path": str(mp_path), "target_dir": str(fail_inst_target), "name": "安装器失败",
                "allow_loader_install": True, "java_path": JAVA21,
                "_installer_hooks": {"download_installer": hook_dl_inst, "run_installer": hook_run_inst_fail},
            }, mgr)
            assert r_fi["ok"] is False and r_fi.get("rolled_back") is True, r_fi
            assert not fail_inst_target.exists(), f"安装器失败残留文件: {list(fail_inst_target.rglob('*')) if fail_inst_target.exists() else ''}"

            # 6g. 可选辅助模组失败不毁掉基础转换
            orig_ihm = pack_convert._install_helper_mods
            pack_convert._install_helper_mods = lambda *a, **kw: [{"ok": False, "name": "Lithium", "slug": "lithium", "error": "模拟无精确构建"}]
            try:
                hp_target = tmp / "helper_warn_target"
                r_hp = packs.pack_init({
                    "path": str(mp_path), "target_dir": str(hp_target), "name": "辅助模组测试",
                    "allow_loader_install": True, "java_path": JAVA21, "helper_mods": ["lithium"],
                    "_installer_hooks": {"download_installer": hook_dl_inst, "run_installer": hook_run_inst_ok},
                }, mgr)
                assert r_hp["ok"] is True, r_hp
                assert any("辅助模组未安装" in w for w in r_hp["warnings"]), r_hp["warnings"]
            finally:
                pack_convert._install_helper_mods = orig_ihm

        # 6h. CurseForge manifest.json 仍识别为 client_modpack 且拒绝自动转换（不误建目录）
        cf_path = tmp / "CurseForgePack.zip"
        with zipfile.ZipFile(cf_path, "w") as z:
            z.writestr("manifest.json", json.dumps({"minecraft": {"version": "1.20.1", "modLoaders": [{"id": "forge-47.2.0"}]}, "files": []}))
            z.writestr("overrides/config/a.toml", "x=1")
        id_cf = packs.pack_identify({"path": str(cf_path)})
        assert id_cf["kind"] == "client_modpack" and id_cf["init_supported"] is False, (id_cf["kind"], id_cf["init_supported"])
        cf_target = tmp / "cf_should_not_exist"
        r_cf = packs.pack_init({"path": str(cf_path), "target_dir": str(cf_target), "name": "CF测试"}, mgr)
        assert r_cf["ok"] is False and not cf_target.exists()

        # 7. 地址识别包含 scope 字段
        addrs = mgr.addresses()
        assert isinstance(addrs, list) and all("scope" in a and "net_label" in a for a in addrs), addrs

        print("ALL FEATURE COMPLETION ISOLATION TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
