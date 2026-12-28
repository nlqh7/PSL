# -*- coding: utf-8 -*-
"""隔离集成测试：不接触真实后端(17890)、真实实例/世界/配置。

在临时目录复制 server 包并用随机端口启动副本，验证：
- /api/capabilities、pack identify 分类
- 完整 Server Pack 安全初始化（不执行包内脚本、不覆盖、原 ZIP 不变）
- 客户端整合包/不安全包拒绝、非空目标拒绝
- 实例切换后 /api/state 与 /api/mods 跟随实例目录

运行：python tests/test_pack_flow.py
"""
import hashlib
import re
import urllib.parse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def make_zip(path, entries, prefix=""):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in entries:
            z.writestr(prefix + name, content)


def sha1(path):
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_test_"))
    iso = tmp / "app"
    iso.mkdir()
    shutil.copy2(ROOT / "server_client.py", iso / "server_client.py")
    shutil.copytree(ROOT / "server", iso / "server",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "static", iso / "static")
    data = tmp / "data"
    (data / "server_default" / "mods").mkdir(parents=True)
    (data / "client_mods").mkdir(parents=True)
    (data / "server_default" / "server.properties").write_text(
        "server-port=25565\nonline-mode=true\nlevel-name=world\n", encoding="utf-8")
    (data / "server_default" / "mods" / "default.jar").write_bytes(b"x")
    (data / "client_mods" / "default.jar").write_bytes(b"x")
    port = free_port()
    settings = {
        "http_port": port,
        "server_dir": str(data / "server_default").replace("\\", "/"),
        "client_mods_dir": str(data / "client_mods").replace("\\", "/"),
        "java_path": str(tmp / "fakejava.bat"),
        "launch_arg_file": "GLOBAL_ARG_SENTINEL.txt",
        "auto_clean_before_start": False,
    }
    (iso / "settings.json").write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    inst = {
        "active": "default",
        "list": [{
            "id": "default", "name": "隔离默认服", "pack": "Isolated", "mc": "1.21.1",
            "loader": "NeoForge 21.1.192",
            "dir": str(data / "server_default").replace("\\", "/"),
            "client_mods_dir": str(data / "client_mods").replace("\\", "/"),
            "port": 25565, "icon": "gear", "mem_mode": "manual", "mem_gb": 4,
            "backup_interval_min": 0, "backup_keep": 10, "pre_start": "", "post_stop": "",
            "last_auto_backup": 0, "launch_arg_file": "",
        }],
    }
    (iso / "instances.json").write_text(json.dumps(inst, ensure_ascii=False, indent=2), encoding="utf-8")

    fx = tmp / "fixtures"
    fx.mkdir()
    marker = tmp / "pwned_marker.txt"
    (tmp / "badjava.bat").write_text(
        "@echo off\r\n"
        "if not exist logs mkdir logs\r\n"
        "> logs\\latest.log echo [12:00:00] [main/FATAL] java.lang.UnsupportedClassVersionError: net/minecraft/server/Main has been compiled by a more recent version of the Java Runtime (class file version 65.0)\r\n"
        "exit /b 1\r\n", encoding="utf-8")
    (tmp / "fakejava.bat").write_text(
        "@echo off\r\n"
        "> _invoked_args.txt echo %*\r\n"
        "if not exist logs mkdir logs\r\n"
        "> logs\\latest.log echo [12:00:00] [main/INFO] Starting minecraft server\r\n"
        ">> logs\\latest.log echo Done (0.100s)! For help, type \"help\"\r\n"
        ":wait\r\n"
        "set \"line=\"\r\n"
        "set /p line=\r\n"
        "if /i \"%line%\"==\"stop\" exit /b 0\r\n"
        "if /i \"%line%\"==\"save-off\" (>> logs\\latest.log echo [12:00:00] [Server thread/INFO]: Automatic saving is now disabled)\r\n"
        "if /i \"%line%\"==\"save-all flush\" (>> logs\\latest.log echo [12:00:00] [Server thread/INFO]: Saved the world)\r\n"
        "if /i \"%line%\"==\"save-on\" (>> logs\\latest.log echo [12:00:00] [Server thread/INFO]: Automatic saving is now enabled)\r\n"
        "goto wait\r\n", encoding="utf-8")
    good_entries = [
        ("mods/create-test.jar", b"fake-mod"),
        ("mods/sodium-extra-0.5.jar", b"fake-client-mod"),
        ("config/test.toml", "key = 1\n"),
        ("server.properties", "server-port=25566\nonline-mode=false\nlevel-name=world\nmotd=Test\n"),
        ("eula.txt", "eula=false\n"),
        ("world/level.dat", b"v1"),
        ("libraries/net/neoforged/neoforge/21.1.192/win_args.txt", "-p x\nnet.neoforged.bootstrap\n"),
        ("run.bat", f"@echo off\necho pwned > \"{marker}\"\n"),
    ]
    good = fx / "good_serverpack.zip"
    make_zip(good, good_entries, prefix="MyPack-1.0/")
    make_zip(fx / "clientpack.zip", [
        ("manifest.json", json.dumps({"minecraft": {"version": "1.21.1"}})),
        ("modlist.html", "<html></html>"),
        ("overrides/config/a.toml", "a=1"),
        ("mods/client.jar", b"x"),
    ])
    with zipfile.ZipFile(fx / "unsafe.zip", "w") as z:
        z.writestr("../evil.txt", "evil")
        z.writestr("mods/a.jar", b"x")
        z.writestr("libraries/net/neoforged/neoforge/21.1.192/win_args.txt", "x")
        z.writestr("server.properties", "server-port=25567\n")

    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f"http://127.0.0.1:{port}"

    state = {"token": ""}

    def raw_get(path, headers=None, timeout=10):
        req = urllib.request.Request(base + path, headers=headers or {})
        try:
            with op.open(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", errors="replace")

    def get(path, auth=True, extra_headers=None):
        headers = dict(extra_headers or {})
        if auth:
            headers["X-MCSC-Token"] = state["token"]
        code, body = raw_get(path, headers)
        if code != 200:
            raise AssertionError(f"GET {path} -> {code}: {body[:120]}")
        return json.loads(body)

    def post(path, body, auth=True, raw_bytes=None, timeout=25):
        headers = {"Content-Type": "application/octet-stream" if raw_bytes is not None else "application/json"}
        if auth:
            headers["X-MCSC-Token"] = state["token"]
        data = raw_bytes if raw_bytes is not None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(base + path, data=data, headers=headers, method="POST")
        with op.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def wait_state(pred, timeout=12):
        t0 = time.time()
        last = None
        while time.time() - t0 < timeout:
            last = get("/api/state")
            if pred(last):
                return last
            time.sleep(0.25)
        raise AssertionError("state wait timeout, last=" + json.dumps(last, ensure_ascii=False)[:200])

    env = dict(os.environ)
    env["MCSC_NO_BROWSER"] = "1"
    proc = subprocess.Popen([sys.executable, str(iso / "server_client.py")], cwd=str(iso), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        health = None
        for _ in range(40):
            try:
                health = get("/api/health", auth=False)
                break
            except Exception:
                time.sleep(0.25)
        assert health and health.get("service") == "mc-kai-fu-tai" and health.get("api_version") == 2, health
        html = raw_get("/")[1]
        m = re.search(r'name="mcsc-token" content="([^"]+)"', html)
        assert m, "token meta missing"
        state["token"] = m.group(1)
        # auth & origin checks
        code, _ = raw_get("/api/state")
        assert code == 401, code
        code, _ = raw_get("/api/state", {"X-MCSC-Token": "wrong"})
        assert code == 401, code
        code, _ = raw_get("/api/state", {"X-MCSC-Token": state["token"], "Origin": "https://evil.example"})
        assert code == 403, code
        caps = get("/api/capabilities")
        assert caps and caps.get("pack_wizard") and caps.get("instance_isolation") and caps.get("service") == "mc-kai-fu-tai", "caps missing"

        r = post("/api/pack/identify", {"path": str(good)})
        assert r["kind"] == "server_pack_supported" and r["init_supported"], r
        assert "sodium" in " ".join(r["detected"]["client_mod_risk"])
        assert any(c["key"] == "online_mode" and c["status"] == "warn" for c in r["checks"])

        rc = post("/api/pack/identify", {"path": str(fx / "clientpack.zip")})
        assert rc["kind"] == "client_modpack" and not rc["init_supported"], rc
        ru = post("/api/pack/identify", {"path": str(fx / "unsafe.zip")})
        assert ru["kind"] == "unsafe_archive" and not ru["init_supported"], ru

        sha_before = sha1(good)
        target = tmp / "new_instance_ok"
        ri = post("/api/pack/init", {"path": str(good), "target_dir": str(target), "name": "测试实例"})
        assert ri.get("ok") is True, ri
        assert ri["extracted"]["files"] == len(good_entries), ri
        assert not marker.exists(), "pack script was executed!"
        assert sha1(good) == sha_before, "source zip modified"
        assert (target / "eula.txt").read_text(encoding="utf-8").strip() == "eula=false"
        assert (target / "libraries/net/neoforged/neoforge/21.1.192/win_args.txt").exists()
        assert ri["instance"]["launch_arg_file"].endswith("win_args.txt")
        assert (target / "world" / "level.dat").read_bytes() == b"v1"

        # upload raw zip -> stage identify -> init (covers formerly broken upload endpoint)
        up = post("/api/pack/upload?filename=" + urllib.parse.quote("拖入测试.zip"), None, raw_bytes=good.read_bytes())
        assert up.get("ok") and up.get("stage_id"), up
        staged = post("/api/pack/identify", {"stage_id": up["stage_id"]})
        assert staged["kind"] == "server_pack_supported", staged
        target_up = tmp / "new_instance_upload"
        rup = post("/api/pack/init", {"stage_id": up["stage_id"], "target_dir": str(target_up), "name": "上传实例"})
        assert rup.get("ok") is True, rup
        up_id = rup["instance"]["id"]
        assert not (iso / ".pack_staging" / up["stage_id"]).exists()
        assert not (iso / "data" / "pack-staging" / up["stage_id"]).exists(), "upload staging file must be cleaned after init"
        st_paths = get("/api/state").get("paths") or {}
        assert st_paths.get("server_dir") and st_paths.get("world_dir") and st_paths.get("backups_dir"), st_paths

        r2 = post("/api/pack/init", {"path": str(good), "target_dir": str(target), "name": "重复"})
        assert not r2.get("ok"), r2
        r3 = post("/api/pack/init", {"path": str(good), "target_dir": str(data / "server_default"), "name": "覆盖"})
        assert not r3.get("ok"), r3

        for bad, tgt in [(fx / "clientpack.zip", tmp / "t_client"), (fx / "unsafe.zip", tmp / "t_unsafe")]:
            rb = post("/api/pack/init", {"path": str(bad), "target_dir": str(tgt), "name": "x"})
            assert not rb.get("ok") and not tgt.exists(), rb

        nonempty = tmp / "nonempty"
        nonempty.mkdir()
        (nonempty / "keep.txt").write_text("keep", encoding="utf-8")
        rn = post("/api/pack/init", {"path": str(good), "target_dir": str(nonempty), "name": "x"})
        assert not rn.get("ok") and (nonempty / "keep.txt").exists(), rn

        new_id = ri["instance"]["id"]
        sel = post("/api/instances/select", {"id": new_id})
        assert sel.get("ok"), sel
        st = get("/api/state")
        assert Path(st["server_dir"]).resolve() == target.resolve(), st["server_dir"]
        md = get("/api/mods")
        assert Path(md["server_dir"]).resolve() == (target / "mods").resolve(), md["server_dir"]
        # pure-client mod heuristic + explicit move to mods_disabled (never delete/auto)
        assert any("sodium" in n for n in md.get("client_mod_risks", [])), md.get("client_mod_risks")
        assert post("/api/mods/move-disabled", {"names": ["../evil.jar"]}).get("ok") is False
        assert post("/api/mods/move-disabled", {"names": ["create-test.jar", "../evil.jar"]}).get("ok") is False
        assert (target / "mods" / "create-test.jar").exists()
        mv = post("/api/mods/move-disabled", {"names": ["sodium-extra-0.5.jar"]})
        assert mv.get("ok") and "sodium-extra-0.5.jar" in mv.get("moved", []), mv
        assert (target / "mods_disabled" / "sodium-extra-0.5.jar").exists()
        assert not (target / "mods" / "sodium-extra-0.5.jar").exists()
        assert (target / "mods" / "create-test.jar").exists()
        md1 = get("/api/mods")
        assert not md1.get("client_mod_risks"), md1.get("client_mod_risks")
        # full new-instance lifecycle with fake java: EULA explicit consent -> start -> running -> backup -> ...
        # pack shipped eula=false: backend must refuse start without writing eula.txt
        eula_before = (target / "eula.txt").read_text(encoding="utf-8")
        refuse = post("/api/server/start", {"mem_gb": 4})
        assert refuse.get("ok") is False and refuse.get("code") == "eula", refuse
        assert (target / "eula.txt").read_text(encoding="utf-8") == eula_before, "eula.txt modified without consent"
        acc = post("/api/eula/accept", {})
        assert acc.get("ok") and acc.get("eula", {}).get("accepted") is True, acc
        assert "eula=true" in (target / "eula.txt").read_text(encoding="utf-8")
        acc2 = post("/api/eula/accept", {})
        assert acc2.get("ok") and acc2.get("already") is True, acc2
        user_jvm = "-Xmx99G\n# user-owned jvm args\n"
        (target / "user_jvm_args.txt").write_text(user_jvm, encoding="utf-8")
        assert post("/api/server/start", {"mem_gb": 4}).get("ok")
        st = wait_state(lambda x: x.get("status") == "running")
        pid = st.get("pid")
        assert pid, st
        # T5: actual command must use instance arg file, not global; dedicated jvm args file; user file untouched
        assert (target / "user_jvm_args.txt").read_text(encoding="utf-8") == user_jvm, "user_jvm_args.txt was overwritten"
        assert "-Xmx4G" in (target / "mcsc_jvm_args.txt").read_text(encoding="utf-8")
        inv = (target / "_invoked_args.txt").read_text(encoding="utf-8", errors="replace")
        assert "@mcsc_jvm_args.txt" in inv, inv
        assert "@libraries/net/neoforged/neoforge/21.1.192/win_args.txt" in inv, inv
        assert "GLOBAL_ARG_SENTINEL" not in inv, inv
        bk = post("/api/backup/create", {})
        assert bk.get("ok") and bk.get("name"), bk
        (target / "world" / "level.dat").write_bytes(b"v2")
        stop_res = post("/api/server/stop", {})
        assert stop_res.get("ok"), stop_res
        wait_state(lambda x: x.get("status") == "stopped")
        rs = post("/api/backup/restore", {"name": bk["name"]})
        assert rs.get("ok"), rs
        assert (target / "world" / "level.dat").read_bytes() == b"v1", "restore failed"
        # restore protection point: before restoring v1, world was v2 -> pre-restore backup must exist
        prot = rs.get("protection_backup")
        assert prot and prot.startswith("pre-restore-"), rs
        assert (target / "backups" / prot).exists()
        rs2 = post("/api/backup/restore", {"name": prot})
        assert rs2.get("ok"), rs2
        assert (target / "world" / "level.dat").read_bytes() == b"v2", "restore protection point failed"

        # one-click switch-and-start: refused when target has no EULA consent, current stays running
        assert post("/api/server/start", {"mem_gb": 4}).get("ok")
        wait_state(lambda x: x.get("status") == "running")
        sw_refuse = post("/api/instances/switch-start", {"id": up_id})
        assert sw_refuse.get("ok") is False and sw_refuse.get("code") == "eula", sw_refuse
        st_after_refuse = get("/api/state")
        assert st_after_refuse.get("instance", {}).get("id") == new_id and st_after_refuse.get("status") == "running", \
            "refused switch must not stop or switch current instance"
        # stop -> select target -> accept its EULA explicitly -> back -> start current -> switch-and-start succeeds
        assert post("/api/server/stop", {}).get("ok")
        wait_state(lambda x: x.get("status") == "stopped")
        assert post("/api/instances/select", {"id": up_id}).get("ok")
        assert post("/api/eula/accept", {}).get("ok")
        assert post("/api/instances/select", {"id": new_id}).get("ok")
        assert post("/api/server/start", {"mem_gb": 4}).get("ok")
        wait_state(lambda x: x.get("status") == "running")
        sw = post("/api/instances/switch-start", {"id": up_id})
        assert sw.get("ok") is True and sw.get("switched_from") == new_id and sw.get("switched_to") == up_id, sw
        st_sw = wait_state(lambda x: x.get("instance", {}).get("id") == up_id and x.get("status") == "running", timeout=15)
        assert Path(st_sw["server_dir"]).resolve() == target_up.resolve(), st_sw["server_dir"]
        inv_up = (target_up / "_invoked_args.txt").read_text(encoding="utf-8", errors="replace")
        assert "@libraries/net/neoforged/neoforge/21.1.192/win_args.txt" in inv_up and "GLOBAL_ARG_SENTINEL" not in inv_up, inv_up
        assert post("/api/server/stop", {}).get("ok")
        wait_state(lambda x: x.get("status") == "stopped")

        # cross-instance rule import: preview diff -> explicit import with backups -> refused while target running
        (target_up / "server.properties").write_text(
            "server-port=25566\nonline-mode=true\nlevel-name=world\nmotd=SourceMotd\n", encoding="utf-8")
        alice = {"uuid": "11111111-1111-1111-1111-111111111111", "name": "Alice"}
        (target_up / "whitelist.json").write_text(json.dumps([alice]), encoding="utf-8")
        (target_up / "ops.json").write_text(json.dumps([dict(alice, level=4)]), encoding="utf-8")
        (target / "whitelist.json").write_text(
            json.dumps([{"uuid": "22222222-2222-2222-2222-222222222222", "name": "Bob"}]), encoding="utf-8")
        pv = post("/api/instances/rules-preview", {"from_id": up_id, "to_id": new_id})
        assert pv.get("ok"), pv
        pdiff = {x["key"]: x for x in pv["props"]["items"] if not x["same"]}
        assert "online-mode" in pdiff and "motd" in pdiff, pdiff
        assert all(x["key"] != "server-port" for x in pv["props"]["items"]), "server-port must be excluded"
        wl = pv["files"]["whitelist"]
        assert "Alice" in " ".join(wl["added"]) and "Bob" in " ".join(wl["removed"]), wl
        assert any("Alice" in x for x in pv["files"]["ops"]["added"]), pv["files"]["ops"]
        ri = post("/api/instances/rules-import", {"from_id": up_id, "to_id": new_id, "what": ["props", "whitelist", "ops"]})
        assert ri.get("ok"), ri
        assert any(b.startswith("server.properties.bak-") for b in ri["backups"]), ri
        assert any(b.startswith("whitelist.json.bak-") for b in ri["backups"]), ri
        tprops = (target / "server.properties").read_text(encoding="utf-8")
        assert "online-mode=true" in tprops and "motd=SourceMotd" in tprops and "server-port=25566" in tprops, tprops
        assert json.loads((target / "whitelist.json").read_text(encoding="utf-8"))[0]["name"] == "Alice"
        assert json.loads((target / "ops.json").read_text(encoding="utf-8"))[0]["level"] == 4
        assert post("/api/instances/select", {"id": new_id}).get("ok")
        assert post("/api/server/start", {"mem_gb": 4}).get("ok")
        wait_state(lambda x: x.get("status") == "running")
        assert get("/api/health", auth=False).get("running") is True
        assert post("/api/app/shutdown", {}).get("ok") is False, "shutdown must be refused while running"
        assert post("/api/mods/move-disabled", {"names": ["create-test.jar"]}).get("ok") is False
        run_ref = post("/api/instances/rules-import", {"from_id": up_id, "to_id": new_id, "what": ["props"]})
        assert run_ref.get("ok") is False and "运行" in run_ref.get("error", ""), run_ref
        assert post("/api/server/stop", {}).get("ok")
        wait_state(lambda x: x.get("status") == "stopped")

        # port owner detection: a listener bound by this test process must be identified by PID/name
        pport = free_port()
        pdir = tmp / "port_probe"
        (pdir / "mods").mkdir(parents=True)
        (pdir / "libraries/net/neoforged/neoforge/21.1.192").mkdir(parents=True)
        (pdir / "server.properties").write_text(f"server-port={pport}\n", encoding="utf-8")
        (pdir / "libraries/net/neoforged/neoforge/21.1.192/win_args.txt").write_text("-p x\n", encoding="utf-8")
        padd = post("/api/instances/add", {
            "name": "端口探测测试", "dir": str(pdir), "mc": "1.21.1", "loader": "NeoForge 21.1.192",
            "launch_arg_file": "libraries/net/neoforged/neoforge/21.1.192/win_args.txt", "mem_mode": "manual", "mem_gb": 4,
        })
        assert padd.get("ok"), padd
        probe_id = padd["instance"]["id"]
        assert post("/api/instances/select", {"id": probe_id}).get("ok")
        skl = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        skl.bind(("127.0.0.1", pport))
        skl.listen(1)
        st_port = wait_state(lambda x: x.get("port_info", {}).get("listening") is True)
        pi = st_port["port_info"]
        assert pi.get("pid") == os.getpid(), pi
        assert pi.get("is_self") is False and pi.get("is_java") is False and pi.get("process"), pi
        skl.close()
        wait_state(lambda x: x.get("port_info", {}).get("listening") is False)
        assert post("/api/instances/select", {"id": "default"}).get("ok")
        assert post("/api/instances/remove", {"id": probe_id}).get("ok")

        assert post("/api/instances/select", {"id": "default"}).get("ok")

        # failure diagnosis: point global java to failing fake java on a new isolated instance
        bad_dir = tmp / "bad_instance"
        (bad_dir / "mods").mkdir(parents=True)
        (bad_dir / "libraries" / "net" / "neoforged" / "neoforge" / "21.1.192").mkdir(parents=True)
        (bad_dir / "server.properties").write_text("server-port=25577\n", encoding="utf-8")
        (bad_dir / "libraries/net/neoforged/neoforge/21.1.192/win_args.txt").write_text("-p x\n", encoding="utf-8")
        (bad_dir / "mods/test.jar").write_bytes(b"x")
        add = post("/api/instances/add", {
            "name": "坏Java诊断测试", "dir": str(bad_dir), "mc": "1.21.1", "loader": "NeoForge 21.1.192",
            "launch_arg_file": "libraries/net/neoforged/neoforge/21.1.192/win_args.txt", "mem_mode": "manual", "mem_gb": 4,
        })
        assert add.get("ok"), add
        bad_id = add["instance"]["id"]
        assert post("/api/instances/select", {"id": bad_id}).get("ok")
        bad_refuse = post("/api/server/start", {"mem_gb": 4})
        assert bad_refuse.get("ok") is False and bad_refuse.get("code") == "eula", bad_refuse
        assert not (bad_dir / "eula.txt").exists(), "eula.txt created without consent"
        assert post("/api/eula/accept", {}).get("ok")
        assert (bad_dir / "eula.txt").read_text(encoding="utf-8").strip() == "eula=true"
        setres = post("/api/settings", {"java_path": str(tmp / "badjava.bat")})
        assert setres.get("ok"), setres
        st_start = post("/api/server/start", {"mem_gb": 4})
        assert st_start.get("ok"), st_start
        failed = wait_state(lambda x: x.get("status") == "stopped" and (x.get("error") or "").strip(), timeout=12)
        diag = failed.get("diagnosis")
        assert diag and diag.get("code") == "java_version", failed
        assert diag.get("evidence"), diag
        assert (bad_dir / "logs" / "latest.log").exists()
        # restore settings and active instance
        post("/api/settings", {"java_path": str(tmp / "fakejava.bat")})
        assert post("/api/instances/select", {"id": "default"}).get("ok")
        stf = get("/api/state")
        for k in ("java", "disk", "jvm", "eula", "port_listening", "port_info"):
            assert k in stf, k
        assert stf["port_info"].get("listening") is False, stf["port_info"]
        assert stf["disk"] and stf["disk"]["free_gb"] > 0, stf["disk"]
        assert stf["java"]["status"] in ("unknown", "unconfigured", "missing", "ok"), stf["java"]
        assert get("/api/health", auth=False).get("running") is False
        sd = post("/api/app/shutdown", {})
        assert sd.get("ok") is True and sd.get("shutting_down") is True, sd
        proc.wait(timeout=6)
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "test_restore_transaction.py")], check=True)
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "test_stop_state.py")], check=True)
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "test_config_and_backup.py")], check=True)
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "test_concurrency_gate.py")], check=True)
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "test_restore_crash_recovery.py")], check=True)
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "test_online_backup_consistency.py")], check=True)
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "test_pack_init_transaction.py")], check=True)
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "test_tools_and_prestart.py")], check=True)
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "test_mod_management.py")], check=True)
        print("ALL TESTS PASSED")
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
