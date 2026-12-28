# -*- coding: utf-8 -*-
"""单个/多个实例的管理与 Minecraft 服务端进程生命周期。"""
import json, os, re, socket, select, subprocess, tempfile, threading, time, shutil, zipfile, functools, base64, tomllib
from pathlib import Path
from .config import (BASE, STATE_FILE, LOG_DIR, INSTANCES_FILE, INST_FIELDS, EDITABLE_PROPS,
                     load_settings, save_settings, _load_instances, _save_instances, now_str,
                     config_issues, _atomic_write_text)
from .sysinfo import memory_status, auto_ram_gb, clean_memory
from .props import read_props, write_props, dir_size, human_size

CLIENT_MOD_HINTS = ("iris", "sodium", "oculus", "rubidium", "embeddium", "optifine",
                    "xaero", "journeymap", "dynamicfps", "entityculling")


def _auto_find_java():
    """仅在未手动配置 java_path 时做通用自动探测（JAVA_HOME → PATH → 常见安装目录）。"""
    cands = []
    jh = str(os.environ.get("JAVA_HOME") or "").strip()
    if jh:
        cands.append(str(Path(jh) / "bin" / "java.exe"))
    for w in (shutil.which("java") or "",):
        if w:
            cands.append(w)
    import glob as _glob
    for pat in (r"C:\Program Files\Eclipse Adoptium\*\bin\java.exe",
                r"C:\Program Files\Java\*\bin\java.exe",
                r"C:\Program Files\Microsoft\jdk*\bin\java.exe"):
        cands.extend(sorted(_glob.glob(pat), reverse=True))
    for c in cands:
        p = Path(c)
        if "windowsapps" in str(p).lower():
            continue
        try:
            if p.is_file():
                return str(p.resolve())
        except Exception:
            pass
    return ""


def _effective_java_path(s):
    jp = str((s or {}).get("java_path") or "").strip()
    return jp or _auto_find_java()


def _resolve_launch_tail(sd, inst, s):
    """解析服务端启动参数尾部（位于 java @mcsc_jvm_args.txt 之后、nogui 之前）。
    返回 (ok, tail_list, err_msg)：
    - 显式配置了 launch_arg_file（实例优先，其次全局 settings）：严格校验文件存在，返回 ['@'+rel]（与历史行为一致）；
    - 未显式配置：自动在 libraries/ 下发现 win_args.txt（按实例 loader 偏好匹配 NeoForge / Forge）；
      无 win_args.txt 时回退 ['-jar', jar]（优先 server.jar，其次根目录 jar）。
    """
    rel = str((inst or {}).get("launch_arg_file") or "").strip() or str((s or {}).get("launch_arg_file") or "").strip()
    if rel:
        p = sd / rel
        if not p.is_file():
            return False, [], f"启动参数文件不存在：{p}"
        return True, ["@" + rel.replace("\\", "/")], ""
    lib_dir = sd / "libraries"
    if lib_dir.is_dir():
        try:
            found = sorted((p for p in lib_dir.rglob("win_args.txt") if p.is_file()), key=lambda p: str(p).lower())[:64]
        except Exception:
            found = []
        if found:
            ldr = str((inst or {}).get("loader") or "").lower()
            chosen = found[0]
            if "neoforge" in ldr:
                nf = [p for p in found if "neoforged" in str(p).lower()]
                if nf:
                    chosen = nf[0]
            elif "forge" in ldr:
                fg = [p for p in found if "neoforged" not in str(p).lower() and "forge" in str(p).lower()]
                if fg:
                    chosen = fg[0]
            rel_p = chosen.relative_to(sd).as_posix()
            return True, ["@" + rel_p], ""
    jar = sd / "server.jar"
    jar_name = "server.jar"
    if not jar.is_file():
        jars = sorted(p for p in sd.glob("*.jar") if p.is_file()) if sd.is_dir() else []
        if jars:
            jar_name = jars[0].name
        else:
            return False, [], (
                "未找到服务端启动入口：目录里既没有 libraries 下的 win_args.txt 参数文件，也没有 server.jar。"
                "请导入服务端整合包，或在「实例设置」中填写启动参数文件（win_args.txt）相对路径。"
            )
    return True, ["-jar", jar_name], ""

# Minecraft 原版服务端控制台英文日志确认标记（其它语言/模组/改版若不输出则按未确认处理，失败关闭）
SAVE_OFF_RE = r"Automatic saving is now disabled"
SAVE_ALL_RE = r"Saved the (?:world|game)"
SAVE_ON_RE = r"Automatic saving is now enabled"

# 真正代表异常/崩溃的高信号日志特征（避免把普通 INFO 里出现 Metaspace / session.lock / EULA 误判为报错）
FATAL_RUN_RE = re.compile(
    r"UnsupportedClassVersionError|OutOfMemoryError|GC overhead limit exceeded|Java heap space|"
    r"FAILED TO BIND TO PORT|Address already in use|BindException|"
    r"Missing or unsupported mandatory dependencies|ModLoadingException|Incompatible mods found|"
    r"Invalid dist DEDICATED_SERVER|Only supported on client|"
    r"Watchdog|ServerHangWatchdog|You need to agree to the EULA|\bFATAL\b|Exception in thread",
    re.I,
)


def build_log_meta(lines, exit_code=None, last_error="", diag=None):
    """从本次 latest.log 行序列与进程退出码提炼客观运行结果（纯函数，便于隔离测试）。
    - clean_stop: 日志末尾包含正常停止服务端且完成世界保存，且停止后没有致命异常；
    - fatal_run: 未正常关服时出现了高信号崩溃/启动失败特征；
    - diag: 仅在本次运行存在崩溃证据或明确规则匹配且未正常关服时透传，绝不拿旧崩溃报告误报。
    """
    arr = list(lines or [])
    last_done = None
    done_idx = -1
    stop_idx = -1
    saved_after_stop = False
    for i, l in enumerate(arr):
        s = str(l or "")
        m = re.search(r"Done \(([\d.]+)s\)!", s)
        if m:
            tm = re.search(r"(\d{2}:\d{2}:\d{2})", s)
            last_done = {"time": tm.group(1) if tm else "", "sec": m.group(1)}
            done_idx = i
        if re.search(r"Stopping the server|Stopping server", s, re.I):
            stop_idx = i
    if stop_idx >= 0:
        saved_after_stop = any(
            re.search(r"Saving worlds|Saved the world|Saved the game|All dimensions are saved|ThreadedAnvilChunkStorage.*saved", str(x), re.I)
            for x in arr[stop_idx:]
        )
    clean_stop = bool(stop_idx >= 0 and saved_after_stop and not any(
        FATAL_RUN_RE.search(str(x) or "") for x in arr[stop_idx:]
    ))
    tail_after_stop = arr[stop_idx + 1:] if stop_idx >= 0 else arr
    fatal_hit = next((str(x).strip() for x in reversed(tail_after_stop) if FATAL_RUN_RE.search(str(x) or "")), "")
    fatal_before_stop = bool(not clean_stop and fatal_hit)
    ec = exit_code
    bad_exit = isinstance(ec, int) and ec != 0
    # 非 0 退出码常见于 Windows 直接点 X 关 cmd 窗口（如 3221225786），未出现崩溃特征时不算启动失败
    use_diag = bool(
        diag and diag.get("matched") and not clean_stop and (
            fatal_before_stop or isinstance(ec, int) and ec != 0 or diag.get("from_fresh_crash")
        )
    )
    last_tm = ""
    for l in reversed(arr):
        m = re.search(r"(\d{2}:\d{2}:\d{2})", str(l or ""))
        if m:
            last_tm = m.group(1)
            break
    return {
        "exit_code": ec, "last_error": str(last_error or "").strip(),
        "done": last_done, "done_idx": done_idx, "stop_idx": stop_idx,
        "clean_stop": clean_stop, "fatal_run": fatal_before_stop or (bad_exit and fatal_before_stop),
        "fatal_line": fatal_hit, "diag": diag if use_diag else None,
        "last_time": last_tm, "total": len(arr),
    }



from .mod_catalog import KNOWN_MODS as _KNOWN_MODS, lookup_known as _lookup_known_mod, infer_category as _infer_mod_cat

_JAR_META_CACHE = {}


def _clean_desc(s):
    s = str(s or "")
    s = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", s)
    s = s.replace("**", "").replace("__", "").replace("`", "")
    lines = [x.strip(" #\t-") for x in s.splitlines() if x.strip(" #\t-")]
    return (lines[0] if lines else s)[:180]


def _read_jar_meta(path):
    """从 jar 内 mods.toml / fabric.mod.json 读取真实名称、版本、简介与内嵌 logo（带 mtime 缓存）。"""
    try:
        st = Path(path).stat()
    except Exception:
        return {}
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _JAR_META_CACHE:
        return dict(_JAR_META_CACHE[key])
    info = {"mod_id": "", "display": "", "version": "", "desc": "", "icon": "", "zh": "", "category": "模组"}
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            lmap = {n.lower(): n for n in names}
            mod_id, disp, ver, desc, logo = "", "", "", "", ""
            toml_name = lmap.get("meta-inf/neoforge.mods.toml") or lmap.get("meta-inf/mods.toml")
            if toml_name:
                try:
                    raw = z.read(toml_name)[:512 * 1024].decode("utf-8", errors="replace")
                    data = tomllib.loads(raw)
                    ml = data.get("mods") or []
                    if ml and isinstance(ml[0], dict):
                        m0 = ml[0]
                        mod_id = str(m0.get("modId") or "")
                        disp = str(m0.get("displayName") or mod_id or "")
                        ver = str(m0.get("version") or "")
                        desc = _clean_desc(m0.get("description"))
                        logo = str(m0.get("logoFile") or "")
                except Exception:
                    pass
            if not mod_id and "fabric.mod.json" in lmap:
                try:
                    fd = json.loads(z.read(lmap["fabric.mod.json"])[:512 * 1024].decode("utf-8", errors="replace"))
                    mod_id = str(fd.get("id") or "")
                    disp = str(fd.get("name") or mod_id)
                    ver = str(fd.get("version") or "")
                    desc = _clean_desc(fd.get("description"))
                    ic = fd.get("icon")
                    logo = ic if isinstance(ic, str) else (next(iter(ic.values())) if isinstance(ic, dict) and ic else "")
                    logo = str(logo or "")
                except Exception:
                    pass
            if not disp:
                disp = Path(path).stem
            if ver.startswith("${"):
                nums = re.findall(r"\d+\.\d+(?:\.\d+)?", Path(path).stem)
                ver = nums[-1] if nums else ""
            info.update({"mod_id": mod_id, "display": disp, "version": ver, "desc": desc})

            # 内嵌图标（≤96KB 的 png/jpg，转 data URI 给前端 img 直接用）
            if logo:
                lp = logo.replace("\\", "/").lstrip("/")
                cands = [lp, "META-INF/" + lp] if not lp.startswith("META-INF/") else [lp]
                hit = next((lmap[c.lower()] for c in cands if c.lower() in lmap), None)
                if not hit:
                    base = lp.split("/")[-1].lower()
                    hit = next((n for n in names if n.lower().endswith("/" + base) and ".." not in n), None)
                if hit and Path(hit).suffix.lower() in (".png", ".jpg", ".jpeg"):
                    zi = z.getinfo(hit)
                    if zi.file_size <= 48 * 1024:
                        raw = z.read(hit)
                        mime = "image/png" if hit.lower().endswith(".png") else "image/jpeg"
                        info["icon"] = f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
    except Exception:
        pass
    low_stem = Path(path).stem.lower()
    zh, cat = _lookup_known_mod(info["mod_id"], low_stem)
    if not cat:
        cat = _infer_mod_cat(info["mod_id"], low_stem, info.get("desc") or "")
    info["zh"] = zh
    info["category"] = cat
    if len(_JAR_META_CACHE) > 500:
        _JAR_META_CACHE.clear()
    _JAR_META_CACHE[key] = dict(info)
    return dict(info)


def _proc_create_time(pid):
    """Windows 进程创建时间（FILETIME 64 位）；取不到返回 None。用于防止 PID 复用误认进程。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            creation = wintypes.FILETIME()
            exit_t = wintypes.FILETIME()
            kernel_t = wintypes.FILETIME()
            user_t = wintypes.FILETIME()
            ok = ctypes.windll.kernel32.GetProcessTimes(
                h, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel_t), ctypes.byref(user_t))
            if not ok:
                return None
            return (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        return None


def _op_guarded(name):
    """统一操作门控：同一时间只允许一个会改动状态/文件的危险操作，并发请求明确返回 busy。"""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            ok, err = self._begin_op(name)
            if not ok:
                return {"ok": False, "code": "busy", "error": err}
            try:
                return fn(self, *args, **kwargs)
            finally:
                self._end_op()
        return wrapper
    return deco


class ServerManager:
    def __init__(self):
        self.lock = threading.RLock()
        self._op_lock = threading.RLock()
        self._op_depth = 0
        self._op_name = ""
        self.restore_issue = None
        self.restore_recovery = ""
        self.proc = None
        self.status = "stopped"   # stopped | starting | running | stopping
        self.started_at = None
        self.exit_code = None
        self.last_error = ""
        self.auto_backup_error = ""
        self.auto_save_issue = ""
        self.save_response_timeout = 30.0
        self.last_prestart_clean = None
        self._proc_ctime = None
        self.log_path = LOG_DIR / "server_console.log"
        self._reattach()
        self._recover_restore_journal()
        self._check_quiesce_flag()

    def _begin_op(self, name):
        if not self._op_lock.acquire(blocking=False):
            who = self._op_name or "其它操作"
            return False, f"另一项操作正在进行（{who}），请等待完成后再试"
        self._op_depth += 1
        if self._op_depth == 1:
            self._op_name = name
        return True, ""

    def _end_op(self):
        if self._op_depth > 0:
            self._op_depth -= 1
            if self._op_depth == 0:
                self._op_name = ""
        try:
            self._op_lock.release()
        except RuntimeError:
            pass

    def _restore_issue_msg(self):
        if not self.restore_issue:
            return ""
        return f"检测到未处理的恢复事务：{self.restore_issue.get('reason')}；请按提示人工核对（恢复日志：{self.restore_issue.get('journal')}）"

    # ---------- runtime state persistence ----------
    def _save_state(self):
        try:
            if self.proc is not None and self.proc.poll() is None:
                data = {"pid": self.proc.pid, "started_at": self.started_at,
                        "instance_id": self.inst().get("id")}
                ct = getattr(self.proc, "create_time", None) or self._proc_ctime
                if ct:
                    data["create_time"] = int(ct)
                _atomic_write_text(STATE_FILE, json.dumps(data, ensure_ascii=False))
            elif STATE_FILE.exists() and self.proc is None:
                pass
        except Exception:
            pass

    def _clear_state(self):
        try:
            STATE_FILE.unlink(missing_ok=True)
        except Exception:
            pass

    def _reattach(self):
        """重启后接管旧进程：必须同时匹配实例 ID 与进程创建时间，防止 PID 复用误认。"""
        if not STATE_FILE.exists():
            return
        try:
            st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            pid = int(st.get("pid"))
            cur_inst = self.inst().get("id")
            st_inst = st.get("instance_id")
            if st_inst and cur_inst and st_inst != cur_inst:
                self.last_error = f"旧运行记录属于其它实例（{st_inst}），当前实例为 {cur_inst}；未接管该进程，请人工确认其状态"
                self._clear_state()
                return
            if self._pid_alive(pid):
                saved_ct = st.get("create_time")
                now_ct = _proc_create_time(pid)
                if saved_ct and now_ct and int(saved_ct) != int(now_ct):
                    self.last_error = "旧运行记录的 PID 已被其它进程复用，未接管该进程"
                    self._clear_state()
                    return
                self.proc = _PidOnly(pid, create_time=now_ct or (int(saved_ct) if saved_ct else None))
                self._proc_ctime = getattr(self.proc, "create_time", None)
                self.started_at = st.get("started_at") or time.time()
                self.status = "running"
            else:
                self._clear_state()
        except Exception:
            self._clear_state()

    @staticmethod
    def _pid_alive(pid):
        try:
            import ctypes
            PROCESS_QUERY = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY, False, int(pid))
            if not h:
                return False
            code = ctypes.c_ulong(0)
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259  # STILL_ACTIVE
        except Exception:
            return False

    # ---------- helpers ----------
    def settings(self):
        return load_settings()

    # ---------- instances ----------
    def inst(self):
        d = _load_instances()
        for x in d.get("list", []):
            if x.get("id") == d.get("active"):
                return x
        return (d.get("list") or [{}])[0]

    def server_dir(self) -> Path:
        i = self.inst()
        raw = str(i.get("dir") or self.settings().get("server_dir") or "").strip()
        if not raw:
            from .config import DEFAULT_SERVERS_ROOT
            raw = str(DEFAULT_SERVERS_ROOT / "MyServer")
        return Path(raw)

    @_op_guarded("select_instance")
    def select_instance(self, iid):
        if self.restore_issue:
            return {"ok": False, "code": "restore_recovery", "error": self._restore_issue_msg()}
        if self.is_running():
            return {"ok": False, "error": "请先停止当前服务器再切换实例"}
        d = _load_instances()
        if not any(x["id"] == iid for x in d["list"]):
            return {"ok": False, "error": "实例不存在"}
        d["active"] = iid
        _save_instances(d)
        return {"ok": True}

    @_op_guarded("switch_start")
    def switch_and_start(self, iid, mem_gb=None):
        """一键切换并启动：目标非当前实例时，先优雅停止当前实例，再切换并启动目标；启动前预检目标，避免停掉 A 后 B 起不来。"""
        if self.restore_issue:
            return {"ok": False, "code": "restore_recovery", "error": self._restore_issue_msg()}
        d = _load_instances()
        tgt = next((x for x in d.get("list", []) if x.get("id") == iid), None)
        if not tgt:
            return {"ok": False, "error": "实例不存在"}
        cur_id = self.inst().get("id")
        if iid == cur_id:
            self._refresh()
            if self.status in ("running", "starting", "stopping"):
                return {"ok": False, "error": "当前实例已在运行或切换中"}
            return self.start(mem_gb)
        s = self.settings()
        sd = Path(tgt.get("dir") or "")
        if not sd.exists():
            return {"ok": False, "error": f"目标实例目录不存在：{sd}"}
        jp_s = _effective_java_path(s)
        if not jp_s or not Path(jp_s).is_file():
            if str(s.get("java_path") or "").strip():
                return {"ok": False, "error": f"Java 不存在：{s.get('java_path')}"}
            return {"ok": False, "error": "未找到可用的 Java，请安装对应版本 JDK，或在「配置 Java 路径」中填写 java.exe 完整路径"}
        ok_a, _tail_a, err_a = _resolve_launch_tail(sd, tgt, s)
        if not ok_a:
            return {"ok": False, "error": err_a}
        ef = sd / "eula.txt"
        etxt = ef.read_text(encoding="utf-8", errors="replace")[:2000] if ef.exists() else ""
        if not re.search(r"^\s*eula\s*=\s*true\b", etxt, re.I | re.M):
            return {"ok": False, "code": "eula",
                    "error": "目标实例尚未同意 Minecraft EULA（eula.txt 未写 eula=true）；已取消切换，当前实例未受影响。"}
        # 处理当前实例
        self._refresh()
        if self.status == "starting":
            deadline = time.time() + 90
            while time.time() < deadline and self.status == "starting" and self._proc_alive():
                time.sleep(0.3)
            self._refresh()
            if self.status == "starting":
                return {"ok": False, "error": "当前实例仍在启动中，未切换；请稍候再试或先手动停止"}
        if self.status == "stopping":
            deadline = time.time() + 40
            while time.time() < deadline and self.status == "stopping":
                time.sleep(0.3)
            self._refresh()
            if self._proc_alive() or self.status == "stopping":
                return {"ok": False, "error": "当前实例尚未停止，未切换"}
        if self.status == "running" or self._proc_alive():
            sr = self.stop()
            if not sr.get("ok"):
                return sr
            self._refresh()
            if self._proc_alive():
                return {"ok": False, "error": "当前实例停止失败，未切换"}
        sel = self.select_instance(iid)
        if not sel.get("ok"):
            return sel
        res = self.start(mem_gb)
        res["switched_from"] = cur_id
        res["switched_to"] = iid
        return res

    # ---------- 跨实例规则导入（预览 + 显式导入 + 备份） ----------
    RULES_IMPORT_PROPS = [k for k in EDITABLE_PROPS if k != "server-port"]
    RULES_FILES = {"whitelist": "whitelist.json", "ops": "ops.json"}

    @staticmethod
    def _read_json_list(path):
        if not path.exists():
            return False, [], "文件不存在"
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        except Exception as e:
            return False, [], f"JSON 解析失败：{e}"
        if not isinstance(data, list):
            return False, [], "JSON 顶层不是数组"
        return True, data, ""

    @staticmethod
    def _rule_key(entry):
        if not isinstance(entry, dict):
            return None
        u = str(entry.get("uuid") or "").strip().lower()
        if u:
            return "u:" + u
        n = str(entry.get("name") or "").strip().lower()
        return ("n:" + n) if n else None

    @staticmethod
    def _rule_label(entry):
        if not isinstance(entry, dict):
            return str(entry)[:40]
        n = entry.get("name") or "?"
        lvl = entry.get("level")
        return f"{n}（等级 {lvl}）" if lvl is not None else str(n)

    def rules_preview(self, from_id, to_id):
        d = _load_instances()
        idx = {x.get("id"): x for x in d.get("list", [])}
        if from_id not in idx or to_id not in idx:
            return {"ok": False, "error": "实例不存在"}
        if from_id == to_id:
            return {"ok": False, "error": "源实例与目标实例不能相同"}
        src = Path(idx[from_id].get("dir") or "")
        dst = Path(idx[to_id].get("dir") or "")
        if not src.exists():
            return {"ok": False, "error": f"源实例目录不存在：{src}"}
        if not dst.exists():
            return {"ok": False, "error": f"目标实例目录不存在：{dst}"}
        sp, tp = read_props(src), read_props(dst)
        items = []
        for k in self.RULES_IMPORT_PROPS:
            sv, tv = sp.get(k), tp.get(k)
            items.append({"key": k, "source": sv, "target": tv,
                          "same": (sv is None) or (sv == tv), "source_missing": sv is None})
        prop_diff = sum(1 for x in items if not x["same"])
        files = {}
        diff_total = prop_diff
        for key, fname in self.RULES_FILES.items():
            sf, tf = src / fname, dst / fname
            sok, sdata, serr = self._read_json_list(sf)
            tok, tdata, terr = self._read_json_list(tf)
            info = {"file": fname, "source_exists": sf.exists(), "target_exists": tf.exists(),
                    "source_ok": sok, "target_ok": tok,
                    "source_error": serr if (sf.exists() and not sok) else "",
                    "target_error": terr if (tf.exists() and not tok) else "",
                    "source_count": len(sdata) if sok else 0,
                    "target_count": len(tdata) if tok else 0,
                    "added": [], "removed": [], "changed": []}
            if sok:
                smap = {}
                for e in sdata:
                    k = self._rule_key(e)
                    if k:
                        smap[k] = e
                dmap = {}
                if tok:
                    for e in tdata:
                        k = self._rule_key(e)
                        if k:
                            dmap[k] = e
                info["added"] = [self._rule_label(e) for k, e in smap.items() if k not in dmap]
                info["removed"] = [self._rule_label(e) for k, e in dmap.items() if k not in smap]
                changed = []
                for k, e in smap.items():
                    if k in dmap and json.dumps(e, sort_keys=True, ensure_ascii=False) != \
                            json.dumps(dmap[k], sort_keys=True, ensure_ascii=False):
                        changed.append({"name": self._rule_label(e), "source": e, "target": dmap[k]})
                info["changed"] = changed
                diff_total += len(info["added"]) + len(info["removed"]) + len(changed)
            files[key] = info
        return {"ok": True,
                "from": {"id": from_id, "name": idx[from_id].get("name") or from_id, "dir": str(src)},
                "to": {"id": to_id, "name": idx[to_id].get("name") or to_id, "dir": str(dst)},
                "props": {"items": items, "diff_count": prop_diff},
                "files": files, "diff_total": diff_total,
                "excluded": ["server-port"],
                "note": "仅预览，不写入；server-port 不在可导入规则内，避免端口冲突。"}

    @_op_guarded("rules_import")
    def rules_import(self, from_id, to_id, what):
        allowed = ("props", "whitelist", "ops")
        what = [w for w in (what or []) if w in allowed]
        if not what:
            return {"ok": False, "error": "未选择要导入的内容"}
        pv = self.rules_preview(from_id, to_id)
        if not pv.get("ok"):
            return pv
        if to_id == self.inst().get("id"):
            self._refresh()
            if self.status in ("starting", "running", "stopping"):
                return {"ok": False, "error": "目标实例正在运行/切换中；请先停止服务器再导入规则（导入后下次启动生效）"}
        src = Path(pv["from"]["dir"])
        dst = Path(pv["to"]["dir"])
        # 写入前预校验所有选中的源文件
        for key in ("whitelist", "ops"):
            if key in what:
                info = pv["files"][key]
                if not info["source_exists"]:
                    return {"ok": False, "error": f"源实例没有 {info['file']}，无法导入"}
                if not info["source_ok"]:
                    return {"ok": False, "error": f"源实例 {info['file']} 无效：{info['source_error']}"}
        ts = time.strftime("%Y%m%d-%H%M%S")
        def bak_path(f):
            b = f.with_name(f.name + f".bak-{ts}")
            i = 1
            while b.exists():
                b = f.with_name(f.name + f".bak-{ts}-{i}")
                i += 1
            return b
        backups, applied = [], {}
        try:
            if "props" in what:
                ups = {it["key"]: it["source"] for it in pv["props"]["items"]
                       if it["source"] is not None and not it["same"]}
                if ups:
                    pf = dst / "server.properties"
                    if pf.exists():
                        b = bak_path(pf)
                        shutil.copy2(pf, b)
                        backups.append(b.name)
                    write_props(dst, ups)
                applied["props"] = sorted(ups.keys())
            for key in ("whitelist", "ops"):
                if key not in what:
                    continue
                fname = self.RULES_FILES[key]
                sf, tf = src / fname, dst / fname
                ok, sdata, err = self._read_json_list(sf)
                if not ok:
                    raise RuntimeError(f"读取源实例 {fname} 失败：{err}")
                if tf.exists():
                    b = bak_path(tf)
                    shutil.copy2(tf, b)
                    backups.append(b.name)
                tf.write_text(json.dumps(sdata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                applied[key] = len(sdata)
        except Exception as e:
            return {"ok": False, "error": f"导入失败：{e}", "backups": backups, "applied": applied}
        return {"ok": True, "applied": applied, "backups": backups,
                "from": pv["from"], "to": pv["to"],
                "note": "已写入目标实例目录；正在运行的服务端需重启后生效。原文件已按 *.bak-<时间戳> 备份。"}

    @_op_guarded("add_instance")
    def add_instance(self, data):
        name = (data.get("name") or "").strip() or "新服务器"
        d_ = (data.get("dir") or "").strip()
        if not d_ or not Path(d_).exists():
            return {"ok": False, "error": "服务端目录不存在"}
        import uuid as _u
        iid = data.get("id") or ("inst-" + _u.uuid4().hex[:6])
        props = read_props(Path(d_))
        item = {"id": iid, "name": name, "pack": data.get("pack", ""), "mc": data.get("mc", ""),
                "loader": data.get("loader", ""), "dir": d_, "client_mods_dir": data.get("client_mods_dir", ""),
                "port": int(props.get("server-port") or data.get("port") or 25565), "icon": data.get("icon", "gear"),
                "mem_mode": data.get("mem_mode", "auto"), "mem_gb": int(data.get("mem_gb") or 8),
                "backup_interval_min": int(data.get("backup_interval_min") or 0),
                "backup_keep": int(data.get("backup_keep") or 10),
                "pre_start": data.get("pre_start", ""), "post_stop": data.get("post_stop", ""),
                "launch_arg_file": data.get("launch_arg_file", ""),
                "last_auto_backup": 0}
        d = _load_instances(); d["list"].append(item); _save_instances(d)
        return {"ok": True, "instance": item}

    @_op_guarded("update_instance")
    def update_instance(self, iid, data):
        # 运行/切换中冻结当前实例的身份字段，避免进程仍运行却把目录/启动参数/脚本改到别处
        d = _load_instances()
        cur = next((x for x in d.get("list", []) if x.get("id") == d.get("active")), None)
        if cur and iid == cur.get("id"):
            self._refresh()
            if self.is_running():
                for k in ("dir", "client_mods_dir", "launch_arg_file", "pre_start", "post_stop"):
                    if k in data and data[k] is not None and str(data[k]) != str(cur.get(k) or ""):
                        return {"ok": False,
                                "error": f"服务器正在运行/切换中，不能修改实例字段 {k}；请先停止服务器"}
        for x in d["list"]:
            if x["id"] == iid:
                for k in INST_FIELDS:
                    if k in data and data[k] is not None:
                        v = data[k]
                        if k in ("port", "mem_gb", "backup_interval_min", "backup_keep"):
                            v = int(v or 0)
                        x[k] = v
                _save_instances(d)
                return {"ok": True, "instance": x}
        return {"ok": False, "error": "实例不存在"}

    @_op_guarded("remove_instance")
    def remove_instance(self, iid):
        if self.is_running():
            return {"ok": False, "error": "请先停止服务器"}
        d = _load_instances()
        if d.get("active") == iid:
            return {"ok": False, "error": "不能删除正在使用的实例"}
        n = len(d["list"]); d["list"] = [x for x in d["list"] if x["id"] != iid]
        if len(d["list"]) == n:
            return {"ok": False, "error": "实例不存在"}
        _save_instances(d)
        return {"ok": True}

    def auto_backup_tick(self):
        """定时备份：按当前实例 backup_interval_min 自动备份并清理超额旧自动备份。返回可观测结果。"""
        ok, _ = self._begin_op("auto_backup")
        if not ok:
            return {"ok": True, "skipped": "busy"}
        try:
            if self.restore_issue:
                return {"ok": False, "code": "restore_recovery", "error": self._restore_issue_msg()}
            if not self.is_running():
                return {"ok": True, "skipped": "not_running"}
            inst = self.inst()
            try:
                iv = int(inst.get("backup_interval_min") or 0)
            except Exception:
                iv = 0
            if iv <= 0:
                return {"ok": True, "skipped": "disabled"}
            now = time.time()
            if now - float(inst.get("last_auto_backup") or 0) < iv * 60:
                return {"ok": True, "skipped": "not_due"}
            res = self.create_backup(tag="auto")
            if not res.get("ok"):
                self.auto_backup_error = f"{now_str()} 自动备份失败：{res.get('error')}"
                return {"ok": False, "error": res.get("error")}
            self.auto_backup_error = ""
            d = _load_instances()
            for x in d["list"]:
                if x.get("id") == inst.get("id"):
                    x["last_auto_backup"] = now
            _save_instances(d)
            keep = int(inst.get("backup_keep") or 0)
            if keep > 0:
                bdir = self.server_dir() / "backups"
                autos = sorted(bdir.glob("auto-*.zip"), key=lambda p: p.stat().st_mtime) if bdir.exists() else []
                for f in autos[:-keep]:
                    try:
                        f.unlink()
                    except Exception:
                        pass
            return {"ok": True, "name": res.get("name")}
        finally:
            self._end_op()

    def latest_log(self) -> Path:
        return self.server_dir() / "logs" / "latest.log"

    def is_running(self):
        """运行/启动/停止中或进程仍存活均视为活跃，供切换/恢复/导入等危险门控使用。"""
        self._refresh()
        if self._proc_alive():
            return True
        return self.status in ("running", "starting", "stopping")

    def _refresh(self):
        with self.lock:
            if self.proc is not None:
                rc = self.proc.poll()
                if rc is not None:
                    self.exit_code = rc
                    if self.status != "stopping":
                        self.status = "stopped"
                    else:
                        self.status = "stopped"
                    self.proc = None
                    self.auto_save_issue = ""
                    try:
                        self._quiesce_flag().unlink(missing_ok=True)
                    except Exception:
                        pass
                    if rc != 0:
                        self.last_error = f"服务端进程已退出（代码 {rc}）"
                    self._clear_state()
                    try:
                        post = (self.inst().get("post_stop") or "").strip()
                        if post and Path(post).exists():
                            subprocess.Popen(["cmd", "/c", post], cwd=str(self.server_dir()), creationflags=0x08000000)
                    except Exception:
                        pass

    def _proc_alive(self):
        return self.proc is not None and self.proc.poll() is None

    # ---------- actions ----------
    @_op_guarded("start")
    def start(self, mem_gb=None):
        with self.lock:
            self._refresh()
            if self.restore_issue:
                return {"ok": False, "code": "restore_recovery", "error": self._restore_issue_msg()}
            if self._proc_alive():
                return {"ok": False, "error": "服务器已经在运行中"}
            s = self.settings()
            inst0 = self.inst()
            sd = self.server_dir()
            jp_s = _effective_java_path(s)
            java = Path(jp_s or "__psl_no_java__")
            if not sd.exists():
                return {"ok": False, "error": f"服务端目录不存在：{sd}"}
            if not java.is_file():
                if str(s.get("java_path") or "").strip():
                    return {"ok": False, "error": f"Java 不存在：{java}"}
                return {"ok": False, "error": "未找到可用的 Java，请安装对应版本 JDK，或在「配置 Java 路径」中填写 java.exe 完整路径"}
            ok_a, launch_tail, err_a = _resolve_launch_tail(sd, inst0, s)
            if not ok_a:
                return {"ok": False, "error": err_a}
            ei = self.eula_info()
            if not ei.get("accepted"):
                return {"ok": False, "code": "eula",
                        "error": "尚未同意 Minecraft EULA：eula.txt 未写 eula=true。后端不会自动代签；"
                                 "请阅读 https://aka.ms/MinecraftEULA ，在界面中显式确认并写入 eula.txt 后重试。"}
            # 预启动自动内存清理：默认开启；清理失败只记录不阻塞开服，绝不假报结果
            self.last_prestart_clean = None
            if s.get("auto_clean_before_start", True):
                try:
                    pc = clean_memory()
                    pc["at"] = now_str()
                    pc["auto"] = True
                    self.last_prestart_clean = pc
                except Exception as e:
                    self.last_prestart_clean = {"ok": False, "auto": True, "at": now_str(),
                                                "error": f"清理异常（已忽略，继续启动）：{e}"}
            inst = self.inst()
            if not mem_gb and str(inst.get("mem_mode") or "") == "auto":
                mc = len(list((sd / "mods").glob("*.jar"))) if (sd / "mods").exists() else 0
                mem_gb = auto_ram_gb(mc)
            if not mem_gb:
                mem_gb = int(inst.get("mem_gb") or 8)
            mem_gb = max(1, int(mem_gb))
            # 专用生成文件：保持用户自己的 user_jvm_args.txt 原样不被覆盖
            (sd / "mcsc_jvm_args.txt").write_text(f"-Xmx{mem_gb}G\n-Xms{max(1, mem_gb // 2)}G\n", encoding="utf-8")
            pre = (inst.get("pre_start") or "").strip()
            if pre and Path(pre).exists():
                try:
                    subprocess.Popen(["cmd", "/c", pre], cwd=str(sd), creationflags=0x08000000)
                except Exception:
                    pass
            cmd = [str(java), "@mcsc_jvm_args.txt"] + launch_tail + ["nogui"]
            self.log_path.parent.mkdir(exist_ok=True)
            log_f = open(self.log_path, "wb")
            log_f.write(f"\n===== start {now_str()} =====\n".encode("utf-8"))
            log_f.flush()
            creationflags = 0x08000000  # CREATE_NO_WINDOW
            try:
                self.proc = subprocess.Popen(
                    cmd, cwd=str(sd), stdin=subprocess.PIPE, stdout=log_f, stderr=subprocess.STDOUT,
                    creationflags=creationflags,
                )
                self._proc_ctime = _proc_create_time(self.proc.pid)
            except Exception as e:
                log_f.close()
                return {"ok": False, "error": f"启动失败：{e}"}
            finally:
                pass
            self.started_at = time.time()
            self.status = "starting"
            self.exit_code = None
            self.last_error = ""
            self.auto_save_issue = ""
            try:
                self._quiesce_flag().unlink(missing_ok=True)
            except Exception:
                pass
            self._save_state()
            threading.Thread(target=self._watch_start, args=(self.proc,), daemon=True).start()
            return {"ok": True, "pid": self.proc.pid}

    def _watch_start(self, proc):
        """等待 latest.log 出现 Done 或进程退出，更新 status。"""
        deadline = time.time() + 240
        start_ts = (self.started_at or time.time()) - 1.5
        while time.time() < deadline:
            if proc.poll() is not None:
                self._refresh()
                return
            try:
                lp = self.latest_log()
                fresh = lp.exists() and lp.stat().st_mtime >= start_ts
                txt = lp.read_text(encoding="utf-8", errors="ignore")[-4000:] if fresh else ""
                if "Done (" in txt and "For help, type" in txt:
                    if self.proc is proc and self.status == "starting":
                        self.status = "running"
                    return
                if "You need to agree to the EULA" in txt:
                    self.last_error = "未同意 EULA"
            except Exception:
                pass
            time.sleep(0.5)

    @_op_guarded("stop")
    def stop(self, timeout=25):
        """优雅停止并实际确认进程退出；无法确认进程退出时返回 ok=False，绝不假报成功。"""
        with self.lock:
            self._refresh()
            if not self._proc_alive():
                if self.status != "stopped":
                    self.status = "stopped"
                    self._clear_state()
                return {"ok": True, "msg": "服务器本来就没有运行"}
            proc = self.proc
            prev_status = self.status if self.status in ("starting", "running") else "running"
            self.status = "stopping"
            warn = ""
            forced = False
            try:
                if isinstance(proc, _PidOnly):
                    # 结束前再次核对创建时间，拒绝误杀 PID 被复用后的其它进程
                    if proc.create_time:
                        now_ct = _proc_create_time(proc.pid)
                        if now_ct and int(now_ct) != int(proc.create_time):
                            self.status = prev_status
                            return {"ok": False, "error": "PID 已被其它进程复用，拒绝结束该进程", "pid": proc.pid}
                    cp = subprocess.run(["taskkill", "/PID", str(proc.pid), "/F"], capture_output=True, timeout=10)
                    if cp.returncode != 0:
                        warn = f"taskkill 退出码 {cp.returncode}"
                else:
                    try:
                        proc.stdin.write(b"stop\n")
                        proc.stdin.flush()
                    except Exception as e:
                        warn = f"发送 stop 命令失败：{e}"
                    try:
                        proc.wait(timeout=timeout)
                    except subprocess.TimeoutExpired:
                        forced = True
                        try:
                            proc.kill()
                            proc.wait(timeout=5)
                        except Exception as e:
                            warn = (warn + "；" if warn else "") + f"强制结束失败：{e}"
            except Exception as e:
                warn = (warn + "；" if warn else "") + f"停止时出错：{e}"
            # 独立确认进程身份对应进程是否真的退出，不依赖异常或假设
            try:
                exited = proc.poll() is not None
            except Exception as e:
                exited = False
                warn = (warn + "；" if warn else "") + f"无法确认进程状态：{e}"
            if not exited:
                self.status = prev_status
                msg = warn or "进程仍在运行"
                self.last_error = f"停止失败，服务器可能仍在运行：{msg}"
                return {"ok": False, "error": self.last_error, "alive": True,
                        "pid": getattr(proc, "pid", None)}
            try:
                self._refresh()
            except Exception as e:
                warn = (warn + "；" if warn else "") + f"刷新状态失败：{e}"
            # 再次以实际进程状态为准：刷新后若仍存活，同样不能报成功
            if self._proc_alive():
                self.status = prev_status
                msg = warn or "进程仍在运行"
                self.last_error = f"停止失败，服务器可能仍在运行：{msg}"
                return {"ok": False, "error": self.last_error, "alive": True,
                        "pid": getattr(proc, "pid", None)}
            self.proc = None
            self.status = "stopped"
            self.auto_save_issue = ""
            try:
                self._quiesce_flag().unlink(missing_ok=True)
            except Exception:
                pass
            self._clear_state()
            if self.last_error.startswith("服务端进程已退出"):
                self.last_error = ""
            res = {"ok": True}
            if forced:
                res["warning"] = "优雅停止超时，已强制结束进程"
            elif warn:
                res["warning"] = warn
            return res

    # ---------- data ----------
    def memory_mb(self):
        pid = self.proc.pid if self.proc is not None and self._proc_alive() else None
        if not pid:
            return None
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=5).stdout
            m = re.search(r'"([\d,\.]+)\s*(K|KB)"', out)
            if m:
                return int(float(m.group(1).replace(",", "")) / 1024)
        except Exception:
            pass
        return None

    def addresses(self):
        port = read_props(self.server_dir()).get("server-port", "25565")
        ips = []
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("223.5.5.5", 80))
                ips.append(s.getsockname()[0])
            except Exception:
                pass
            s.close()
        except Exception:
            pass
        bad_vnics = self._host_only_vnic_ips()
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if ip.startswith("127.") or ip.startswith("169.254."):
                    continue
                # 只按「虚拟网卡适配器身份」排除 VMware/VirtualBox/WSL/Hyper-V 地址，不再一刀切排除 172.16-31（校园网常见真实 172 段）
                if ip in bad_vnics:
                    continue
                if ip not in ips:
                    ips.append(ip)
        except Exception:
            pass
        # 默认路由出口 IP 若属于宿主专用虚拟网卡同样不采用（极少见，防御性过滤）
        ips = [ip for ip in ips if ip not in bad_vnics and not ip.startswith("127.") and not ip.startswith("169.254.")]
        # 去掉 VMware/WSL 等虚拟网卡常见的 *.*.*.1 地址（真实主机地址很少以 .1 结尾）
        if len(ips) > 1:
            real = [ip for ip in ips if not ip.endswith(".1")]
            if real:
                ips = real
        # 虚拟组网网卡（Tailscale / ZeroTier / EasyTier / Radmin 等）：识别后单独标注，方便异地朋友使用
        virtual_map = self._virtual_nic_map()
        out_list = []
        for ip in ips:
            vname = virtual_map.get(ip) or ("Tailscale / 组网" if re.match(r"^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.", ip) else "")
            out_list.append({"ip": ip, "port": int(port), "scope": ("virtual" if vname else "lan"),
                             "net_label": (vname or "局域网直连")})
        # 局域网真实地址排前，组网地址紧随（一键复制时优先给局域网，同时界面单列组网地址）
        out_list.sort(key=lambda x: (0 if x["scope"] == "lan" else 1, 0 if x["ip"].startswith("192.168.124.") else 1, x["ip"]))
        for i, item in enumerate(out_list):
            item["primary"] = (i == 0)
        return out_list[:6]

    def _virtual_nic_map(self):
        """解析 ipconfig 适配器描述（60s 缓存），返回虚拟组网 IP -> 组网工具名映射；失败返回空映射。"""
        now = time.time()
        cache = getattr(self, "_vnic_cache", None)
        if cache and now - cache.get("at", 0) < 60:
            return cache.get("map") or {}
        vmap = {}
        try:
            cp = subprocess.run(["ipconfig", "/all"], capture_output=True, text=True, encoding="mbcs" if os.name == "nt" else "utf-8", errors="replace", timeout=4,
                                creationflags=0x08000000 if os.name == "nt" else 0)
            current_name = ""
            tools = ("tailscale", "zerotier", "easytier", "radmin", "hamachi")
            for line in (cp.stdout or "").splitlines():
                s = line.strip()
                if ":" not in s and s.endswith(":"):
                    current_name = s.rstrip(":").lower()
                    continue
                low = s.lower()
                if any(t in low for t in tools) and ("adapter" in low or "适配器" in low or ":" in s):
                    for tk, label in (("tailscale", "Tailscale 组网"), ("zerotier", "ZeroTier 组网"),
                                      ("easytier", "EasyTier 组网"), ("radmin", "Radmin 组网"), ("hamachi", "Hamachi 组网")):
                        if tk in low:
                            current_name = label
                            break
                m = re.search(r"(\d+\.\d+\.\d+\.\d+)", s)
                if m and current_name:
                    ip = m.group(1)
                    if ip.startswith("169.254.") or ip.startswith("127."):
                        continue
                    # 带虚拟组网工具标识的适配器段才标记，避免误把普通局域网段标为组网
                    if any(t in current_name for t in ("tailscale", "zerotier", "easytier", "radmin", "hamachi")):
                        label = next((lb for t, lb in (("tailscale", "Tailscale 组网"), ("zerotier", "ZeroTier 组网"),
                                                       ("easytier", "EasyTier 组网"), ("radmin", "Radmin 组网"),
                                                       ("hamachi", "Hamachi 组网")) if t in current_name), current_name)
                        vmap[ip] = label
        except Exception:
            pass
        self._vnic_cache = {"at": now, "map": vmap}
        return vmap

    def _host_only_vnic_ips(self):
        """解析 ipconfig /all 的适配器标题，返回 VMware/VirtualBox/WSL/Hyper-V 等宿主虚拟网卡 IP 集合（60s 缓存）。"""
        now = time.time()
        cache = getattr(self, "_host_vnic_cache", None)
        if cache and now - cache.get("at", 0) < 60:
            return cache.get("ips") or set()
        out = set()
        bad_kws = ("vmware", "virtualbox", "vethernet (wsl", "hyper-v", "default switch", "docker", "vethernet (default")
        try:
            cp = subprocess.run(["ipconfig", "/all"], capture_output=True, text=True,
                                encoding="mbcs" if os.name == "nt" else "utf-8", errors="replace", timeout=4,
                                creationflags=0x08000000 if os.name == "nt" else 0)
            cur = ""
            for line in (cp.stdout or "").splitlines():
                if line and not line.startswith((" ", "\t")) and line.rstrip().endswith(":"):
                    cur = line.lower()
                    continue
                if cur and any(k in cur for k in bad_kws):
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
                    if m and "ipv4" in line.lower():
                        out.add(m.group(1))
        except Exception:
            pass
        self._host_vnic_cache = {"at": now, "ips": out}
        return out

    def world_dir(self):
        """解析实际世界目录：优先 server.properties 的 level-name，其次兼容默认 world/。"""
        sd = self.server_dir()
        props = read_props(sd)
        raw = str(props.get("level-name") or "world").strip() or "world"
        if raw in (".", "..") or "/" in raw or "\\" in raw:
            raw = "world"
        w = sd / raw
        if w.exists():
            return w
        legacy = sd / "world"
        if raw != "world" and legacy.exists():
            return legacy
        return w

    def world_info(self):
        w = self.world_dir()
        if not w.exists() or not w.is_dir():
            return {"name": w.name, "exists": False}
        level = w / "level.dat"
        wb = dir_size(w)
        return {
            "name": w.name, "exists": True,
            "size": human_size(wb), "size_bytes": wb,
            "mtime": now_str(level.stat().st_mtime) if level.exists() else None,
        }

    def paths_info(self):
        from .packs import PACK_STAGING
        sd = self.server_dir()
        cm = str(self.inst().get("client_mods_dir") or self.settings().get("client_mods_dir") or "").strip()
        packs_root = ""
        if cm:
            p = Path(cm)
            parts = [x.lower() for x in p.parts]
            if "versions" in parts:
                idx = parts.index("versions")
                packs_root = str(Path(*p.parts[:idx]))
            else:
                packs_root = str(p.parent)
        return {
            "server_dir": str(sd),
            "world_dir": str(self.world_dir()),
            "backups_dir": str(sd / "backups"),
            "mods_dir": str(sd / "mods"),
            "mods_disabled_dir": str(sd / "mods_disabled"),
            "client_mods_dir": cm,
            "packs_root": packs_root or str(Path.home() / "Documents" / "PSL" / "Packs"),
            "pack_staging_dir": str(PACK_STAGING),
        }

    def backups(self):
        bdir = self.server_dir() / "backups"
        out = []
        if bdir.exists():
            for f in sorted(bdir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
                out.append({"name": f.name, "size": human_size(f.stat().st_size),
                            "size_bytes": f.stat().st_size, "mtime": now_str(f.stat().st_mtime)})
        return out

    def _quiesce_flag(self):
        return self.server_dir() / "backup_quiesce.flag"

    def _check_quiesce_flag(self):
        flag = self._quiesce_flag()
        if not flag.exists():
            return
        if self._proc_alive():
            self.auto_save_issue = ("上次在线备份在关闭自动保存期间中断，自动保存可能仍处于关闭状态；"
                                    "当前后端无法发送 save-on，请立即在服务端控制台执行 save-on 或重启服务器")
        else:
            try:
                flag.unlink(missing_ok=True)
            except Exception:
                pass

    @staticmethod
    def _world_fingerprint(world):
        items = []
        for root, dirs, files in os.walk(world):
            dirs.sort()
            files.sort()
            for fn in files:
                if fn == "session.lock":
                    continue
                p = Path(root) / fn
                try:
                    st = p.stat()
                    items.append((str(p.relative_to(world)).replace("\\", "/"), st.st_size, st.st_mtime_ns))
                except OSError:
                    items.append((str(p.relative_to(world)).replace("\\", "/"), -1, -1))
        return tuple(items)

    @staticmethod
    def _log_size(lp):
        try:
            return lp.stat().st_size if lp.exists() else 0
        except Exception:
            return 0

    def _send_and_wait_log(self, command, pattern, timeout):
        """发送控制台命令并只读取命令之后新增的日志，等待确认标记；超时/退出/无 stdin 均失败关闭。"""
        if isinstance(self.proc, _PidOnly) or self.proc is None or self.proc.stdin is None:
            return False, "当前后端无法发送控制台指令（非启动方/无 stdin）"
        lp = self.latest_log()
        off = self._log_size(lp)
        res = self.command(command)
        if not res.get("ok"):
            return False, res.get("error") or "发送命令失败"
        rx = re.compile(pattern, re.I)
        deadline = time.monotonic() + max(0.05, float(timeout))
        while True:
            try:
                if lp.exists():
                    data = lp.read_bytes()
                    if len(data) < off:
                        off = 0
                    m = rx.search(data[off:].decode("utf-8", errors="replace"))
                    if m:
                        return True, m.group(0)
            except Exception:
                pass
            if not self._proc_alive():
                return False, "服务器进程已退出"
            if time.monotonic() >= deadline:
                return False, f"等待日志确认超时（{command}）"
            time.sleep(0.05)

    def _restore_auto_save(self, attempts=3):
        """恢复自动保存：必须发 save-on 并等日志确认；无法确认时保留保护标记并记录 auto_save_issue。"""
        flag = self._quiesce_flag()
        if not self._proc_alive():
            self.auto_save_issue = ""
            try:
                flag.unlink(missing_ok=True)
            except Exception:
                pass
            return True, "进程已退出"
        if isinstance(self.proc, _PidOnly) or self.proc is None or self.proc.stdin is None:
            self.auto_save_issue = ("上次在线备份关闭自动保存后控制台不可用；自动保存可能仍处于关闭状态，"
                                    "请立即在服务端控制台执行 save-on 或重启服务器")
            return False, "无法发送 save-on"
        detail = ""
        for _ in range(max(1, attempts)):
            ok, d = self._send_and_wait_log("save-on", SAVE_ON_RE, min(5.0, self.save_response_timeout))
            if ok:
                self.auto_save_issue = ""
                try:
                    flag.unlink(missing_ok=True)
                except Exception:
                    pass
                return True, d
            detail = d
            if not self._proc_alive():
                self.auto_save_issue = ""
                try:
                    flag.unlink(missing_ok=True)
                except Exception:
                    pass
                return True, "进程已退出"
        self.auto_save_issue = (f"{now_str()} 无法确认自动保存已恢复（save-on 未确认：{detail}）；"
                                "服务端可能仍处于自动保存关闭状态，请立即在控制台发送 save-on 或停止/重启服务器")
        return False, detail

    def _auto_save_issue_hint(self, save_on_ok):
        if save_on_ok or not self.auto_save_issue:
            return ""
        return "；且自动保存可能仍处于关闭状态，请立即在控制台发送 save-on 或停止/重启服务器"

    @_op_guarded("backup")
    def create_backup(self, tag="manual"):
        if self.restore_issue:
            return {"ok": False, "code": "restore_recovery", "error": self._restore_issue_msg()}
        self._refresh()
        sd = self.server_dir()
        world = self.world_dir()
        if not world.exists() or not world.is_dir():
            return {"ok": False, "error": f"世界目录不存在：{world.name}"}
        online = self.is_running()
        if online:
            if self.status != "running":
                return {"ok": False, "code": "online_backup_refused",
                        "error": "服务器正在启动/停止中，无法确认保存状态，已拒绝在线备份；请等待状态稳定或停止服务器后备份"}
            if isinstance(self.proc, _PidOnly) or self.proc is None or self.proc.stdin is None:
                return {"ok": False, "code": "online_backup_unsupported",
                        "error": "当前后端不是服务端启动方或控制台 stdin 不可用，无法发送 save-off/save-all flush/save-on 并确认保存状态；"
                                 "为避免不一致快照，已拒绝在线备份。请先停止服务器再备份，或正常重启服务端"}
            if self.auto_save_issue:
                ok_rs, detail_rs = self._restore_auto_save(attempts=2)
                if not ok_rs:
                    return {"ok": False, "code": "auto_save_off",
                            "error": f"自动保存可能仍处于关闭状态（{self.auto_save_issue}）；重新启用失败：{detail_rs}。"
                                     "请先在控制台发送 save-on 或重启服务器"}
        bdir = sd / "backups"
        bdir.mkdir(exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        if tag == "auto":
            prefix = "auto"
        elif tag == "pre-restore":
            prefix = "pre-restore"
        else:
            prefix = "backup"
        base = f"{prefix}-{ts}"
        name = base + ".zip"
        n = 1
        while (bdir / name).exists():
            name = f"{base}-{n}.zip"
            n += 1
        tmp = bdir / (name + ".part")
        n = 0
        touched_auto_save = False
        try:
            if online:
                flag = self._quiesce_flag()
                try:
                    with open(flag, "w", encoding="utf-8") as f:
                        f.write(f"{now_str()} {name}\n")
                        f.flush()
                        os.fsync(f.fileno())
                except Exception as e:
                    return {"ok": False, "code": "online_backup_refused",
                            "error": f"无法写入在线备份保护标记，已拒绝在线备份：{e}"}
                touched_auto_save = True
                ok, detail = self._send_and_wait_log("save-off", SAVE_OFF_RE, min(5.0, self.save_response_timeout))
                if not ok:
                    rs_ok, _ = self._restore_auto_save(attempts=2)
                    return {"ok": False, "code": "quiesce_failed",
                            "error": f"无法确认服务端已关闭自动保存（{detail}）；已放弃本次在线备份"
                                     + self._auto_save_issue_hint(rs_ok)}
                ok, detail = self._send_and_wait_log("save-all flush", SAVE_ALL_RE, self.save_response_timeout)
                if not ok:
                    rs_ok, _ = self._restore_auto_save(attempts=2)
                    return {"ok": False, "code": "quiesce_failed",
                            "error": f"无法确认服务端已完成保存刷新（{detail}）；已放弃本次在线备份"
                                     + self._auto_save_issue_hint(rs_ok)}
                fp_before = self._world_fingerprint(world)
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                for root, dirs, files in os.walk(world):
                    dirs.sort()
                    files.sort()
                    for fn in files:
                        if fn == "session.lock":
                            continue
                        fp = Path(root) / fn
                        z.write(fp, "world/" + str(fp.relative_to(world)).replace("\\", "/"))
                        n += 1
            if online:
                fp_after = self._world_fingerprint(world)
                if fp_after != fp_before:
                    rs_ok, _ = self._restore_auto_save(attempts=3)
                    return {"ok": False, "code": "inconsistent_snapshot",
                            "error": "服务端在备份期间仍改写了世界文件（save-off 可能未生效/模组仍在写盘），已丢弃本次在线备份"
                                     + self._auto_save_issue_hint(rs_ok)}
                rs_ok, detail = self._restore_auto_save(attempts=3)
                if not rs_ok:
                    return {"ok": False, "code": "auto_save_restore_failed",
                            "error": f"备份数据已生成但无法确认自动保存恢复（{detail}），已丢弃本次备份；"
                                     "服务端可能仍处于自动保存关闭状态，请立即在控制台执行 save-on 或停止/重启服务器"}
            tmp.replace(bdir / name)
            return {"ok": True, "name": name, "files": n, "size": human_size((bdir / name).stat().st_size),
                    "mode": "online_quiesced" if online else "offline"}
        except Exception as e:
            extra = ""
            if touched_auto_save:
                rs_ok, _ = self._restore_auto_save(attempts=3)
                extra = self._auto_save_issue_hint(rs_ok)
            return {"ok": False, "error": f"备份失败：{e}{extra}"}
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass

    def _protections(self, bdir):
        return sorted(bdir.glob("pre-restore-*.zip"), key=lambda x: (x.stat().st_mtime, x.name))

    def _prune_protections(self, bdir, keep=3, protected=()):
        """仅在整个恢复事务成功后调用；源 ZIP 与本次新建保护点永不清理。"""
        pres = self._protections(bdir)
        keep_names = {n for n in protected if n}
        victims = [p for p in pres if p.name not in keep_names]
        while len(pres) > keep and victims:
            v = victims.pop(0)
            try:
                v.unlink()
                pres.remove(v)
            except Exception:
                pass

    def _write_restore_journal(self, sd, data):
        """持久化恢复事务日志：同目录临时文件 + fsync + os.replace；失败抛异常，绝不吞掉。"""
        p = Path(sd) / "restore_journal.json"
        tmp = p.with_name(p.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(data, ensure_ascii=False, indent=2))
                f.flush()
                os.fsync(f.fileno())
            os.replace(str(tmp), str(p))
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass

    @staticmethod
    def _safe_extract_zip(zp, dest):
        """解压备份 ZIP 到临时目录，拒绝绝对路径与 .. 越界条目。"""
        root = dest.resolve()
        with zipfile.ZipFile(zp) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/")
                norm = Path(name)
                if norm.is_absolute() or ".." in norm.parts or (len(name) > 1 and name[1] == ":"):
                    raise ValueError(f"ZIP 包含非法路径：{info.filename}")
                target = (root / norm).resolve()
                try:
                    target.relative_to(root)
                except ValueError:
                    raise ValueError(f"ZIP 包含越界路径：{info.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as srcf, open(target, "wb") as outf:
                    shutil.copyfileobj(srcf, outf)

    def _recover_restore_journal(self):
        """启动时处理上次中断的恢复事务：可确定则回滚/完成清理；不确定则标记并阻止危险操作。"""
        sd = self.server_dir()
        jp = sd / "restore_journal.json"
        if not jp.exists():
            return
        try:
            journal = json.loads(jp.read_text(encoding="utf-8"))
            if not isinstance(journal, dict):
                raise ValueError("恢复日志顶层不是对象")
        except Exception as e:
            self.restore_issue = {"reason": f"恢复日志无法解析：{e}", "journal": str(jp), "phase": ""}
            return

        def _sub(name):
            if not name:
                return None
            raw = str(name)
            if raw in (".", "..") or "/" in raw or "\\" in raw or Path(raw).is_absolute():
                raise ValueError(f"恢复日志包含非法路径：{raw}")
            p = sd / raw
            try:
                p.resolve().relative_to(sd.resolve())
            except Exception:
                raise ValueError(f"恢复日志路径越界：{raw}")
            return p

        try:
            old = _sub(journal.get("old"))
            tmpd = _sub(journal.get("tmp"))
        except Exception as e:
            self.restore_issue = {"reason": str(e), "journal": str(jp), "phase": str(journal.get("phase") or "")}
            return
        self._refresh()
        if self._proc_alive() or self.status in ("starting", "running", "stopping"):
            self.restore_issue = {"reason": "检测到未完成的恢复日志，但当前有服务器进程在运行；请先停止服务器并人工核对",
                                  "journal": str(jp), "phase": str(journal.get("phase") or "")}
            return
        world = self.world_dir()
        phase = str(journal.get("phase") or "")
        src = (tmpd / "world") if tmpd else None
        world_exists = world.exists()
        old_exists = bool(old and old.exists())
        tmp_has_world = bool(src and src.exists())
        action = None
        if world_exists and not tmp_has_world and (old_exists or phase in ("old_moved", "new_moved")):
            action = "completed"
        elif old_exists and not world_exists:
            try:
                old.rename(world)
            except Exception as e:
                self.restore_issue = {"reason": f"自动回滚旧世界失败：{e}；旧世界仍保留在 {old}",
                                      "journal": str(jp), "phase": phase}
                return
            action = "rolled_back"
        elif phase == "prepared" and world_exists and not old_exists:
            action = "noop"
        else:
            self.restore_issue = {
                "reason": f"恢复中断状态不明确（phase={phase}, world={world_exists}, old={old_exists}, tmp_world={tmp_has_world}），未自动改动任何文件，请人工处理",
                "journal": str(jp), "phase": phase}
            return
        if tmpd and tmpd.exists():
            shutil.rmtree(tmpd, ignore_errors=True)
        try:
            jp.unlink(missing_ok=True)
        except Exception as e:
            self.restore_issue = {"reason": f"恢复日志清理失败：{e}", "journal": str(jp), "phase": phase}
            return
        self.restore_recovery = f"{now_str()} 已处理上次中断的恢复事务：{action}（源：{journal.get('source') or '未知'}）"
        self.restore_issue = None

    @_op_guarded("restore")
    def restore_backup(self, name):
        self._refresh()
        if self.restore_issue:
            return {"ok": False, "code": "restore_recovery", "error": self._restore_issue_msg()}
        if self.is_running():
            return {"ok": False, "error": "请先停止服务器再恢复备份"}
        bdir = self.server_dir() / "backups"
        zp = bdir / Path(name).name
        if not zp.exists() or not zp.is_file():
            return {"ok": False, "error": "备份文件不存在"}
        sd = self.server_dir()
        world = self.world_dir()
        tmpd = Path(tempfile.mkdtemp(prefix="_restore_tmp_", dir=str(sd)))
        journal_path = sd / "restore_journal.json"
        keep_tmp = False
        try:
            # 1) 先把源备份完整解压到唯一临时目录并校验，期间不创建/删除/移动任何现有数据
            try:
                self._safe_extract_zip(zp, tmpd)
            except Exception as e:
                return {"ok": False, "error": f"备份包无效或解压失败，未改动当前世界：{e}"}
            src = tmpd / "world"
            if not src.exists() or not src.is_dir():
                return {"ok": False, "error": "备份内容不含 world/ 目录，未改动当前世界"}
            # 2) 保护点：当前世界存在时先备份；失败则取消恢复
            protection = None
            if world.exists():
                prot = self.create_backup(tag="pre-restore")
                if not prot.get("ok"):
                    return {"ok": False, "error": f"恢复前自动保护点创建失败，已取消恢复：{prot.get('error')}"}
                protection = prot.get("name")
            # 3) 事务日志必须在任何破坏性 rename 前可靠写盘；失败则中止
            old = None
            world_exists = world.exists()
            if world_exists:
                base = "world_old_" + time.strftime("%Y%m%d-%H%M%S")
                old = sd / base
                n = 1
                while old.exists():
                    old = sd / (base + f"-{n}")
                    n += 1
            journal = {"started": now_str(), "source": zp.name, "protection": protection,
                       "old": old.name if old else None, "tmp": tmpd.name, "phase": "prepared"}
            try:
                self._write_restore_journal(sd, journal)
            except Exception as e:
                return {"ok": False, "error": f"恢复事务日志写入失败，已中止且未改动当前世界：{e}"}
            # 4) 破坏性 rename：world -> world_old；临时解压内容 -> world；失败则回滚
            try:
                if world_exists:
                    world.rename(old)
                    journal.update(phase="old_moved")
                    self._write_restore_journal(sd, journal)
                src.rename(world)
            except Exception as e:
                rb_err = None
                try:
                    if old is not None and old.exists():
                        if not world.exists():
                            old.rename(world)
                        else:
                            rb_err = "回滚时 world 与旧世界同时存在，拒绝覆盖"
                except Exception as e2:
                    rb_err = str(e2)
                if rb_err:
                    keep_tmp = True
                    journal.update(phase="rollback_failed", error=f"{e}; rollback: {rb_err}")
                    try:
                        self._write_restore_journal(sd, journal)
                    except Exception:
                        pass
                    return {"ok": False,
                            "error": f"恢复失败且自动回滚未完成：{e}；回滚错误：{rb_err}。"
                                     f"原世界保留在 {old}，新解压内容保留在 {tmpd}，详见 {journal_path}"}
                try:
                    journal_path.unlink(missing_ok=True)
                except Exception:
                    pass
                return {"ok": False, "error": f"恢复失败，已还原原世界：{e}"}
            # 5) 数据已切换完成：后续日志/清理失败不回滚世界，由重启恢复逻辑按文件状态收尾
            try:
                journal.update(phase="new_moved")
                self._write_restore_journal(sd, journal)
            except Exception:
                pass
            try:
                journal_path.unlink(missing_ok=True)
            except Exception:
                pass
            shutil.rmtree(tmpd, ignore_errors=True)
            tmpd = None
            protected = {protection or "", zp.name if zp.name.startswith("pre-restore-") else ""}
            self._prune_protections(bdir, keep=3, protected=protected)
            return {"ok": True, "protection_backup": protection}
        finally:
            if tmpd is not None and not keep_tmp and tmpd.exists():
                shutil.rmtree(tmpd, ignore_errors=True)

    @_op_guarded("delete_backup")
    def delete_backup(self, name):
        if self.restore_issue:
            return {"ok": False, "code": "restore_recovery", "error": self._restore_issue_msg()}
        zp = self.server_dir() / "backups" / Path(name).name
        if zp.exists():
            try:
                zp.unlink()
            except Exception as e:
                return {"ok": False, "error": str(e)}
        return {"ok": True}

    def mods(self):
        s = self.settings()
        inst = self.inst()
        sd = self.server_dir()
        sm = sd / "mods"
        dis = sd / "mods_disabled"
        cm = Path(inst.get("client_mods_dir") or s.get("client_mods_dir", ""))
        sn = {p.name: p.stat().st_size for p in sm.glob("*.jar")} if sm.exists() else {}
        cn = {p.name: p.stat().st_size for p in cm.glob("*.jar")} if cm.exists() else {}
        only_c = sorted(n for n in cn if n not in sn)
        only_s = sorted(n for n in sn if n not in cn)
        diff_size = sorted(n for n in cn if n in sn and cn[n] != sn[n])
        dis_files = sorted(dis.glob("*.jar"), key=lambda x: x.name.lower()) if dis.exists() else []
        dis_sig = tuple((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in dis_files)
        cache_key = (str(sm), str(cm), tuple((k, sn[k]) for k in sorted(sn)),
                     tuple((k, cn[k]) for k in sorted(cn)), dis_sig)
        cache = getattr(self, "_mods_full_cache", None)
        if cache and cache.get("key") == cache_key and time.time() - cache.get("at", 0) < 8:
            return cache.get("data")
        entries = []
        for n in sorted(set(sn) | set(cn)):
            in_s, in_c = n in sn, n in cn
            st = "both" if (in_s and in_c and sn[n] == cn[n]) else ("size_diff" if (in_s and in_c) else ("only_server" if in_s else "only_client"))
            meta = _read_jar_meta(sm / n) if in_s else _read_jar_meta(cm / n)
            entries.append({
                "name": n, "server_name": n if in_s else "", "client_name": n if in_c else "",
                "size_kb": max(1, round((sn.get(n) or cn.get(n) or 0) / 1024)),
                "state": st, "disabled": False, **meta,
            })
        disabled = []
        for p in dis_files:
            disabled.append({"name": p.name, "server_name": p.name, "client_name": "",
                             "size_kb": max(1, round(p.stat().st_size / 1024)),
                             "state": "disabled", "disabled": True, **_read_jar_meta(p)})
        out = {
            "server_count": len(sn), "client_count": len(cn),
            "server_dir": str(sm), "client_dir": str(cm), "disabled_dir": str(dis),
            "client_exists": cm.exists(), "server_exists": sm.exists(),
            "only_client": only_c, "only_server": only_s, "size_diff": diff_size,
            "common": len(set(cn) & set(sn)),
            "server_list": [{"name": n, "kb": max(1, round(sn[n] / 1024))} for n in sorted(sn)],
            "client_list": [{"name": n, "kb": max(1, round(cn[n] / 1024))} for n in sorted(cn)],
            "client_mod_risks": [n for n in sorted(sn)
                                 if any(h in n.lower() for h in CLIENT_MOD_HINTS)],
            "entries": entries, "disabled_entries": disabled,
        }
        self._mods_full_cache = {"key": cache_key, "at": time.time(), "data": out}
        return out

    @_op_guarded("mods_restore")
    def restore_mods_from_disabled(self, names):
        """将 mods_disabled 中的指定 .jar 移回 mods（启用模组；不覆盖，运行中拒绝）。"""
        if not isinstance(names, list):
            return {"ok": False, "error": "参数错误：names 必须是数组"}
        self._refresh()
        if self._proc_alive() or self.status in ("starting", "running", "stopping"):
            return {"ok": False, "error": "服务器正在运行/停止中，不能启用模组；请先停止服务器"}
        mods = self.server_dir() / "mods"
        dis = self.server_dir() / "mods_disabled"
        valid = []
        for raw in names:
            n = str(raw or "")
            if not n.lower().endswith(".jar") or Path(n).name != n or "/" in n or "\\" in n:
                return {"ok": False, "error": f"非法文件名：{n}"}
            if not (dis / n).exists():
                return {"ok": False, "error": f"已禁用目录中没有该模组：{n}"}
            if n not in valid:
                valid.append(n)
        if not valid:
            return {"ok": False, "error": "未选择要启用的模组"}
        conflicts = [n for n in valid if (mods / n).exists()]
        if conflicts:
            return {"ok": False, "error": "mods 中已存在同名文件，未移动任何文件：" + "、".join(conflicts)}
        moved = []
        try:
            mods.mkdir(exist_ok=True)
            for n in valid:
                shutil.move(str(dis / n), str(mods / n))
                moved.append(n)
        except Exception as e:
            return {"ok": False, "error": f"移动失败：{e}", "moved": moved}
        return {"ok": True, "moved": moved, "mods_dir": str(mods)}

    @_op_guarded("mods_disable")
    def move_mods_to_disabled(self, names):
        """将指定 .jar 从 mods 移到 mods_disabled（不删除、不覆盖；服务器运行中拒绝）。"""
        if not isinstance(names, list):
            return {"ok": False, "error": "参数错误：names 必须是数组"}
        self._refresh()
        if self._proc_alive() or self.status in ("starting", "running", "stopping"):
            return {"ok": False, "error": "服务器正在运行/停止中，不能移动模组；请先停止服务器"}
        mods = self.server_dir() / "mods"
        dis = self.server_dir() / "mods_disabled"
        valid = []
        for raw in names:
            n = str(raw or "")
            if not n.lower().endswith(".jar") or Path(n).name != n or "/" in n or "\\" in n or n in (".", ".."):
                return {"ok": False, "error": f"非法文件名：{n}"}
            if not (mods / n).exists():
                return {"ok": False, "error": f"模组不存在：{n}"}
            if n not in valid:
                valid.append(n)
        if not valid:
            return {"ok": False, "error": "未选择要移出的模组"}
        conflicts = [n for n in valid if (dis / n).exists()]
        if conflicts:
            return {"ok": False, "error": "mods_disabled 中已存在同名文件，未移动任何文件：" + "、".join(conflicts)}
        moved = []
        try:
            dis.mkdir(exist_ok=True)
            for n in valid:
                shutil.move(str(mods / n), str(dis / n))
                moved.append(n)
        except Exception as e:
            return {"ok": False, "error": f"移动失败：{e}", "moved": moved}
        return {"ok": True, "moved": moved, "disabled_dir": str(dis)}

    # ---------- players / ops / whitelist / console ----------
    def _jload(self, name, default):
        p = self.server_dir() / name
        if not p.exists():
            return default
        try:
            val = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(default, list) and not isinstance(val, list):
                return default
            if isinstance(default, dict) and not isinstance(val, dict):
                return default
            return val
        except Exception:
            return default

    def _jsave(self, name, data):
        _atomic_write_text(self.server_dir() / name, json.dumps(data, ensure_ascii=False, indent=2))

    @staticmethod
    def _offline_uuid(name):
        import uuid as _uuid, hashlib as _hl
        d = bytearray(_hl.md5(("OfflinePlayer:" + name).encode("utf-8")).digest())
        d[6] = (d[6] & 0x0f) | 0x30
        d[8] = (d[8] & 0x3f) | 0x80
        return str(_uuid.UUID(bytes=bytes(d)))

    @staticmethod
    def _mojang_uuid(name):
        """向 Mojang 官方查询正版 Java 版 UUID，返回 (uuid, error)。
        仅限 https://api.mojang.com、超时 4 秒、响应上限 8KB、禁止跳到其它域名。"""
        import urllib.request, urllib.error, urllib.parse, uuid as _uuid
        u = "https://api.mojang.com/users/profiles/minecraft/" + urllib.parse.quote(name, safe="")

        class _OnlyMojangRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                pu = urllib.parse.urlparse(newurl)
                if pu.scheme != "https" or (pu.hostname or "").lower() != "api.mojang.com" or pu.username or pu.password:
                    return None
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        def _once(use_proxy):
            op = urllib.request.build_opener(
                urllib.request.ProxyHandler() if use_proxy else urllib.request.ProxyHandler({}),
                _OnlyMojangRedirect(),
            )
            req = urllib.request.Request(u, headers={"User-Agent": "PSL/1.0"})
            with op.open(req, timeout=4) as r:
                if int(getattr(r, "status", 200) or 200) == 204:
                    return None, "not_found"
                body = r.read(8192)
            j = json.loads(body.decode("utf-8", errors="replace"))
            uid = str((j or {}).get("id") or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{32}", uid):
                return None, "bad_response"
            if j.get("name") and str(j.get("name")).lower() != name.lower():
                return None, "name_mismatch"
            return str(_uuid.UUID(hex=uid)), None

        last = "网络异常"
        for use_proxy in (False, True):
            try:
                uid, err = _once(use_proxy)
                if uid:
                    return uid, None
                if err == "not_found":
                    return None, f"正版库中找不到名为 {name} 的 Java 版账号，请核对游戏 ID 拼写（离线玩家请先把服务器改为离线模式）"
                last = "返回内容异常"
            except urllib.error.HTTPError as he:
                if he.code in (204, 404):
                    return None, f"正版库中找不到名为 {name} 的 Java 版账号，请核对游戏 ID 拼写（离线玩家请先把服务器改为离线模式）"
                last = f"HTTP {he.code}"
            except Exception as e:
                last = str(e)[:60] or type(e).__name__
        return None, (f"暂时无法向 Mojang 官方确认 {name} 的正版 UUID（{last}）。为避免写错 UUID 导致朋友仍进不来，"
                      "本次未写入名单，请稍后重试或让对方先进服一次后再操作")

    def _resolve_whitelist_uuid(self, name):
        for u in self._jload("usercache.json", []):
            if isinstance(u, dict) and str(u.get("name") or "").lower() == name.lower() and u.get("uuid"):
                return str(u["uuid"]), None
        online = str(read_props(self.server_dir()).get("online-mode", "true")).lower() == "true"
        if not online:
            return self._offline_uuid(name), None
        uid, err = self._mojang_uuid(name)
        if err and "未写入" not in err:
            err = f"{err}（本次未写入名单）"
        return uid, err

    def uuid_for(self, name):
        uid, _ = self._resolve_whitelist_uuid(name)
        return uid or self._offline_uuid(name)

    @staticmethod
    def _valid_mc_name(name):
        return bool(re.fullmatch(r"[A-Za-z0-9_]{1,16}", name or ""))

    def toggle_op(self, name):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "缺少玩家名"}
        if not self._valid_mc_name(name):
            return {"ok": False, "error": "游戏 ID 只能由字母、数字和下划线组成（1–16 位），请填朋友 MC 启动器里的名字"}
        ops = self._jload("ops.json", [])
        hit = None
        for o in ops:
            if isinstance(o, dict) and str(o.get("name") or "").lower() == name.lower():
                hit = o
                break
        running = bool(self.is_running())
        if hit is not None:
            ops.remove(hit)
            self._jsave("ops.json", ops)
            hot = False
            if running:
                r = self.command(f"deop {name}")
                hot = bool(isinstance(r, dict) and r.get("ok"))
            msg = f"{name} 已撤销 OP（已即时生效）" if hot else f"{name} 已撤销 OP（重启服务器生效）"
            return {"ok": True, "op": False, "reloaded": hot, "msg": msg}
        uid, err = self._resolve_whitelist_uuid(name)
        if err or not uid:
            return {"ok": False, "error": err or f"无法确认 {name} 的玩家 UUID"}
        ops.append({"uuid": uid, "name": name, "level": 4, "bypassesPlayerLimit": False})
        self._jsave("ops.json", ops)
        hot = False
        if running:
            r = self.command(f"op {name}")
            hot = bool(isinstance(r, dict) and r.get("ok"))
        msg = f"{name} 已设为 OP（已即时生效）" if hot else f"{name} 已设为 OP（重启服务器生效）"
        return {"ok": True, "op": True, "reloaded": hot, "msg": msg}

    def add_whitelist(self, name):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "请先输入玩家游戏 ID"}
        if not self._valid_mc_name(name):
            return {"ok": False, "error": "游戏 ID 只能由字母、数字和下划线组成（1–16 位），请填朋友 MC 启动器里的名字，别填 QQ 昵称"}
        wl = self._jload("whitelist.json", [])
        if any(isinstance(w, dict) and str(w.get("name") or "").lower() == name.lower() for w in wl):
            return {"ok": False, "already": True, "error": f"{name} 已在白名单中"}
        uid, err = self._resolve_whitelist_uuid(name)
        if err or not uid:
            return {"ok": False, "error": err or f"无法确认 {name} 的玩家 UUID"}
        wl.append({"uuid": uid, "name": name})
        self._jsave("whitelist.json", wl)
        # 运行中的 MC 服务端不会自动重读 whitelist.json，必须发 whitelist reload 才能真正让朋友进来
        running = bool(self.is_running())
        hot = False
        if running:
            r = self.command("whitelist reload")
            hot = bool(isinstance(r, dict) and r.get("ok"))
        wl_on = str(read_props(self.server_dir()).get("white-list", "false")).lower() == "true"
        if not wl_on:
            msg = f"{name} 已写入白名单文件，但当前 white-list=false（白名单未开启），需在「服务器规则」开启 white-list 后才会拦人/放行名单成员"
        elif hot:
            msg = f"{name} 已加入白名单并即时生效（已执行 whitelist reload，无需重启）"
        elif running:
            msg = f"{name} 已写入白名单文件；当前服务端未接受控制台重载指令（可能不是由本软件启动），重启服务器后生效"
        else:
            msg = f"{name} 已写入白名单文件，服务器下次启动时自动生效"
        return {"ok": True, "reloaded": hot, "msg": msg}

    def command(self, cmd):
        cmd = (cmd or "").strip()
        if not cmd:
            return {"ok": False, "error": "空指令"}
        if "\r" in cmd or "\n" in cmd:
            return {"ok": False, "error": "控制台指令不能包含换行（一次只能发送一条指令）"}
        if cmd.startswith("/"):
            cmd = cmd[1:].strip()
        if not cmd:
            return {"ok": False, "error": "空指令"}
        with self.lock:
            self._refresh()
            if not self._proc_alive():
                return {"ok": False, "error": "服务器未运行"}
            if isinstance(self.proc, _PidOnly) or self.proc.stdin is None:
                return {"ok": False, "error": "当前后端不是启动方，无法发送控制台指令（重启服务器后可恢复）"}
            try:
                self.proc.stdin.write((cmd + "\n").encode("utf-8"))
                self.proc.stdin.flush()
                return {"ok": True}
            except Exception as e:
                return {"ok": False, "error": f"发送失败：{e}"}

    @staticmethod
    def _read_tail_bytes(p, max_bytes):
        with open(p, "rb") as f:
            f.seek(0, os.SEEK_END)
            sz = f.tell()
            f.seek(max(0, sz - max_bytes), os.SEEK_SET)
            raw = f.read(max_bytes)
        if sz > max_bytes and b"\n" in raw:
            raw = raw.split(b"\n", 1)[1]
        return raw

    def players(self):
        sd = self.server_dir()
        def jload(name):
            p = sd / name
            if not p.exists():
                return []
            try:
                val = json.loads(p.read_text(encoding="utf-8"))
                return [x for x in val if isinstance(x, dict)] if isinstance(val, list) else []
            except Exception:
                return []
        cache = jload("usercache.json")
        ops_map = {str(x.get("name") or "").lower(): str(x.get("name")) for x in jload("ops.json") if x.get("name")}
        wl_map = {str(x.get("name") or "").lower(): str(x.get("name")) for x in jload("whitelist.json") if x.get("name")}
        online = {}
        try:
            txt = self._read_tail_bytes(self.latest_log(), 1024 * 1024).decode("utf-8", errors="ignore")
            for m in re.finditer(r"([A-Za-z0-9_]{1,16}) (joined|left) the game", txt):
                k = m.group(1).lower()
                if m.group(2) == "joined":
                    online[k] = m.group(1)
                else:
                    online.pop(k, None)
            for m in re.finditer(r"([A-Za-z0-9_]{1,16}) lost connection", txt):
                online.pop(m.group(1).lower(), None)
        except Exception:
            pass
        seen = {}
        for u in cache:
            n = u.get("name")
            if n:
                k = str(n).lower()
                seen[k] = {"name": str(n), "online": k in online,
                           "op": k in ops_map, "whitelist": k in wl_map}
        extra_names = {str(x) for x in list(ops_map.values()) + list(wl_map.values()) + list(online.values())}
        for n in sorted(extra_names):
            k = n.lower()
            if k not in seen:
                seen[k] = {"name": n, "online": k in online, "op": k in ops_map, "whitelist": k in wl_map}
        arr = sorted(seen.values(), key=lambda x: (not x["online"], not x["op"], x["name"].lower()))
        return arr

    def logs(self, lines=400):
        lp = self.latest_log()
        cap = self.log_path
        text = ""
        src = None
        try:
            if lp.exists() and (cap.exists() is False or lp.stat().st_mtime >= cap.stat().st_mtime or self.is_running()):
                src = lp
                raw = self._read_tail_bytes(lp, 200000)
                text = raw.decode("utf-8", errors="replace")
            elif cap.exists():
                src = cap
                text = self._read_tail_bytes(cap, 200000).decode("utf-8", errors="replace")
        except Exception as e:
            text = f"(读取日志失败: {e})"
        ls = text.splitlines()
        tail_ls = ls[-lines:]
        meta = build_log_meta(
            tail_ls, exit_code=self.exit_code, last_error=self.last_error,
            diag=(self.diagnose_failure() if not self.is_running() else None),
        )
        meta["source"] = str(src or "")
        return {"lines": tail_ls, "total": len(ls), "source": str(src or ""), "meta": meta}

    def java_info(self):
        """探测全局 Java 路径（.exe 才执行 java -version；60s 缓存），并与实例 MC 版本所需主版本比较。"""
        s = self.settings()
        jp = (s.get("java_path") or "").strip() or _auto_find_java()
        inst = self.inst()
        mc = inst.get("mc") or ""
        cache = getattr(self, "_java_cache", None)
        if cache and cache.get("path") == jp and cache.get("mc") == mc and time.time() - cache.get("at", 0) < 60:
            return cache.get("info")
        from .packs import _java_probe, _required_java
        need = _required_java(mc)
        if not jp:
            probe = {"status": "unconfigured", "detail": "未配置 Java 路径"}
        elif Path(jp).suffix.lower() != ".exe":
            probe = {"status": "unknown", "detail": "路径不是 .exe，未执行 java -version 探测"}
        else:
            probe = _java_probe(jp)
        major = probe.get("major")
        match = None
        if probe.get("status") == "ok" and need and major:
            match = major >= need
        info = {"path": jp, "status": probe.get("status"), "version": probe.get("version"),
                "major": major, "required_major": need, "match": match,
                "detail": probe.get("detail", "")}
        self._java_cache = {"path": jp, "mc": mc, "at": time.time(), "info": info}
        return info

    def jvm_args_info(self):
        inst = self.inst()
        # 启动时本客户端使用专门生成的 mcsc_jvm_args.txt，不改写用户自己的 user_jvm_args.txt。
        f = self.server_dir() / "mcsc_jvm_args.txt"
        expected = None
        if str(inst.get("mem_mode") or "") == "manual":
            try:
                expected = int(inst.get("mem_gb") or 0) or None
            except Exception:
                expected = None
        if not f.exists():
            return {"exists": False, "xmx_gb": None, "expected_gb": expected, "mismatch": False}
        try:
            txt = f.read_text(encoding="utf-8", errors="replace")[:4000]
        except Exception:
            txt = ""
        m = re.search(r"-Xmx(\d+)([gGmM])", txt)
        xmx = None
        if m:
            val = int(m.group(1))
            xmx = round(val / 1024, 2) if m.group(2).lower() == "m" else float(val)
        mismatch = bool(xmx is not None and expected is not None and abs(xmx - expected) >= 0.5)
        return {"exists": True, "xmx_gb": xmx, "expected_gb": expected, "mismatch": mismatch}

    def eula_info(self):
        f = self.server_dir() / "eula.txt"
        if not f.exists():
            return {"exists": False, "accepted": False}
        try:
            txt = f.read_text(encoding="utf-8", errors="replace")[:2000]
        except Exception:
            txt = ""
        return {"exists": True, "accepted": bool(re.search(r"^\s*eula\s*=\s*true\b", txt, re.I | re.M))}

    @_op_guarded("accept_eula")
    def accept_eula(self):
        """显式同意 EULA：仅在用户通过界面确认并调用时写入 eula=true（保留其它行）。"""
        sd = self.server_dir()
        if not sd.exists():
            return {"ok": False, "error": f"服务端目录不存在：{sd}"}
        f = sd / "eula.txt"
        old = ""
        if f.exists():
            try:
                old = f.read_text(encoding="utf-8", errors="replace")
            except Exception:
                old = ""
        if re.search(r"^\s*eula\s*=\s*true\b", old, re.I | re.M):
            return {"ok": True, "already": True, "eula": self.eula_info()}
        if re.search(r"^\s*eula\s*=", old, re.I | re.M):
            new = re.sub(r"^\s*eula\s*=.*$", "eula=true", old, count=1, flags=re.I | re.M)
        else:
            new = (old.rstrip("\n") + "\n" if old.strip() else "") + "eula=true\n"
        try:
            f.write_text(new, encoding="utf-8")
        except Exception as e:
            return {"ok": False, "error": f"写入 eula.txt 失败：{e}"}
        return {"ok": True, "already": False, "eula": self.eula_info()}

    def disk_info(self):
        sd = self.server_dir()
        probe = sd if sd.exists() else sd.parent
        try:
            u = shutil.disk_usage(str(probe))
            return {"free_gb": round(u.free / (1024 ** 3), 1), "total_gb": round(u.total / (1024 ** 3), 1)}
        except Exception:
            return None

    def port_info(self, port=None):
        """探测端口监听与占用者（非阻塞 connect + select 短超时 + 短 TTL 缓存，避免每次状态轮询阻塞 ~260ms）。"""
        try:
            if port is None:
                port = int(read_props(self.server_dir()).get("server-port") or 25565)
            port = int(port)
        except Exception:
            return {"listening": None, "port": None, "pid": None, "process": "",
                    "is_self": False, "is_java": False}
        cache = getattr(self, "_port_info_cache", None)
        if cache is None:
            cache = self._port_info_cache = {}
        now = time.time()
        hit = cache.get(port)
        if hit:
            ttl = 3.0 if hit["info"].get("listening") else 1.0
            if now - hit["at"] < ttl:
                info = dict(hit["info"])
                own = self.proc.pid if self.proc is not None else None
                info["is_self"] = bool(own and info.get("pid") and info["pid"] == own)
                return info
        info = {"listening": False, "port": port, "pid": None, "process": "",
                "is_self": False, "is_java": False}
        ok_listen = False
        try:
            sk = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sk.setblocking(False)
            try:
                rc0 = sk.connect_ex(("127.0.0.1", port))
                if rc0 == 0:
                    ok_listen = True
                else:
                    # 非阻塞 connect 在 ECONNREFUSED 时可由 select 立即返回可写；被过滤丢包时最多等 60ms
                    _, w, x = select.select([], [sk], [sk], 0.06)
                    if w or x:
                        err = sk.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                        ok_listen = (err == 0)
            finally:
                sk.close()
        except Exception:
            info["listening"] = None
            cache[port] = {"at": now, "info": dict(info)}
            return info
        if not ok_listen:
            cache[port] = {"at": now, "info": dict(info)}
            return info
        info["listening"] = True
        info["listening"] = True
        if os.name != "nt":
            return info
        pid = None
        try:
            # 中文 Windows 的 netstat/tasklist 输出为本地代码页（GBK），不能按 UTF-8 解码。
            out = (subprocess.run(["netstat", "-ano"], capture_output=True, timeout=4).stdout or b"")
            out = out.decode("mbcs", errors="replace")
            for ln in out.splitlines():
                parts = ln.split()
                if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[1].endswith(":" + str(port)) \
                        and parts[3].upper() == "LISTENING":
                    try:
                        pid = int(parts[4])
                        break
                    except Exception:
                        pass
        except Exception:
            pass
        if pid is not None:
            info["pid"] = pid
            try:
                out2 = (subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                       capture_output=True, timeout=4).stdout or b"")
                out2 = out2.decode("mbcs", errors="replace")
                m = re.match(r'\s*"([^"]+)"', out2)
                if m:
                    info["process"] = m.group(1)
            except Exception:
                pass
            info["is_java"] = (info["process"] or "").lower().startswith("java")
            own = self.proc.pid if self.proc is not None else None
            info["is_self"] = bool(own and pid == own)
        cache[port] = {"at": now, "info": dict(info)}
        return info

    def start_mod_install(self, version_id, instance_id=None, include_deps=True, api_base=""):
        from . import mods_dl
        d = _load_instances()
        iid = instance_id or d.get("active")
        inst = next((x for x in d.get("list", []) if x.get("id") == iid), None)
        if not inst:
            return {"ok": False, "error": "目标实例不存在"}
        if iid == d.get("active") and self.is_running():
            return {"ok": False, "error": "目标实例正在运行/停止中；请先停止服务器，再把模组下载到它的 mods 目录"}
        idir = Path(inst.get("dir") or "")
        if not idir.exists() or not idir.is_dir():
            return {"ok": False, "error": f"目标实例目录不存在：{idir}"}
        ld = str(inst.get("loader") or "")
        return mods_dl.start_download_with_deps(version_id, idir / "mods", iid,
                                                include_deps=bool(include_deps),
                                                loader=ld, mc_version=str(inst.get("mc") or ""), api_base=api_base)

    def mod_jobs(self):
        from . import mods_dl
        return mods_dl.list_jobs()

    def port_check(self, port):
        try:
            p = int(port)
            if p < 1 or p > 65535:
                raise ValueError
        except Exception:
            return {"ok": False, "error": "端口必须是 1–65535 的整数"}
        info = self.port_info(p)
        same_inst = [str(x.get("name") or x.get("id")) for x in _load_instances().get("list", [])
                     if int(x.get("port") or 0) == p]
        info["ok"] = True
        info["instances"] = same_inst
        if info["listening"] and info.get("is_java"):
            info["advice"] = "端口仍被 Java 进程监听，疑似上次服务端未完全退出；请确认后结束对应 PID，避免占用存档。"
        elif info["listening"] and info.get("is_self"):
            info["advice"] = "这是当前受管实例正在使用的端口（正常）。"
        elif info["listening"]:
            info["advice"] = "端口被其它程序占用；可在「服务器规则」更换 server-port，或结束占用进程。"
        else:
            info["advice"] = "端口当前未被监听；若实例配置使用它，可以绑定。" + (f"（已配置于实例：{'、'.join(same_inst)}）" if same_inst else "")
        return info

    def invite_diagnose(self, friend_id=""):
        """邀请联机页「朋友连不上？」按需真实诊断。纯本地只读（读配置/白名单、查本机端口监听归属），不访问外网、不改任何文件。"""
        self._refresh()
        sdir = Path(self.server_dir())
        pr = read_props(sdir)
        try:
            port = int(pr.get("server-port") or 25565)
            if not (1 <= port <= 65535):
                port = 25565
        except Exception:
            port = 25565

        status = self.status
        running = bool(self.is_running())
        starting = status == "starting"
        online_mode = str(pr.get("online-mode", "true")).lower() != "false"
        white_list = str(pr.get("white-list", "false")).lower() == "true"
        server_ip = str(pr.get("server-ip", "") or "").strip()

        addrs = self.addresses()
        lan_items = [a for a in addrs if a.get("scope") == "lan" and not str(a.get("ip", "")).startswith(("127.", "169.254."))]
        primary = next((a for a in lan_items if a.get("primary")), lan_items[0] if lan_items else None)
        lan_ip = primary.get("ip", "") if primary else ""
        lan_addr = f"{lan_ip}:{port}" if lan_ip else ""

        pub_addr = ""
        try:
            from . import tunnel
            ts = tunnel.status()
            if ts.get("state") == "running" and ts.get("public_address"):
                pub_addr = str(ts.get("public_address"))
        except Exception:
            pub_addr = ""

        wl_raw = self._jload("whitelist.json", [])
        wl_names = [str(w.get("name")) for w in wl_raw if isinstance(w, dict) and w.get("name")]
        wl_lower = {n.lower() for n in wl_names}

        fid = (friend_id or "").strip()[:32]
        fid_valid = bool(re.match(r"^[A-Za-z0-9_]{1,16}$", fid))

        checks = []
        # 1. 服务运行状态（健康时由端口监听项一并说明，不重复发绿条；只在启动中/未运行时报异常）
        if not running and starting:
            checks.append({"key": "running", "level": "warn", "title": "服务端还在启动中", "detail": "Minecraft 启动未完成前朋友连不上是正常的，等总览显示运行中（或日志出现 Done）再让朋友进。", "action": None})
        elif not running:
            err_txt = (self.last_error or "").strip()
            checks.append({"key": "running", "level": "err",
                           "title": "服务端当前没有在运行",
                           "detail": "服务器都没开，朋友拿什么地址都进不来。" + (f"上次启动报错：{err_txt[:80]}" if err_txt else ""),
                           "action": {"type": "goto", "target": "overview", "label": "去总览启动服务器"}})

        # 2. 端口真实监听与占用进程归属（复用系统级 socket 探测，不再是只看运行状态）
        linfo = self.port_info(port)
        listening = linfo.get("listening")
        proc_desc = linfo.get("process") or (f"PID {linfo['pid']}" if linfo.get("pid") else "未知进程")
        if listening is True and (linfo.get("is_self") or linfo.get("is_java")):
            checks.append({"key": "port", "level": "ok",
                           "title": f"端口 {port} 确实在监听，且是 Java 服务端进程",
                           "detail": ("已绑定所有网卡（server-ip 未限制），局域网/穿透转发均可到达本机端口。" if not server_ip or server_ip == "0.0.0.0" else f"进程正常监听端口（当前 server-ip={server_ip}）。"),
                           "action": None})
        elif listening is True:
            checks.append({"key": "port", "level": "err",
                           "title": f"端口 {port} 被非服务端程序占用",
                           "detail": f"占用者是 {proc_desc}。端口被别的软件抢占时，朋友连到的不是 Minecraft 服务端；可在工具箱查看占用进程。",
                           "action": {"type": "goto", "target": "tools", "label": "去工具箱查占用"}})
        elif listening is False and running:
            checks.append({"key": "port", "level": "warn",
                           "title": f"端口 {port} 暂未探测到监听",
                           "detail": "Java 进程在跑但还没开始监听端口：多半还在启动加载中，稍等十几秒再点「重新检查」；若持续如此请看运行日志是否卡加载。",
                           "action": {"type": "goto", "target": "logs", "label": "查看运行日志"}})
        elif listening is False and not running:
            checks.append({"key": "port", "level": "info",
                           "title": f"端口 {port} 当前空闲未监听",
                           "detail": "因为服务端未运行，端口空闲是正常的（启动后才会监听）。",
                           "action": None})

        # 3. server-ip 绑定限制（仅异常/非默认时提示，平时不刷存在感）
        if server_ip and server_ip != "0.0.0.0":
            if server_ip.startswith("127."):
                checks.append({"key": "server_ip", "level": "err",
                               "title": f"server-ip 被绑成了 {server_ip}，朋友一定连不上",
                               "detail": "server-ip=127.0.0.1 会强制服务端只接受本机回环连接，任何外部电脑都进不来！建议清空绑定并重启服务器（会先自动备份 server.properties）。",
                               "action": {"type": "clear_server_ip", "label": "一键清空绑定"}})
            else:
                checks.append({"key": "server_ip", "level": "warn",
                               "title": f"server-ip 绑定了指定地址 {server_ip}",
                               "detail": "只绑定单一网卡可能导致其它网段或异地转发连接不到。通常建议留空让 MC 监听全部网卡（改后需重启服务器生效）。",
                               "action": {"type": "clear_server_ip", "label": "清空绑定"}})

        # 4. 准入检查：白名单与正版验证（填了朋友 ID 就精确查这个人）
        if fid and not fid_valid:
            checks.append({"key": "fid_fmt", "level": "warn",
                           "title": f"游戏 ID「{fid}」格式不太对",
                           "detail": "原版 Minecraft 游戏 ID 由字母、数字和下划线组成（通常 3–16 位）。请核对朋友启动器左上角的名字，别把 QQ 昵称当游戏 ID。",
                           "action": None})
        if white_list:
            if fid_valid:
                if fid.lower() in wl_lower:
                    checks.append({"key": "whitelist", "level": "ok",
                                   "title": f"「{fid}」已在白名单里（名单共 {len(wl_names)} 人）",
                                   "detail": "白名单这关不会拦他。" + ("另外当前开着正版验证，他必须用微软正版账号登录。" if online_mode else "当前是离线模式，他用这个名字即可进。"),
                                   "action": None})
                else:
                    checks.append({"key": "whitelist", "level": "err",
                                   "title": f"「{fid}」不在白名单里，会被直接拒绝进服！",
                                   "detail": f"白名单已开启（现有 {len(wl_names)} 人），朋友那边的提示通常是「你不在白名单中 / is not white-listed」。点按钮加进去后会立即重载生效。",
                                   "action": {"type": "add_wl", "name": fid, "label": f"把 {fid} 加进白名单"}})
            else:
                if len(wl_names) == 0:
                    checks.append({"key": "whitelist", "level": "err",
                                   "title": "白名单已开启，但名单里一个人都没有！",
                                   "detail": "白名单开着但名单为空，任何人（包括你自己）都进不来。直接在下方输入朋友游戏 ID 加进去。",
                                   "action": {"type": "add_wl", "name": "", "label": "添加"}})
                else:
                    checks.append({"key": "whitelist", "level": "ok",
                                   "title": f"白名单已开启（名单内 {len(wl_names)} 人）",
                                   "detail": "只有名单里的游戏 ID 能进。在上方输入朋友游戏 ID 点「开始检查」，可以精确看他会不会被白名单拦住。",
                                   "action": None})
        else:
            checks.append({"key": "whitelist", "level": "info",
                           "title": "未开启白名单（不会拦人）" if online_mode else "离线模式且未开白名单（可直接进）",
                           "detail": ("当前开着正版验证（online-mode=true）：朋友必须用微软正版账号登录，离线启动器会报「Failed to verify username / 验证失败」。" if online_mode
                                     else "没有白名单门槛，朋友用离线启动器填游戏名就能进（名字别和别人重复）。"),
                           "action": None})

        # 5. 该给朋友哪个地址（解释局域网 vs 公网的本质边界）
        if pub_addr and lan_addr:
            checks.append({"key": "addr_scope", "level": "info",
                           "title": "确认朋友用对了哪串地址",
                           "detail": f"外地朋友（不同网络）发：{pub_addr}（公网穿透地址）；同一 Wi-Fi 的朋友发：{lan_addr}。把 192.168 开头的内网地址发给外地朋友是一定连不上的。",
                           "action": None})
        elif pub_addr:
            checks.append({"key": "addr_scope", "level": "info",
                           "title": "异地朋友请统一用公网穿透地址",
                           "detail": f"把上方穿透卡的公网地址 {pub_addr} 发给外地朋友即可，不用发 192.168 开头的内网地址。",
                           "action": None})
        elif lan_addr:
            checks.append({"key": "addr_scope", "level": "info",
                           "title": "局域网地址只对「同一网络」有效",
                           "detail": f"{lan_addr} 只能发给和你连同一个 Wi-Fi / 路由器的朋友；不在同一网络的外地朋友连不上内网地址，需要登录上方「异地朋友连接（樱花穿透）」并拨动隧道开关获取公网地址。",
                           "action": {"type": "focus_tunnel", "label": "去上方设置异地联机"}})
        else:
            checks.append({"key": "addr_scope", "level": "warn",
                           "title": "没检测到可用的局域网 IP",
                           "detail": "电脑可能没连 Wi-Fi / 网线，或只剩虚拟网卡。确认本机网络已连接；同 Wi-Fi 直连不可用时可改用上方异地穿透。",
                           "action": None})

        # 6. 模组与版本边界（讲清事实，不再拿本机客户端目录误判朋友）
        try:
            inst = self.inst() or {}
        except Exception:
            inst = {}
        try:
            mc_mods = self._mc_mods_count()
        except Exception:
            mc_mods = None
        mc_v = inst.get("mc") or "未知版本"
        loader_v = inst.get("loader") or ""
        ver_title = f"服务端版本：Minecraft {mc_v}" + (f" · {loader_v}" if loader_v else "")
        mods_txt = f"当前启用 {mc_mods} 个服务端模组。" if isinstance(mc_mods, int) and mc_mods >= 0 else ""
        checks.append({"key": "version", "level": "info",
                       "title": ver_title,
                       "detail": f"{mods_txt}若朋友报「模组不匹配 / Incompatible mods / 缺少模组」，朋友需要用与服务端相同版本和核心模组的客户端。「模组管理」页的本机双端模组对比只用于你自己这台电脑开客户端，不影响朋友连接。",
                       "action": {"type": "goto", "target": "mods", "label": "查看服务端模组"}})

        rank = {"err": 0, "warn": 1, "ok": 2, "info": 3}
        checks.sort(key=lambda c: rank.get(c["level"], 3))
        n_err = sum(1 for c in checks if c["level"] == "err")
        n_warn = sum(1 for c in checks if c["level"] == "warn")
        if n_err:
            verdict = f"找到 {n_err} 个会直接拦住朋友的问题" + (f"（另有 {n_warn} 项需留意）" if n_warn else "") + "，处理下面标红项即可。"
        elif n_warn:
            verdict = f"有 {n_warn} 个地方需要留意，按下面黄色提示核对即可。"
        else:
            verdict = "本机没有发现拦朋友进服的配置问题；朋友还进不来时，看下方地址适用范围与版本模组说明。"

        return {
            "ok": True,
            "checked_at": now_str(),
            "status": status,
            "running": running,
            "port": port,
            "lan_ip": lan_ip,
            "lan_addr": lan_addr,
            "public_addr": pub_addr,
            "online_mode": online_mode,
            "white_list": white_list,
            "wl_count": len(wl_names),
            "friend_id": fid,
            "summary": {"err": n_err, "warn": n_warn, "text": verdict},
            "checks": checks,
        }

    def clear_server_ip_binding(self):
        """清空 server.properties 的 server-ip 绑定（先自动备份原文件，同秒重复操作不覆盖旧备份）。"""
        sdir = Path(self.server_dir())
        p = sdir / "server.properties"
        try:
            if p.exists():
                stamp = time.strftime("%Y%m%d-%H%M%S")
                bak = sdir / f"server.properties.bak-bind-{stamp}"
                idx = 1
                while bak.exists():
                    bak = sdir / f"server.properties.bak-bind-{stamp}-{idx}"
                    idx += 1
                shutil.copy2(str(p), str(bak))
            write_props(sdir, {"server-ip": ""})
        except Exception as e:
            return {"ok": False, "error": f"清空 server-ip 失败：{e}"}
        running = bool(self.is_running())
        msg = "已清空 server-ip 绑定（原配置已备份）" + ("；重启服务器后生效。" if running else "，下次启动服务器即生效。")
        return {"ok": True, "message": msg, "restart_required": running}

    def port_listening(self, port=None):
        return self.port_info(port).get("listening")

    def diagnose_failure(self):
        """本地规则诊断本次运行失败原因（只读取属于本次运行的崩溃报告与日志尾部，不联网）。"""
        if self.status != "stopped":
            return None
        sd = self.server_dir()
        lp = self.latest_log()
        lp_mtime = lp.stat().st_mtime if lp.exists() else 0
        # Windows 下 st_ctime 是文件创建时间（log4j 每次启动重建 latest.log），用它圈定本次运行起点
        run_start_ts = 0.0
        try:
            if lp.exists():
                st = lp.stat()
                run_start_ts = (st.st_ctime if os.name == "nt" and st.st_ctime > 0 else max(0, st.st_mtime - 3600)) - 5
        except Exception:
            run_start_ts = 0.0
        crash_used = False
        texts = []
        try:
            crdir = sd / "crash-reports"
            if crdir.exists():
                crashes = sorted((p for p in crdir.glob("crash-*.txt") if p.is_file()),
                                 key=lambda x: x.stat().st_mtime, reverse=True)
                if crashes:
                    c0 = crashes[0]
                    cm = c0.stat().st_mtime
                    # 只接受本次启动之后产生/更新的崩溃报告，避免几天前的旧报告反复误报
                    if not run_start_ts or cm >= run_start_ts or (lp_mtime and cm >= lp_mtime - 10):
                        with open(c0, "rb") as fh:
                            texts.append(fh.read(512 * 1024).decode("utf-8", errors="replace"))
                        crash_used = True
        except Exception:
            pass
        log_lines = []
        try:
            if lp.exists():
                txt = lp.read_bytes()[-512 * 1024:].decode("utf-8", errors="replace")
                log_lines = [ln for ln in txt.splitlines() if ln.strip()][-250:]
                texts.append("\n".join(log_lines))
            cap = self.log_path
            if cap.exists() and (not lp.exists() or cap.stat().st_mtime >= lp_mtime - 10):
                ctxt = cap.read_bytes()[-512 * 1024:].decode("utf-8", errors="replace")
                texts.append("\n".join(ctxt.splitlines()[-200:]))
        except Exception:
            pass
        full = "\n".join(texts)
        err0 = (self.last_error or "").strip()
        # 没有本次运行的新崩溃/异常痕迹，只有外部捕获旧文件时不返回故障
        if not full and not err0:
            return None
        rules = [
            ("java_version", "Java 版本过低或不匹配",
             "服务端需要更高版本的 Java（例如 MC 1.21.1 需要 Java 21）。请到环境设置切换匹配的 Java 路径后重试。",
             [r"UnsupportedClassVersionError", r"class file version \d+", r"Unsupported major\.minor version",
              r"compiled by a more recent version of the Java Runtime"],
             [("env", "配置 Java 路径"), ("logs", "查看完整日志")]),
            ("memory", "内存不足（OutOfMemory / GC 超限）",
             "服务端分配内存不足或本机可用内存过低。请尝试降低视图/模拟距离、关闭占内存程序或调整启动内存后重试。",
             [r"OutOfMemoryError", r"GC overhead limit exceeded", r"Java heap space"],
             [("instance", "调整实例内存"), ("logs", "查看完整日志")]),
            ("missing_dependency", "缺少前置模组 / 模组加载失败",
             "服务端模组缺少前置依赖或版本不兼容。请对照日志中的模组名检查 mods 目录，先补齐或移除冲突模组。",
             [r"Missing or unsupported mandatory dependencies", r"ModLoadingException", r"Missing dependency",
              r"Incompatible mods found", r"Mod File .* needs"],
             [("mods", "查看模组管理"), ("logs", "查看完整日志")]),
            ("client_mod", "疑似客户端专用模组被放入服务端",
             "日志指向客户端类/仅客户端模组加载失败。请把纯客户端模组（如光影、小地图、渲染优化类）移出服务端 mods 目录后重试。",
             [r"Invalid dist DEDICATED_SERVER", r"net\.minecraft\.client.*(?:Error|Exception)",
              r"Only supported on client", r"Attempted to load class .*client"],
             [("mods", "查看模组管理"), ("config", "服务器规则")]),
            ("port", "端口被占用 / 无法绑定",
             "端口可能已被另一个实例、残留 Java 进程或其它程序占用。请先用工具箱查占用进程，或换一个端口。",
             [r"FAILED TO BIND TO PORT", r"Address already in use", r"BindException",
              r"Perhaps a server is already running on that port"],
             [("tools", "去工具箱查端口"), ("config", "修改服务器规则")]),
            ("session_lock", "世界存档被占用（session.lock）",
             "世界目录可能被另一个服务端进程占用。请确认没有残留 Java 进程在运行，再重试启动。",
             [r"SessionLock", r"session\.lock.*(?:already locked|in use|locked by)", r"already locked.*session"],
             [("instances", "全部实例"), ("logs", "查看完整日志")]),
            ("eula", "尚未同意 Minecraft EULA",
             "启动前需要同意 Mojang EULA。请到启动页完成 EULA 确认后再启动。",
             [r"You need to agree to the EULA", r"Failed to load eula", r"eula\.txt.*(?:missing|not found)"],
             [("overview", "回启动页确认 EULA"), ("logs", "查看完整日志")]),
        ]
        code = "unknown"; title = "服务端异常退出（未匹配到已知规则）"
        summary = "未匹配到本地规则库中的已知故障；请查看失败日志尾部，或复制排障摘要发给他人/Neon 协助分析。"
        evidence = []; actions = [("logs", "查看完整日志"), ("mods", "查看模组比对"), ("env", "配置 Java 路径")]
        all_lines = [ln for ln in full.splitlines() if ln.strip()]
        for rcode, rtitle, rsum, pats, racts in rules:
            rx = re.compile("|".join(pats), re.I)
            hits = [ln.strip() for ln in all_lines if rx.search(ln)]
            if hits:
                code, title, summary, actions = rcode, rtitle, rsum, racts
                evidence = hits[:3]
                break
        if not evidence:
            if all_lines:
                evidence = [ln.strip() for ln in all_lines[-4:]]
            elif err0:
                evidence = [err0]
        evidence = [e[:220] for e in evidence]
        return {
            "code": code, "title": title, "summary": summary,
            "matched": code != "unknown", "from_fresh_crash": crash_used,
            "evidence": evidence,
            "actions": [{"id": i, "label": lb} for i, lb in actions],
            "scope": "基于本次运行 crash-reports/latest.log 的本地规则匹配，非网络诊断",
        }

    def _mc_mods_count(self):
        """轻量缓存 mods 目录 jar 计数（5s），避免每次轮询重复 glob 磁盘。"""
        now = time.time()
        c = getattr(self, "_mc_cnt_cache", None)
        if c and now - c["at"] < 5.0:
            return c["n"]
        mdir = self.server_dir() / "mods"
        n = len(list(mdir.glob("*.jar"))) if mdir.exists() else 0
        self._mc_cnt_cache = {"at": now, "n": n}
        return n

    def state(self):
        self._refresh()
        s = self.settings()
        props = read_props(self.server_dir())
        uptime = int(time.time() - self.started_at) if self.started_at and self.status in ("running", "starting") else None
        linfo = self.port_info()
        _d0 = self.diagnose_failure() if (self.status == "stopped" and ((self.last_error or "").strip() or self.exit_code not in (None, 0))) else None
        diag_now = _d0 if (_d0 and _d0.get("matched")) else None
        return {
            "status": self.status,
            "pid": self.proc.pid if self.proc is not None else None,
            "uptime_s": uptime,
            "mem_mb": self.memory_mb(),
            "addresses": self.addresses(),
            "port": props.get("server-port", "25565"),
            "world": self.world_info(),
            "backup_count": len(self.backups()),
            "props": {k: props.get(k) for k in EDITABLE_PROPS if k in props},
            "server_dir": str(self.server_dir()),
            "paths": self.paths_info(),
            "java_path": s["java_path"],
            "error": self.last_error,
            "exit_code": self.exit_code,
            "diagnosis": diag_now,
            "java": self.java_info(),
            "disk": self.disk_info(),
            "jvm": self.jvm_args_info(),
            "eula": self.eula_info(),
            "port_listening": linfo.get("listening"),
            "port_info": linfo,
            "config_issues": config_issues(),
            "auto_backup_error": self.auto_backup_error,
            "auto_save_issue": self.auto_save_issue,
            "prestart_clean": self.last_prestart_clean,
            "restore_issue": self.restore_issue,
            "restore_recovery": self.restore_recovery,
            "instance": dict(self.inst(), mods_count=self._mc_mods_count(), mem_recommended_gb=auto_ram_gb(self._mc_mods_count())),
            "instances": [{"id": x.get("id"), "name": x.get("name"), "pack": x.get("pack", ""), "mc": x.get("mc", ""),
                           "active": x.get("id") == self.inst().get("id"), "exists": Path(x.get("dir", "")).exists()}
                          for x in _load_instances().get("list", [])],
            "memory": memory_status(),
        }


class _PidOnly:
    """UI 重启后接管旧进程的最小替身。"""
    def __init__(self, pid, create_time=None):
        self.pid = pid
        self.create_time = create_time
        self.stdin = None
    def poll(self):
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(self.pid))
            if not h:
                return 1
            code = ctypes.c_ulong(0)
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return None if code.value == 259 else code.value
        except Exception:
            return 1
    def wait(self, timeout=None):
        t0 = time.time()
        while self.poll() is None:
            if timeout and time.time() - t0 > timeout:
                raise subprocess.TimeoutExpired("java", timeout)
            time.sleep(0.3)
        return self.poll()
    def kill(self):
        subprocess.run(["taskkill", "/PID", str(self.pid), "/F"], capture_output=True, timeout=10)
