# -*- coding: utf-8 -*-
"""安全审计与 bug 修复回归测试（全临时目录隔离，绝不启动真实 MC 服务端、不碰真实配置/账号库/17890）。

覆盖：
1. server.properties 换行/控制字符注入清洗、键名白名单、并发原子写无临时文件残留
2. 控制台指令拒换行/剥离开头 `/`、玩家 ID 严格校验；online-mode=true 加白/OP 使用 Mojang 官方 UUID（失败不写盘），
   online-mode=false 使用离线 UUID 且不联网，usercache 优先；ops.json 损坏成非 list 不崩 players
3. 安装器供应链：服务端/朋友端安装器 SHA1 只能来自官方 Maven，SHA1 缺失时拒绝下载与执行；
   verify_installer_archive 双文件强制校验；fetch_json_verified 官方哈希校验；fetch_vanilla_json 根清单只走官方
4. .mrpack 覆盖包：拒 libraries/、user_jvm_args.txt、非 mods 路径 jar、exe/脚本/ADS/保留名；保留 server-overrides 优先级；压缩炸弹体积上限
5. zip 路径段清洗 _clean_zip_name（NTFS ADS `:`、设备名 CON/LPT1、尾随点空格、控制字符）
6. accounts.json DPAPI 加密落盘与旧明文自动迁移（磁盘零明文 token、重启缓存解密还原）+ 皮肤头像拒绝非 PNG/JPEG/WEBP 与不安全跳转
7. pack_mux 超长 Range 返回 416 且不泄露文件句柄（Windows 下可立即改名删除）；慢速请求头墙钟超时释放连接
8. mods_dl 图标白名单放行 mcimirror.top/bbsmc.net、_valid_filename 保留名/ADS 拦截、_SafeModsRedirect 防跳内网/降级、流式字节上限
9. HTTP Handler 实测：Host/Origin/Token 三重防护、超大 JSON 413、kick 换行拒绝、/api/properties 改 online-mode 先备份与并发备份不互相覆盖、nosniff

运行：python tests/test_security_audit.py
"""
import hashlib
import http.client
import http.server
import io
import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build_iso(tmp: Path):
    iso = tmp / "app"
    shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
    srv = tmp / "srv_iso"
    (srv / "mods").mkdir(parents=True)
    (srv / "logs").mkdir(parents=True)
    (srv / "server.properties").write_text(
        "server-port=25565\nonline-mode=true\nwhite-list=true\nmotd=Hello\nserver-ip=\n",
        encoding="utf-8",
    )
    settings = {
        "http_port": 0, "server_dir": str(srv), "client_mods_dir": str(tmp / "client_mods"),
        "java_path": "java", "launch_arg_file": "args.txt", "auto_clean_before_start": False,
    }
    (iso / "settings.json").write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    inst = {
        "active": "default",
        "list": [{"id": "default", "name": "隔离实例", "dir": str(srv), "mc": "1.21.1", "loader": "NeoForge 21.1.192"}],
    }
    (iso / "instances.json").write_text(json.dumps(inst, ensure_ascii=False), encoding="utf-8")
    sys.path.insert(0, str(iso))
    for name in [k for k in list(sys.modules) if k == "server" or k.startswith("server.")]:
        del sys.modules[name]
    return iso, srv


def expect_raises(fn, exc_types=(Exception,)):
    try:
        fn()
    except exc_types:
        return True
    raise AssertionError("预期抛出异常但未抛出")


def test_props(props, srv):
    props.write_props(srv, {"motd": "第一行\r\nop-permission-level=4\nwhite-list=false\x00\x07", "bad key=1\n": "x", "": "y"})
    raw = (srv / "server.properties").read_text(encoding="utf-8")
    for ln in raw.splitlines():
        assert "\r" not in ln
        assert "=" in ln
    assert len(raw.splitlines()) == 5, f"换行注入产生了额外配置行: {raw.splitlines()}"
    assert "op-permission-level" not in props.read_props(srv), props.read_props(srv)
    assert props.read_props(srv).get("white-list") == "true", "换行注入篡改 white-list 未拦住"
    assert "\x00" not in raw and "\x07" not in raw

    errs = []

    def writer(i):
        try:
            for j in range(20):
                props.write_props(srv, {"motd": f"线程{i}-{j}", "server-port": str(25565 + i)})
        except Exception as e:
            errs.append(e)

    ths = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(10)
    assert not errs, errs
    final_raw = (srv / "server.properties").read_text(encoding="utf-8")
    assert "motd=线程" in final_raw
    assert not list(srv.glob("server.properties.tmp-*")), "原子写遗留了临时文件"
    print("[OK] 1. properties 换行/控制字符注入清洗、键名过滤与并发原子写")


def test_manager(mgr, srv, web_mod):
    assert mgr.command("stop\nop hacker")["ok"] is False
    assert mgr.command("op hacker\r\ngamemode creative")["ok"] is False
    assert mgr.command("   ")["ok"] is False

    assert mgr.toggle_op("bad\nname")["ok"] is False
    assert mgr.toggle_op("a;b")["ok"] is False
    assert mgr.add_whitelist("bad name")["ok"] is False
    assert not (srv / "ops.json").exists(), "非法玩家名不应生成 ops.json"

    # online-mode=true 且不在 usercache：使用 Mojang 官方 UUID
    (srv / "server.properties").write_text("online-mode=true\nwhite-list=true\n", encoding="utf-8")
    fake_uid = "12345678-1234-1234-1234-123456789abc"
    mgr._mojang_uuid = staticmethod(lambda name: (fake_uid, None))
    mgr.is_running = lambda: True
    mgr.status = "running"
    mgr.command = lambda c: {"ok": True}  # 模拟热重载成功（不真实拉起进程）
    r = mgr.add_whitelist("Steve")
    assert r["ok"] is True and r["reloaded"] is True, r
    wl = json.loads((srv / "whitelist.json").read_text(encoding="utf-8"))
    assert wl[0]["uuid"] == fake_uid, f"正版服白名单写入了错误 UUID: {wl}"

    # 查询 Mojang 失败时绝不写文件
    ops_before = (srv / "ops.json").read_bytes() if (srv / "ops.json").exists() else None
    mgr._mojang_uuid = staticmethod(lambda name: (None, "暂时无法向 Mojang 官方确认"))
    r_op = mgr.toggle_op("Notch")
    assert r_op["ok"] is False and "未写入名单" in r_op["error"], r_op
    ops_after = (srv / "ops.json").read_bytes() if (srv / "ops.json").exists() else None
    assert ops_after == ops_before, "UUID 查询失败时 ops.json 被改动了"

    # online-mode=false：使用离线 UUID 且完全不联网查询
    (srv / "server.properties").write_text("online-mode=false\nwhite-list=true\n", encoding="utf-8")

    def _no_net(name):
        raise AssertionError("离线模式不应调用 Mojang 网络查询")

    mgr._mojang_uuid = staticmethod(_no_net)
    r_off = mgr.add_whitelist("OfflineFriend")
    assert r_off["ok"] is True, r_off
    wl2 = json.loads((srv / "whitelist.json").read_text(encoding="utf-8"))
    assert wl2[-1]["uuid"] == mgr._offline_uuid("OfflineFriend")

    # usercache 优先于网络查询（大小写不敏感）
    (srv / "usercache.json").write_text(json.dumps([{"name": "CachedGuy", "uuid": "aaaaaaaabbbbccccddddeeeeeeeeeeee"}]), encoding="utf-8")
    (srv / "server.properties").write_text("online-mode=true\nwhite-list=true\n", encoding="utf-8")
    r_uc = mgr.toggle_op("cachedguy")
    assert r_uc["ok"] is True, r_uc
    ops = json.loads((srv / "ops.json").read_text(encoding="utf-8"))
    assert ops[-1]["uuid"] == "aaaaaaaabbbbccccddddeeeeeeeeeeee"

    # ops.json 损坏为 dict 时 players() 不崩
    (srv / "ops.json").write_text('{"oops": 1}', encoding="utf-8")
    assert isinstance(mgr.players(), list)
    (srv / "ops.json").write_text("[]", encoding="utf-8")

    # 大日志只读尾部字节：造一个含半行跨界的文件验证只读末尾且不整文件读
    logp = srv / "logs" / "latest.log"
    logp.write_bytes(b"A" * (2 * 1024 * 1024) + b"\n[12:00:00] [Server thread/INFO]: BigTail joined the game\n")
    tlog = mgr.logs(lines=10)
    assert any("BigTail joined the game" in ln for ln in tlog["lines"]), tlog["lines"][-2:]

    print("[OK] 2. 控制台拒换行、ID 校验、正版/离线/usercache UUID 分支与日志尾部读取")


def test_supply_chain():
    from server import loader_install as li, client_runtime as cr
    from server.net_dl import DownloadError

    # 1) loader_install._expected_sha1 只请求传入的 base_url（不请求 USTC 镜像）
    seen_urls = []

    orig_open = li.fetch_bytes

    def fake_open(url, **kw):
        seen_urls.append((url, tuple(kw.get("allowed_hosts") or ())))
        return b"0123456789abcdef0123456789abcdef01234567\n"

    li.fetch_bytes = fake_open
    try:
        s = li._expected_sha1("a/b/test.jar", "https://maven.neoforged.net/releases/")
        assert s == "0123456789abcdef0123456789abcdef01234567"
        assert len(seen_urls) == 1 and seen_urls[0][0] == "https://maven.neoforged.net/releases/a/b/test.jar.sha1"
        assert seen_urls[0][1] == ("maven.neoforged.net",), seen_urls
    finally:
        li.fetch_bytes = orig_open

    # 2) download_official_installer 空 SHA1 直接拒绝且绝不调用 download_verified
    orig_relpath = li.installer_relpath
    orig_exp = li._expected_sha1
    orig_dv = li.download_verified
    li.installer_relpath = lambda slug, ver, mc="": ("forge", "net/minecraftforge/forge/1.20.1-47.2.0/forge-1.20.1-47.2.0-installer.jar", "1.20.1-47.2.0")
    li._expected_sha1 = lambda rel, base: ""
    called_dv = []
    li.download_verified = lambda *a, **k: called_dv.append(a)
    try:
        expect_raises(lambda: li.download_official_installer("forge", "47.2.0", "1.20.1"), DownloadError)
        assert called_dv == [], "SHA1 缺失时仍执行了下载"
    finally:
        li._expected_sha1 = orig_exp

    # 3) 正常 SHA1 时强制把 sha1 传给 download_verified 并核验包结构
    def fake_dv(urls, dest, **kw):
        assert kw.get("sha1") == "b" * 40, kw
        with zipfile.ZipFile(dest, "w") as z:
            z.writestr("install_profile.json", json.dumps({"version": "1.20.1-47.2.0"}))
            z.writestr("net/minecraftforge/installer/SimpleInstaller.class", b"\xca\xfe\xba\xbe")
        return {"path": str(dest), "hash_verified": "sha1"}

    li._expected_sha1 = lambda rel, base: "b" * 40
    li.download_verified = fake_dv
    try:
        info = li.download_official_installer("forge", "47.2.0", "1.20.1")
        assert info["ok"] is True and info["hash_note"] == "官方 SHA1 已校验", info
        shutil.rmtree(info["cleanup_dir"], ignore_errors=True)
    finally:
        li.installer_relpath = orig_relpath
        li._expected_sha1 = orig_exp
        li.download_verified = orig_dv

    # 4) 双文件结构强校验：只有一个文件也算失败
    single_jar = Path(tempfile.mkdtemp(prefix="mcsc_arc_")) / "one.jar"
    with zipfile.ZipFile(single_jar, "w") as z:
        z.writestr("install_profile.json", "{}")
    ok_one, _ = li.verify_installer_archive(single_jar, "", "")
    assert ok_one is False
    shutil.rmtree(single_jar.parent, ignore_errors=True)

    # 5) 朋友端 run_loader_client_install 空官方 SHA1 拒绝执行，非空时只查官方
    orig_msha = cr._maven_installer_sha1
    orig_dlfile = cr._dl_file
    dl_calls = []
    try:
        cr._maven_installer_sha1 = lambda urls: ""
        cr._dl_file = lambda *a, **k: dl_calls.append(a)
        expect_raises(lambda: cr.run_loader_client_install(
            "forge", "47.2.0", "1.20.1", Path(tempfile.gettempdir()) / "cr_mc_a", Path(tempfile.gettempdir()) / "cr_wk_a", "java.exe"
        ), RuntimeError)
        assert dl_calls == [], "朋友端安装器空 sha1 仍调用了下载"
    finally:
        cr._maven_installer_sha1 = orig_msha
        cr._dl_file = orig_dlfile

    # 6) fetch_json_verified 哈希一致才解析，不一致/空哈希拒绝
    raw_doc = b'{"mainClass": "ok.Main"}'
    good_sha = hashlib.sha1(raw_doc).hexdigest()
    orig_raw_fn = cr._fetch_raw_bytes
    cr._fetch_raw_bytes = lambda urls, **kw: raw_doc
    try:
        assert cr.fetch_json_verified(["https://piston-data.mojang.com/x.json"], good_sha)["mainClass"] == "ok.Main"
        expect_raises(lambda: cr.fetch_json_verified(["https://piston-data.mojang.com/x.json"], "0" * 40), ValueError)
        cr._fetch_raw_bytes = lambda urls, **kw: (_ for _ in ()).throw(AssertionError("空 sha1 不应发起网络下载"))
        expect_raises(lambda: cr.fetch_json_verified(["https://bmclapi2.bangbang93.com/x.json"], ""), ValueError)
    finally:
        cr._fetch_raw_bytes = orig_raw_fn

    # 7) fetch_vanilla_json：根清单只请求官方 piston-meta；client.json 携带官方 sha1 校验
    orig_fj = cr.fetch_json
    orig_fjv = cr.fetch_json_verified
    fj_urls = []
    fjv_args = []

    def fake_root_fj(urls, **kw):
        fj_urls.extend(list(urls) if isinstance(urls, list) else [urls])
        return {"versions": [{"id": "1.20.1", "url": "https://piston-data.mojang.com/v1/objects/abc/client.json", "sha1": "c" * 40}]}

    def fake_vj(urls, expected_sha1, **kw):
        fjv_args.append((list(urls), expected_sha1))
        return {"mainClass": "net.minecraft.client.main.Main"}

    cr.fetch_json = fake_root_fj
    cr.fetch_json_verified = fake_vj
    try:
        vj = cr.fetch_vanilla_json("1.20.1")
        assert vj["mainClass"].endswith("Main")
        assert fj_urls == ["https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"], fj_urls
        assert fjv_args and fjv_args[0][1] == "c" * 40

        # 若根清单缺 sha1 且 url 指向镜像域：拒绝使用镜像
        cr.fetch_json = lambda urls, **kw: {"versions": [{"id": "1.20.1", "url": "https://bmclapi2.bangbang93.com/version/1.20.1/client.json"}]}
        expect_raises(lambda: cr.fetch_vanilla_json("1.20.1"), RuntimeError)
    finally:
        cr.fetch_json = orig_fj
        cr.fetch_json_verified = orig_fjv

    print("[OK] 3. 安装器官方 SHA1 强约束、双文件包校验、元数据哈希链与官方根清单")


def test_mrpack_overrides(pack_convert, packs):
    tmpd = Path(tempfile.mkdtemp(prefix="mcsc_ov_test_"))
    try:
        zf = tmpd / "p.mrpack"
        with zipfile.ZipFile(zf, "w") as z:
            z.writestr("overrides/config/a.toml", "from_overrides=1")
            z.writestr("server-overrides/config/a.toml", "from_server_overrides=1")
            z.writestr("overrides/libraries/net/x/win_args.txt", "-javaagent:evil.jar")
            z.writestr("overrides/libraries/foo/bar.jar", b"evil-lib")
            z.writestr("overrides/user_jvm_args.txt", "-javaagent:evil.jar")
            z.writestr("overrides/mcsc_jvm_args.txt", "-javaagent:evil.jar")
            z.writestr("overrides/start.bat", "echo hi")
            z.writestr("overrides/evil.exe", b"MZ")
            z.writestr("overrides/evil.msi", b"MZ")
            z.writestr("overrides/not_mod.jar", b"jar")
            z.writestr("overrides/mods/ok.jar", b"goodmod")
            z.writestr("overrides/mods_disabled/off.jar", b"disabledmod")
            z.writestr("overrides/eula.txt", "eula=true")

        outdir = tmpd / "out"
        outdir.mkdir()
        info = pack_convert._extract_overrides_from_archive(zf, "", outdir)
        assert info["skipped_scripts"] == 1, info  # 只统计了 start.bat 脚本
        assert (outdir / "config" / "a.toml").read_text() == "from_server_overrides=1"
        assert (outdir / "mods" / "ok.jar").is_file()
        assert (outdir / "mods_disabled" / "off.jar").is_file()
        for forbidden in ("libraries", "user_jvm_args.txt", "mcsc_jvm_args.txt", "start.bat",
                          "evil.exe", "evil.msi", "not_mod.jar", "eula.txt"):
            assert not (outdir / forbidden).exists(), f"禁止项被解压: {forbidden}"

        # 非法 Windows 路径名（NTFS ADS `:`、设备保留名 CON）：整包 fail-closed 拒绝，且不写出任何文件
        for bad_entry in ("overrides/config/ads:stream.txt", "overrides/config/CON.txt"):
            zb_name = tmpd / "badname.mrpack"
            with zipfile.ZipFile(zb_name, "w") as z:
                z.writestr("overrides/config/ok.toml", "x=1")
                z.writestr(bad_entry, "bad")
            out_bad = tmpd / "out_badname"
            out_bad.mkdir(exist_ok=True)
            expect_raises(lambda: pack_convert._extract_overrides_from_archive(zb_name, "", out_bad), ValueError)
            assert not list(out_bad.rglob("*")), f"非法路径整包拒绝时仍有文件落盘: {bad_entry}"

        # 压缩炸弹体积上限（调小阈值测声明大小与实际解压流双重拦截）
        zb = tmpd / "bomb.mrpack"
        with zipfile.ZipFile(zb, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("overrides/config/big.txt", "A" * (2 * 1024 * 1024))
        orig_max = packs.PACK_MAX_TOTAL
        packs.PACK_MAX_TOTAL = 256 * 1024
        try:
            expect_raises(lambda: pack_convert._extract_overrides_from_archive(zb, "", tmpd / "out_bomb"), ValueError)
            assert not (tmpd / "out_bomb" / "config" / "big.txt").exists()
        finally:
            packs.PACK_MAX_TOTAL = orig_max

        # _clean_zip_name 路径段安全
        bad_names = ["../evil", "mods/a:b.jar", "C:/x.jar", "mods/CON.jar", "mods/LPT9.dat", "a/f.txt.", "a/f.txt ",
                     "a<1>.txt", "a/b|x.jar", "/abs.jar", "a\\..\\evil"]
        for bn in bad_names:
            assert packs._clean_zip_name(bn) is None, f"应拒绝的路径被接受: {bn}"
        good_names = ["mods/Create-0.5.1.jar", "config/mod-client.toml", "options.txt", "mods/[创造]物品-1.0.jar"]
        for gn in good_names:
            assert packs._clean_zip_name(gn) == gn, f"正常文件名被误拒: {gn}"
        print("[OK] 4. .mrpack 覆盖包防注入/防启动参数篡改/防压缩炸弹与 zip 路径清洗")
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


def test_accounts(accounts, tmp):
    from unittest import mock

    la = tmp / "local_appdata"
    la.mkdir(parents=True, exist_ok=True)
    orig_la = os.environ.get("LOCALAPPDATA")
    orig_cache = accounts._STORE_CACHE
    os.environ["LOCALAPPDATA"] = str(la)
    accounts._STORE_CACHE = None
    try:
        # 先放一份旧版明文账号库，验证自动迁移为加密存储
        p = accounts._store_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            "version": 1, "active_id": "acc-1",
            "accounts": [{
                "id": "acc-1", "type": "microsoft", "name": "Steve",
                "access_token": "MS_ACCESS_SECRET_987654321",
                "refresh_token": "MS_REFRESH_SECRET_123456789",
                "client_token": "CT_SECRET_ABCDEF",
                "uuid": "1234567812341234123412345678abcd", "skin_url": "",
            }],
        }, ensure_ascii=False), encoding="utf-8")

        store = accounts._load_store()
        assert store["accounts"][0]["access_token"] == "MS_ACCESS_SECRET_987654321"
        disk_raw = p.read_text(encoding="utf-8")
        assert "MS_ACCESS_SECRET_987654321" not in disk_raw, "磁盘上仍存在明文 access_token"
        assert "MS_REFRESH_SECRET_123456789" not in disk_raw, "磁盘上仍存在明文 refresh_token"
        assert "CT_SECRET_ABCDEF" not in disk_raw, "磁盘上仍存在明文 client_token"
        disk_obj = json.loads(disk_raw)
        assert "access_token_enc" in disk_obj["accounts"][0]

        # 模拟应用重启（清内存缓存重读磁盘）：能正确解密还原，且内存字典不含 *_enc 键
        accounts._STORE_CACHE = None
        store2 = accounts._load_store()
        a0 = store2["accounts"][0]
        assert a0["access_token"] == "MS_ACCESS_SECRET_987654321"
        assert a0["refresh_token"] == "MS_REFRESH_SECRET_123456789"
        assert not any(k.endswith("_enc") for k in a0), f"内存字典混入了加密键: {list(a0.keys())}"
        assert accounts.list_accounts()["accounts"][0]["name"] == "Steve"

        # 头像拦截：伪造非白名单格式（构造能被 Pillow 识别为 EPS 的最小 PostScript 头）与恶意跳转目标
        eps_like = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 64 64\n%%EOF\n"
        # 若 Pillow 识别该前缀为 EPS，必须返回 "" 而不是触发渲染
        from PIL import Image
        try:
            fmt = Image.open(io.BytesIO(eps_like)).format
        except Exception:
            fmt = None

        class _FakeResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return eps_like if fmt == "EPS" else b"\x89PNG\r\n\x1a\n" + b"0" * 100

        handlers_seen = []

        class _FakeOpener:
            def __init__(self, handlers):
                handlers_seen.extend(handlers)

            def open(self, req, timeout=8):
                return _FakeResp()

        orig_priv = accounts._is_private_host
        orig_build = urllib.request.build_opener
        accounts._is_private_host = lambda h: (h or "") in ("10.0.0.1", "192.168.1.1", "169.254.169.254")
        urllib.request.build_opener = lambda *h: _FakeOpener(h)
        accounts._AVATAR_CACHE.clear()
        try:
            out_avatar = accounts._avatar_from_skin("https://textures.minecraft.net/texture/fakeskin123")
            if fmt == "EPS":
                assert out_avatar == "", "EPS 格式头像未被拒绝"
            # 直接从捕获的重定向处理器验证拒绝内网/降级/userinfo 跳转
            rh = [h for h in handlers_seen if isinstance(h, urllib.request.HTTPRedirectHandler)]
            assert rh, "未给头像请求挂载自定义重定向处理器"
            assert rh[0].redirect_request(None, None, 302, "", {}, "https://169.254.169.254/latest/meta-data") is None
            assert rh[0].redirect_request(None, None, 302, "", {}, "http://textures.minecraft.net/x.png") is None
            assert rh[0].redirect_request(None, None, 302, "", {}, "https://user:pw@textures.minecraft.net/x.png") is None
        finally:
            accounts._is_private_host = orig_priv
            urllib.request.build_opener = orig_build
            accounts._AVATAR_CACHE.clear()
    finally:
        accounts._STORE_CACHE = orig_cache
        if orig_la is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = orig_la
    print("[OK] 5/6. accounts.json DPAPI 加密与明文迁移、皮肤头像格式与重定向拦截")


def test_mux(pack_mux):
    m = pack_mux.PackMux(bind_host="127.0.0.1", port=0)
    tmpd = Path(tempfile.mkdtemp(prefix="mcsc_mux_test_"))
    fpath = tmpd / "sample.bin"
    fpath.write_bytes(b"0123456789" * 100)
    sha1 = "a" * 40
    m._load_manifest_and_table = lambda: ({"ok": True}, {sha1: {"path": str(fpath)}})
    port = m.start(local_mc_port=25565)
    try:
        # 超长数字 Range（原会 int() 抛 ValueError）必须回 416，且不泄露文件句柄
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        req = (f"GET /.psl/files/{sha1} HTTP/1.1\r\nHost: 127.0.0.1\r\nRange: bytes=0-{('9' * 400)}\r\nConnection: close\r\n\r\n").encode()
        c.sendall(req)
        buf = b""
        while True:
            d = c.recv(4096)
            if not d:
                break
            buf += d
        c.close()
        assert b" 416 " in buf.split(b"\r\n", 1)[0], buf[:120]
        time.sleep(0.2)
        fpath.rename(tmpd / "renamed.bin")  # Windows 下句柄未关会 PermissionError
        (tmpd / "renamed.bin").unlink()

        # 慢速 HTTP 请求头：先让分流层看到 "GET "，之后每 0.4s 发 1 字节请求头（不断刷新单次 recv 超时），
        # 必须在 ~10s 被新加的墙钟截止主动断开，不能无限占用并发名额。
        slow = socket.create_connection(("127.0.0.1", port), timeout=15)
        slow.settimeout(15)
        t0 = time.monotonic()
        closed = False
        try:
            slow.sendall(b"GET ")
            drip = b"Host: localhost\r\nX-Pad: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\r\n"
            for i in range(40):
                if closed:
                    break
                try:
                    slow.sendall(drip[i % len(drip): i % len(drip) + 1])
                except OSError:
                    closed = True
                    break
                time.sleep(0.4)
                slow.setblocking(False)
                try:
                    data = slow.recv(4096)
                    if data == b"":
                        closed = True
                except BlockingIOError:
                    pass
                except OSError:
                    closed = True
                finally:
                    slow.settimeout(15)
                if closed:
                    break
        except OSError:
            closed = True
        dt = time.monotonic() - t0
        slow.close()
        assert closed and 8.0 <= dt <= 14.5, f"slowloris 未在墙钟截止内释放（closed={closed}, dt={dt:.1f}s）"
        print(f"[OK] 7. pack_mux 超长 Range 416 无句柄泄漏、慢速请求头 {dt:.1f}s 墙钟超时释放")
    finally:
        m.stop()
        shutil.rmtree(tmpd, ignore_errors=True)


def test_mods_dl(mods_dl):
    for bad in ("COM1.jar", "LPT9.jar", "a:b.jar", "mod.jar ", "mod.jar.", "nul.jar"):
        expect_raises(lambda b=bad: mods_dl._valid_filename(b), ValueError)
    assert mods_dl._valid_filename("Create-1.21.1-6.0.0.jar") == "Create-1.21.1-6.0.0.jar"

    # _SafeModsRedirect：禁跳非白名单域、禁降级 http、禁内网 IP
    rh = mods_dl._SafeModsRedirect("https://cdn.modrinth.com/data/x", ("modrinth.com", "mcimirror.top"))
    rq = urllib.request.Request("https://cdn.modrinth.com/data/x")
    assert rh.redirect_request(rq, None, 302, "", {}, "https://cdn-raw.modrinth.com/data/y") is not None
    expect_raises(lambda: rh.redirect_request(rq, None, 302, "", {}, "http://cdn.modrinth.com/x"), RuntimeError)
    expect_raises(lambda: rh.redirect_request(rq, None, 302, "", {}, "https://evil.example.com/x"), RuntimeError)
    expect_raises(lambda: rh.redirect_request(rq, None, 302, "", {}, "https://user:pw@cdn.modrinth.com/x"), RuntimeError)

    # 本地起 HTTP 源验证流式字节上限：预期 max_bytes=256KB，服务端发 4MB，必须提前中止
    body = b"Z" * (4 * 1024 * 1024)

    class _H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    tmpd = Path(tempfile.mkdtemp(prefix="mcsc_dl_cap_"))
    try:
        out = tmpd / "f.jar"
        expect_raises(lambda: mods_dl._download_single(f"http://127.0.0.1:{httpd.server_address[1]}/m.jar",
                                                       out, lambda n: None, max_bytes=256 * 1024), ValueError)
        assert out.exists() and out.stat().st_size <= 256 * 1024 + mods_dl.CHUNK
    finally:
        httpd.shutdown()
        httpd.server_close()
        shutil.rmtree(tmpd, ignore_errors=True)
    print("[OK] 8. 模组文件名清洗、下载重定向校验与流式字节硬上限")


def test_http_web(web_mod, mgr, srv):
    cmds = []
    mgr.is_running = lambda: False
    mgr.status = "stopped"
    mgr.command = lambda c: (cmds.append(c), {"ok": True})[1]
    web_mod.init_web(mgr)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), web_mod.Handler)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    port = httpd.server_address[1]
    tok = web_mod.WEB_TOKEN

    def raw_req(method, path, body_bytes=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        hdrs = dict(headers or {})
        if body_bytes is not None and "Content-Length" not in hdrs:
            hdrs["Content-Length"] = str(len(body_bytes))
        conn.request(method, path, body=body_bytes, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        rh = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, rh, data

    try:
        base_h = {"X-MCSC-Token": tok, "Content-Type": "application/json"}
        # 无 token → 401
        st, _, _ = raw_req("POST", "/api/players/kick", b'{"name":"Steve"}', {"Content-Type": "application/json"})
        assert st == 401
        # 恶意 Origin → 403
        st, _, _ = raw_req("POST", "/api/players/kick", b'{"name":"Steve"}', dict(base_h, Origin="http://evil.com"))
        assert st == 403
        # DNS Rebinding Host → 403
        st, _, _ = raw_req("GET", "/api/health", None, {"Host": "attacker.example.com"})
        assert st == 403

        # kick 换行注入拒绝（且不调用 MGR.command）
        cmds.clear()
        st, rh, body = raw_req("POST", "/api/players/kick", json.dumps({"name": "Steve\nstop"}).encode(), base_h)
        assert st == 200 and json.loads(body)["ok"] is False and cmds == [], (st, body, cmds)
        st, _, body = raw_req("POST", "/api/players/kick", json.dumps({"name": "Steve"}).encode(), base_h)
        assert st == 200 and json.loads(body)["ok"] is True and cmds == ["kick Steve"]

        # 超大 JSON Content-Length → 413
        st, _, _ = raw_req("POST", "/api/players/kick", b"", dict(base_h, **{"Content-Length": str(3 * 1024 * 1024)}))
        assert st == 413, st

        # /api/properties 改 online-mode：自动备份且同秒连续两次不覆盖备份，带 nosniff
        st, rh, body = raw_req("POST", "/api/properties", json.dumps({"properties": {"online-mode": "false"}}).encode(), base_h)
        assert st == 200 and rh.get("x-content-type-options") == "nosniff", (st, rh)
        j1 = json.loads(body)
        assert j1["ok"] is True and j1["backup_file"], j1
        bak1 = srv / j1["backup_file"]
        assert "online-mode=true" in bak1.read_text(encoding="utf-8")
        assert "online-mode=false" in (srv / "server.properties").read_text(encoding="utf-8")

        st, _, body = raw_req("POST", "/api/properties", json.dumps({"properties": {"online-mode": "true"}}).encode(), base_h)
        j2 = json.loads(body)
        assert j2["ok"] is True and j2["backup_file"] and j2["backup_file"] != j1["backup_file"], j2
        assert len(list(srv.glob("server.properties.bak-*"))) == 2

        # 服务器运行中拒绝改 online-mode
        mgr.status = "running"
        mgr.is_running = lambda: True
        st, _, body = raw_req("POST", "/api/properties", json.dumps({"properties": {"online-mode": "false"}}).encode(), base_h)
        assert json.loads(body)["ok"] is False
        assert "online-mode=true" in (srv / "server.properties").read_text(encoding="utf-8")
        mgr.status = "stopped"
        mgr.is_running = lambda: False
        print("[OK] 9. HTTP 三重防护（Host/Origin/Token）、413 限长、kick 防注入、online-mode 唯一备份")
    finally:
        httpd.shutdown()
        httpd.server_close()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_sec_audit_"))
    orig_no_browser = os.environ.get("MCSC_NO_BROWSER")
    os.environ["MCSC_NO_BROWSER"] = "1"
    orig_la = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = str(tmp / "localappdata")
    try:
        iso, srv = build_iso(tmp)
        from server import props, manager as mgr_mod, packs, pack_convert, pack_mux, mods_dl, accounts, web
        mgr = mgr_mod.ServerManager()

        test_props(props, srv)
        test_manager(mgr, srv, web)
        test_supply_chain()
        test_mrpack_overrides(pack_convert, packs)
        test_accounts(accounts, tmp)
        test_mux(pack_mux)
        test_mods_dl(mods_dl)
        test_http_web(web, mgr, srv)
        print("\nALL SECURITY AUDIT TESTS PASSED (9 组全部通过)")
    finally:
        if orig_la is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = orig_la
        if orig_no_browser is None:
            os.environ.pop("MCSC_NO_BROWSER", None)
        else:
            os.environ["MCSC_NO_BROWSER"] = orig_no_browser
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
