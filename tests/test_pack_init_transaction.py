# -*- coding: utf-8 -*-
"""Server Pack 导入事务反例验证（合成 ZIP + 写入/注册故障注入 + 并发事件屏障；独立临时副本）。

检查：
1. 预先存在的空目录，解压写入中途失败：必须清理已写文件/半成品文件/新建子目录，原空目录恢复为空
2. 预先存在的空目录，解压成功但 mgr.add_instance 失败：必须回滚全部解压内容，原空目录恢复为空
3. 新建目标目录，add_instance 失败：目标目录应被移除（恢复为不存在）
4. 两个初始化并发同一新目标 + 实例注册：不得出现“一个调用成功注册实例/目录却被另一个回滚删除”或重复注册
所有场景源 ZIP 必须保持不变。

运行：python tests/test_pack_init_transaction.py
退出码 0 表示全部安全；非 0 表示复现反例。
"""
import builtins
import hashlib
import json
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIN_ARGS = "libraries/net/neoforged/neoforge/21.1.192/win_args.txt"


def write(path, text):
    path.write_text(text, encoding="utf-8")


def sha1(path):
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()


def make_pack(path):
    entries = [
        ("mods/create-test.jar", b"fake-mod-a"),
        ("mods/b-extra.jar", b"fake-mod-b"),
        ("config/test.toml", "key = 1\n"),
        ("server.properties", "server-port=25566\nonline-mode=false\nlevel-name=world\nmotd=Test\n"),
        ("eula.txt", "eula=false\n"),
        ("world/level.dat", b"v1"),
        (WIN_ARGS, "-p x\nnet.neoforged.bootstrap\n"),
    ]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in entries:
            z.writestr("MyPack-1.0/" + name, content)
    return path


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mcsc_packinit_"))
    results = []
    try:
        iso = tmp / "app"
        shutil.copytree(ROOT / "server", iso / "server", ignore=shutil.ignore_patterns("__pycache__"))
        data = tmp / "data"
        (data / "server_default" / "mods").mkdir(parents=True)
        (data / "client_mods").mkdir(parents=True)
        write(data / "server_default" / "server.properties", "server-port=25565\nonline-mode=true\nlevel-name=world\n")
        (data / "server_default" / "mods" / "default.jar").write_bytes(b"x")
        write(iso / "settings.json", json.dumps({
            "http_port": 17993, "server_dir": str(data / "server_default"),
            "client_mods_dir": str(data / "client_mods"), "java_path": "unused",
            "launch_arg_file": WIN_ARGS,
        }, ensure_ascii=False))
        base_instances = {
            "active": "default",
            "list": [{
                "id": "default", "name": "default", "pack": "", "mc": "1.21.1", "loader": "",
                "dir": str(data / "server_default"), "client_mods_dir": str(data / "client_mods"),
                "port": 25565, "icon": "gear", "mem_mode": "manual", "mem_gb": 2,
                "backup_interval_min": 0, "backup_keep": 10, "pre_start": "", "post_stop": "",
                "launch_arg_file": WIN_ARGS, "last_auto_backup": 0,
            }],
        }
        inst_file = iso / "instances.json"
        write(inst_file, json.dumps(base_instances, ensure_ascii=False))
        good = make_pack(tmp / "good_serverpack.zip")
        good_sha = sha1(good)

        sys.path.insert(0, str(iso))
        from server import packs
        from server.manager import ServerManager

        mgr = ServerManager()

        def reset():
            write(inst_file, json.dumps(base_instances, ensure_ascii=False))
            mgr.proc = None
            mgr.status = "stopped"
            mgr.restore_issue = None
            mgr.auto_save_issue = ""

        def instances_with_dir(d):
            return [x for x in json.loads(inst_file.read_text(encoding="utf-8")).get("list", [])
                    if Path(x.get("dir", "")).resolve() == Path(d).resolve()]

        def tree(d):
            if not Path(d).exists():
                return None
            return sorted(str(p.relative_to(d)).replace("\\", "/") + ("/" if p.is_dir() else "")
                          for p in Path(d).rglob("*"))

        def add_result(name, violations, **evidence):
            results.append({"scenario": name, "violations": violations, **evidence})

        # 1. pre-existing empty dir + mid-write failure
        reset()
        target = tmp / "pre_existing_write_fail"
        target.mkdir()
        orig_open = builtins.open

        class FailingWriter:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *a):
                try:
                    self.f.close()
                except Exception:
                    pass
                return False

            def write(self, data):
                raise OSError("simulated disk full mid-file")

        def fake_open(file, mode="r", *a, **kw):
            f = orig_open(file, mode, *a, **kw)
            if "xb" in mode and str(file).endswith("b-extra.jar"):
                return FailingWriter(f)
            return f

        packs.open = fake_open
        try:
            res = packs.pack_init({"path": str(good), "target_dir": str(target), "name": "写入失败测试"}, mgr)
        finally:
            try:
                del packs.open
            except Exception:
                pass
        violations = []
        leftover = tree(target)
        if res.get("ok") is not False:
            violations.append(f"写入失败却返回成功: {res}")
        if not target.exists() or not target.is_dir():
            violations.append("预先存在的空目录本身丢失")
        elif leftover:
            violations.append(f"写入失败后目录未恢复为空，残留: {leftover}")
        if sha1(good) != good_sha:
            violations.append("源 ZIP 被修改")
        add_result("1_existing_empty_dir_write_failure", violations,
                   result=res, leftover=leftover)

        # 2. pre-existing empty dir + add_instance failure
        reset()
        target2 = tmp / "pre_existing_register_fail"
        target2.mkdir()
        orig_add = mgr.add_instance
        try:
            mgr.add_instance = lambda payload: {"ok": False, "error": "injected add_instance failure"}
            res2 = packs.pack_init({"path": str(good), "target_dir": str(target2), "name": "注册失败测试"}, mgr)
        finally:
            mgr.add_instance = orig_add
        violations = []
        leftover2 = tree(target2)
        if res2.get("ok") is not False:
            violations.append(f"注册失败却返回成功: {res2}")
        if not target2.exists() or not target2.is_dir():
            violations.append("预先存在的空目录本身丢失")
        elif leftover2:
            violations.append(f"注册失败后目录未恢复为空，残留: {leftover2}")
        if instances_with_dir(target2):
            violations.append("注册失败却残留实例记录")
        if sha1(good) != good_sha:
            violations.append("源 ZIP 被修改")
        add_result("2_existing_empty_dir_register_failure", violations,
                   result=res2, leftover=leftover2)

        # 3. new target + add_instance failure -> target removed
        reset()
        target3 = tmp / "new_register_fail"
        orig_add = mgr.add_instance
        try:
            mgr.add_instance = lambda payload: {"ok": False, "error": "injected add_instance failure"}
            res3 = packs.pack_init({"path": str(good), "target_dir": str(target3), "name": "新目录注册失败"}, mgr)
        finally:
            mgr.add_instance = orig_add
        violations = []
        if res3.get("ok") is not False:
            violations.append(f"注册失败却返回成功: {res3}")
        if target3.exists():
            violations.append(f"新建目录在注册失败后仍残留: {tree(target3)}")
        if instances_with_dir(target3):
            violations.append("注册失败却残留实例记录")
        if sha1(good) != good_sha:
            violations.append("源 ZIP 被修改")
        add_result("3_new_target_register_failure", violations, result=res3, target_exists=target3.exists())

        # 4. concurrent same new target with instance registration
        reset()
        target4 = tmp / "concurrent_target"
        orig_collect = packs._collect_from_zip
        orig_add = mgr.add_instance
        a_in_collect = threading.Event()
        b_in_collect = threading.Event()
        a_go = threading.Event()
        b_go = threading.Event()
        a_added = threading.Event()
        a_finish = threading.Event()

        def patched_collect(fp, data):
            r = orig_collect(fp, data)
            nm = threading.current_thread().name
            if nm == "InitA":
                a_in_collect.set()
                a_go.wait(8)
            elif nm == "InitB":
                b_in_collect.set()
                b_go.wait(8)
            return r

        def patched_add(payload):
            r = orig_add(payload)
            if threading.current_thread().name == "InitA":
                a_added.set()
                a_finish.wait(8)
            return r

        packs._collect_from_zip = patched_collect
        mgr.add_instance = patched_add
        resA, resB = {}, {}

        def run_init(which):
            try:
                r = packs.pack_init({"path": str(good), "target_dir": str(target4),
                                     "name": "并发" + which}, mgr)
                (resA if which == "A" else resB)["r"] = r
            except Exception as e:
                (resA if which == "A" else resB)["exc"] = f"{type(e).__name__}: {e}"

        violations = []
        try:
            tA = threading.Thread(target=run_init, args=("A",), name="InitA")
            tA.start()
            assert a_in_collect.wait(6), "InitA did not reach collect barrier"
            tB = threading.Thread(target=run_init, args=("B",), name="InitB")
            tB.start()
            # Wait briefly: pre-fix B reaches collect barrier; post-fix B may already return busy
            deadline = time.time() + 1.5
            while time.time() < deadline and not b_in_collect.is_set() and tB.is_alive():
                time.sleep(0.02)
            if b_in_collect.is_set():
                # concurrent branch: let A extract & register; then B proceeds and may clean target
                a_go.set()
                assert a_added.wait(8), "InitA did not reach add_instance"
                b_go.set()
                tB.join(8)
                a_finish.set()
                tA.join(8)
            else:
                # serialized/busy branch: let A finish, then B (if blocked on lock) finishes
                a_go.set()
                b_go.set()
                assert a_added.wait(8), "InitA did not reach add_instance"
                a_finish.set()
                tA.join(8)
                tB.join(8)
        finally:
            packs._collect_from_zip = orig_collect
            mgr.add_instance = orig_add

        rA = resA.get("r") or {}
        rB = resB.get("r") or {}
        t4_exists = target4.exists()
        instances4 = instances_with_dir(target4)
        # Safe invariants: A must have succeeded with existing dir & exactly one registered instance;
        # B must fail cleanly without deleting A's result.
        if not rA.get("ok"):
            violations.append(f"A 未成功（并发下应至少一个成功或明确互斥）: A={resA}, B={resB}")
        if rA.get("ok") and not t4_exists:
            violations.append(f"A 报告成功但目标目录被并发回滚删除: A={rA}, B={resB}")
        if rA.get("ok") and t4_exists and not (target4 / "mods" / "create-test.jar").exists():
            violations.append("A 报告成功但解压文件缺失")
        if rB.get("ok"):
            violations.append(f"并发下 B 也报告成功（可能重复注册同一目录）: B={rB}")
        if len(instances4) > 1:
            violations.append(f"同一目录注册了多个实例: {[x.get('name') for x in instances4]}")
        if instances4 and not t4_exists:
            violations.append("实例记录指向已被删除的目标目录")
        if rA.get("ok") and len(instances4) != 1:
            violations.append(f"A 成功后实例记录数量异常: {len(instances4)}")
        if sha1(good) != good_sha:
            violations.append("源 ZIP 被修改")
        add_result("4_concurrent_same_target", violations,
                   resultA=resA, resultB=resB, target_exists=t4_exists,
                   tree=tree(target4), instances=[x.get("name") for x in instances4],
                   b_reached_barrier=b_in_collect.is_set())

        print(json.dumps(results, ensure_ascii=False, indent=2))
        bad = [r for r in results if r.get("violations")]
        if bad:
            print(f"\nPACK INIT COUNTEREXAMPLE REPRODUCED ({len(bad)}/{len(results)} scenarios)")
            sys.exit(1)
        print("\nPACK INIT TRANSACTION TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
