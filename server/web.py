# -*- coding: utf-8 -*-
"""仅本机 HTTP API 与静态文件服务。"""
import json, os, secrets, threading, time
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from http.server import BaseHTTPRequestHandler
from .config import (BASE, STATIC, EDITABLE_PROPS, save_settings, _load_instances)
from .props import read_props, write_props
from .sysinfo import memory_status, auto_ram_gb, clean_memory
from . import packs
from .packs import (capabilities, pack_identify, pack_init, pack_delete_stage, pack_stage_cleanup,
                    PACK_STAGING, PACK_MAX_UPLOAD, SERVICE_ID, API_VERSION)

MGR = None
WEB_TOKEN = secrets.token_urlsafe(24)
SHUTDOWN_EVENT = threading.Event()


def init_web(mgr):
    global MGR
    MGR = mgr


def _jsonable(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "MCServerClient/1.0"
    timeout = 20  # socket 级超时：防止慢速连接一直占住 HTTP 线程
    MAX_JSON_BODY = 2 * 1024 * 1024  # 非上传 JSON 请求体上限 2MB

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, data, ctype="application/json; charset=utf-8", cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def _read_json(self):
        self._body_too_large = False
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            if n > self.MAX_JSON_BODY:
                self._body_too_large = True
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _req_port(self):
        try:
            return int(self.server.server_address[1])
        except Exception:
            return 17890

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        port = self._req_port()
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _origin_ok(self):
        origin = (self.headers.get("Origin") or self.headers.get("Referer") or "").strip()
        if not origin:
            return True
        port = self._req_port()
        return origin.startswith(f"http://127.0.0.1:{port}/") or origin == f"http://127.0.0.1:{port}" \
            or origin.startswith(f"http://localhost:{port}/") or origin == f"http://localhost:{port}"

    def _token_ok(self):
        supplied = self.headers.get("X-MCSC-Token") or ""
        return bool(supplied) and secrets.compare_digest(supplied, WEB_TOKEN)

    def _deny(self, path):
        if not self._host_ok():
            self._send(403, _jsonable({"ok": False, "error": "forbidden host"}))
            return True
        if not self._origin_ok():
            self._send(403, _jsonable({"ok": False, "error": "forbidden origin"}))
            return True
        if path.startswith("/api/") and path != "/api/health" and not self._token_ok():
            self._send(401, _jsonable({"ok": False, "error": "unauthorized: missing or invalid X-MCSC-Token"}))
            return True
        return False

    def _handle_upload(self, q):
        try:
            name = Path((q.get("filename") or ["pack.zip"])[0]).name
            ext = Path(name).suffix.lower()
            if ext not in (".zip", ".mrpack"):
                return self._send(400, _jsonable({"ok": False, "error": "只接受 .zip / .mrpack 文件"}))
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except Exception:
                n = 0
            if n <= 0:
                return self._send(400, _jsonable({"ok": False, "error": "文件为空"}))
            if n > PACK_MAX_UPLOAD:
                return self._send(413, _jsonable({"ok": False, "error": "文件超过 2 GB 上传限制"}))
            pack_stage_cleanup()
            import uuid as _u
            sid = _u.uuid4().hex + ext
            dest = PACK_STAGING / sid
            remaining = n
            tmp = dest.with_suffix(dest.suffix + ".part")
            with open(tmp, "wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
            if remaining != 0:
                tmp.unlink(missing_ok=True)
                return self._send(400, _jsonable({"ok": False, "error": "上传中断"}))
            os.replace(tmp, dest)
            return self._send(200, _jsonable({"ok": True, "stage_id": sid, "name": name, "size_bytes": n}))
        except Exception as e:
            return self._send(500, _jsonable({"ok": False, "error": f"上传失败：{e}"}))

    def do_GET(self):
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)
        try:
            if self._deny(path):
                return
            if path == "/api/health":
                running = bool(MGR.is_running() or MGR.status == "stopping")
                return self._send(200, _jsonable({"ok": True, "service": SERVICE_ID,
                                                  "api_version": API_VERSION, "running": running}))
            if path in ("/", "/index.html"):
                return self._serve_static("index.html", "text/html; charset=utf-8")
            if path.startswith("/web/"):
                from urllib.parse import unquote
                rel = unquote(path[len("/web/"):])
                root = (BASE / "web").resolve()
                target = (root / rel).resolve()
                try:
                    target.relative_to(root)
                except ValueError:
                    return self._send(404, b"not found", "text/plain")
                if not target.is_file():
                    return self._send(404, b"not found", "text/plain")
                ctype = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                         ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml",
                         ".png": "image/png"}.get(target.suffix.lower(), "application/octet-stream")
                return self._send(200, target.read_bytes(), ctype)
            if path == "/static/mod-icon":
                from .mods_dl import fetch_mod_icon
                raw_u = q.get("u", [""])[0]
                ok_ic, ic_bytes, ic_ct = fetch_mod_icon(raw_u)
                if not ok_ic:
                    return self._send(404, b"", "application/octet-stream")
                return self._send(200, ic_bytes, ic_ct, cache="public, max-age=86400")
            if path.startswith("/static/"):
                name = Path(path[len("/static/"):]).name
                ctype = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                         ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}.get(Path(name).suffix, "application/octet-stream")
                return self._serve_static(name, ctype)
            if path == "/api/capabilities":
                return self._send(200, _jsonable(capabilities()))
            if path == "/api/state":
                return self._send(200, _jsonable(MGR.state()))
            if path == "/api/logs":
                return self._send(200, _jsonable(MGR.logs(int(q.get("lines", ["400"])[0]))))
            if path == "/api/backups":
                return self._send(200, _jsonable(MGR.backups()))
            if path == "/api/mods":
                return self._send(200, _jsonable(MGR.mods()))
            if path == "/api/skin/options":
                from .skin_setup import skin_options
                return self._send(200, _jsonable(skin_options(MGR, force=(q.get("force", ["0"])[0] == "1"))))
            if path == "/api/pack/init-progress":
                from .pack_convert import get_init_progress
                return self._send(200, _jsonable(get_init_progress()))
            if path == "/api/tools/mod-jobs":
                return self._send(200, _jsonable({"ok": True, "jobs": MGR.mod_jobs()}))
            if path == "/api/players":
                return self._send(200, _jsonable(MGR.players()))
            if path == "/api/settings":
                return self._send(200, _jsonable(MGR.settings()))
            if path == "/api/instances":
                d = _load_instances()
                return self._send(200, _jsonable({"active": d.get("active"), "list": d.get("list", [])}))
            if path == "/api/memory":
                mc = len(list((MGR.server_dir() / "mods").glob("*.jar"))) if (MGR.server_dir() / "mods").exists() else 0
                ms = memory_status()
                return self._send(200, _jsonable({"status": ms, "mods": mc, "recommended_gb": auto_ram_gb(mc, ms["avail_gb"]),
                                                  "formula": "PCL2 GetRam 等价实现"}))
            if path == "/api/tunnel/status":
                from . import tunnel
                return self._send(200, _jsonable(tunnel.status()))
            if path == "/api/friends":
                from . import friends
                return self._send(200, _jsonable(friends.snapshot(MGR)))
            if path == "/api/pack-share/host-info":
                from . import pack_share
                return self._send(200, _jsonable(pack_share.host_info(MGR)))
            if path == "/api/accounts":
                from . import accounts
                return self._send(200, _jsonable(accounts.list_accounts()))
            if path == "/api/accounts/microsoft/status":
                from . import accounts
                return self._send(200, _jsonable(accounts.microsoft_login_status(q.get("flow_id", [""])[0])))
            return self._send(404, _jsonable({"ok": False, "error": "not found"}))
        except Exception as e:
            return self._send(500, _jsonable({"ok": False, "error": str(e)}))

    def _serve_static(self, name, ctype):
        p = STATIC / name
        if not p.exists():
            return self._send(404, b"not found", "text/plain")
        if name == "index.html":
            try:
                html = p.read_text(encoding="utf-8")
                html = html.replace('<meta name="mcsc-token" content="" />',
                                    f'<meta name="mcsc-token" content="{WEB_TOKEN}" />', 1)
                return self._send(200, html.encode("utf-8"), ctype)
            except Exception:
                pass
        return self._send(200, p.read_bytes(), ctype)

    def do_POST(self):
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        path = u.path
        if self._deny(path):
            return
        if path == "/api/pack/upload":
            return self._handle_upload(parse_qs(u.query))
        body = self._read_json()
        if getattr(self, "_body_too_large", False):
            return self._send(413, _jsonable({"ok": False, "error": "请求内容过大（上限 2MB）"}))
        try:
            if path == "/api/pack/identify":
                return self._send(200, _jsonable(pack_identify(body)))
            if path == "/api/pack/init":
                return self._send(200, _jsonable(pack_init(body, MGR)))
            if path == "/api/pack/stage/delete":
                return self._send(200, _jsonable(pack_delete_stage(body.get("stage_id", ""))))
            if path == "/api/server/start":
                return self._send(200, _jsonable(MGR.start(mem_gb=body.get("mem_gb"))))
            if path == "/api/eula/accept":
                return self._send(200, _jsonable(MGR.accept_eula()))
            if path == "/api/mods/move-disabled":
                return self._send(200, _jsonable(MGR.move_mods_to_disabled(body.get("names"))))
            if path == "/api/mods/restore-disabled":
                return self._send(200, _jsonable(MGR.restore_mods_from_disabled(body.get("names"))))
            if path == "/api/server/stop":
                return self._send(200, _jsonable(MGR.stop()))
            if path == "/api/app/shutdown":
                if MGR.is_running() or MGR.status == "stopping":
                    return self._send(200, _jsonable({"ok": False, "error": "服务器仍在运行或停止中，拒绝退出后端"}))
                from . import tunnel
                tunnel.stop_tunnel()
                def _finish():
                    time.sleep(0.35)
                    SHUTDOWN_EVENT.set()
                threading.Thread(target=_finish, daemon=True).start()
                return self._send(200, _jsonable({"ok": True, "shutting_down": True}))
            if path == "/api/properties":
                ups = {}
                for k, v in (body.get("properties") or {}).items():
                    if k in EDITABLE_PROPS:
                        if isinstance(v, bool):
                            v = "true" if v else "false"
                        ups[k] = str(v)
                sd = MGR.server_dir()
                bak = None
                if "online-mode" in ups:
                    new_om = ups["online-mode"].strip().lower()
                    cur_om = str(read_props(sd).get("online-mode") or "true").strip().lower()
                    if new_om in ("true", "false") and new_om != cur_om:
                        if MGR.is_running() or MGR.status in ("starting", "running", "stopping"):
                            return self._send(200, _jsonable({"ok": False, "error": "服务器正在运行，不能直接切换 online-mode（停机改配置才会生效，请先停止服务器）"}))
                        pf = sd / "server.properties"
                        if pf.is_file():
                            import shutil as _shutil
                            ts = time.strftime("%Y%m%d-%H%M%S")
                            cand = pf.with_name(f"server.properties.bak-{ts}")
                            idx = 1
                            while cand.exists():
                                cand = pf.with_name(f"server.properties.bak-{ts}-{idx}")
                                idx += 1
                            try:
                                _shutil.copy2(pf, cand)
                            except Exception as be:
                                return self._send(200, _jsonable({"ok": False, "error": f"修改 online-mode 前自动备份 server.properties 失败（{be}），已取消本次修改"}))
                            bak = cand
                props = write_props(sd, ups)
                return self._send(200, _jsonable({"ok": True, "props": {k: props.get(k) for k in EDITABLE_PROPS if k in props},
                                                 "backup_file": bak.name if bak else ""}))
            if path == "/api/backup/create":
                return self._send(200, _jsonable(MGR.create_backup()))
            if path == "/api/backup/restore":
                return self._send(200, _jsonable(MGR.restore_backup(body.get("name", ""))))
            if path == "/api/backup/delete":
                return self._send(200, _jsonable(MGR.delete_backup(body.get("name", ""))))
            if path == "/api/settings":
                s = MGR.settings()
                for k in ("server_dir", "client_mods_dir", "java_path"):
                    if body.get(k):
                        s[k] = body[k]
                if "auto_clean_before_start" in body and isinstance(body["auto_clean_before_start"], bool):
                    s["auto_clean_before_start"] = body["auto_clean_before_start"]
                save_settings(s)
                return self._send(200, _jsonable({"ok": True, "settings": s}))
            if path == "/api/tools/port-check":
                return self._send(200, _jsonable(MGR.port_check(body.get("port"))))
            if path == "/api/invite/diagnose":
                return self._send(200, _jsonable(MGR.invite_diagnose(body.get("friend_id", ""))))
            if path == "/api/invite/clear-server-ip":
                return self._send(200, _jsonable(MGR.clear_server_ip_binding()))
            if path == "/api/mods/search":
                from . import mods_dl
                pt = body.get("project_type") or "mod"
                res = mods_dl.search_projects(
                    body.get("q") or body.get("query") or "", body.get("mc") or "", body.get("loader") or "",
                    body.get("limit") or 12, body.get("offset") or 0, project_type=pt, api_base=body.get("api_base") or "")
                if isinstance(res, dict) and res.get("ok") and res.get("results") and pt != "modpack":
                    # 本地已安装检测：匹配文件名前缀/modId/slug，标记「已安装」防重复下载
                    sd = MGR.server_dir() / "mods"
                    names = [p.name.lower() for p in sd.glob("*.jar")] if sd.exists() else []
                    for item in res["results"]:
                        keys = [str(item.get("slug") or "").lower(), str(item.get("title") or "").lower().replace(" ", "")]
                        item["installed"] = any(
                            len(k) >= 3 and k in n for k in keys for n in names
                        )
                return self._send(200, _jsonable(res))
            if path == "/api/mods/versions":
                from . import mods_dl
                return self._send(200, _jsonable(mods_dl.list_versions(
                    body.get("project_id") or "", body.get("mc") or "", body.get("loader") or "",
                    project_type=body.get("project_type") or "mod", api_base=body.get("api_base") or "")))
            if path == "/api/mods/install":
                res = MGR.start_mod_install(body.get("version_id") or "", body.get("instance_id"),
                                            include_deps=body.get("include_deps", True), api_base=body.get("api_base") or "")
                return self._send(200, _jsonable(res))
            if path == "/api/mods/download-pack":
                from . import mods_dl
                return self._send(200, _jsonable(mods_dl.start_pack_download(
                    body.get("version_id") or "", body.get("api_base") or "")))
            if path == "/api/mods/open-url":
                from . import mods_dl
                return self._send(200, _jsonable(mods_dl.open_external_url(body.get("url") or "")))
            if path == "/api/tunnel/save":
                from . import tunnel
                return self._send(200, _jsonable(tunnel.save_config(body)))
            if path == "/api/tunnel/start":
                from . import tunnel
                return self._send(200, _jsonable(tunnel.start_tunnel(body)))
            if path == "/api/tunnel/stop":
                from . import tunnel
                return self._send(200, _jsonable(tunnel.stop_tunnel()))
            if path == "/api/tunnel/firewall":
                from . import tunnel
                return self._send(200, _jsonable(tunnel.allow_firewall(MGR)))
            if path == "/api/tunnel/sakura/tunnels":
                from . import tunnel
                return self._send(200, _jsonable(tunnel.sakura_tunnels_list(body)))
            if path == "/api/tunnel/sakura/login":
                from . import tunnel
                return self._send(200, _jsonable(tunnel.sakura_login(body)))
            if path == "/api/tunnel/sakura/create":
                from . import tunnel
                return self._send(200, _jsonable(tunnel.sakura_create_tunnel(body)))
            if path == "/api/tunnel/firewall-elevate":
                from . import tunnel
                return self._send(200, _jsonable(tunnel.elevate_firewall(MGR)))
            if path == "/api/mods/open":
                from .mod_ops import open_mod_location
                return self._send(200, _jsonable(open_mod_location(MGR, body)))
            if path == "/api/mods/delete":
                from .mod_ops import delete_mod_recycle
                return self._send(200, _jsonable(delete_mod_recycle(MGR, body)))
            if path == "/api/server/offline-setup":
                from .skin_setup import apply_offline_setup
                return self._send(200, _jsonable(apply_offline_setup(MGR, body)))
            if path == "/api/open-subdir":
                rel = str(body.get("relpath") or "").strip().replace("\\", "/")
                sd = MGR.server_dir().resolve()
                if not rel or rel.startswith("/") or any(p in ("..", "") for p in rel.split("/")):
                    return self._send(200, _jsonable({"ok": False, "error": "子目录路径不合法"}))
                target = (sd / rel).resolve()
                if not str(target).lower().startswith(str(sd).lower() + os.sep) or not target.is_dir():
                    return self._send(200, _jsonable({"ok": False, "error": "子目录不存在或越出实例目录"}))
                try:
                    os.startfile(str(target))
                    return self._send(200, _jsonable({"ok": True, "path": str(target)}))
                except Exception as e:
                    return self._send(200, _jsonable({"ok": False, "error": f"打开目录失败：{e}"}))
            if path == "/api/open":
                what = body.get("what")
                pi = MGR.paths_info()
                sd = MGR.server_dir()
                target_map = {
                    "server": pi["server_dir"], "world": pi["world_dir"],
                    "mods": pi["mods_dir"], "backups": pi["backups_dir"],
                    "config": str(sd / "server.properties"),
                    "client_mods": pi["client_mods_dir"],
                    "pack_staging": pi["pack_staging_dir"],
                    "packs_root": pi["packs_root"],
                }
                if what not in target_map or not target_map[what]:
                    return self._send(200, _jsonable({"ok": False, "error": "未识别或未配置该目录"}))
                target = Path(target_map[what])
                try:
                    if what in ("backups", "pack_staging"):
                        target.mkdir(parents=True, exist_ok=True)
                    if not (target.is_file() if what == "config" else target.is_dir()):
                        return self._send(200, _jsonable({"ok": False, "error": f"目录尚未存在：{target}"}))
                    os.startfile(str(target))
                    return self._send(200, _jsonable({"ok": True, "path": str(target)}))
                except Exception as e:
                    return self._send(200, _jsonable({"ok": False, "error": f"打开失败：{e}"}))
            if path == "/api/server/command":
                return self._send(200, _jsonable(MGR.command(body.get("command", ""))))
            if path == "/api/players/op":
                return self._send(200, _jsonable(MGR.toggle_op(body.get("name", ""))))
            if path == "/api/players/whitelist":
                return self._send(200, _jsonable(MGR.add_whitelist(body.get("name", ""))))
            if path == "/api/players/kick":
                kname = str(body.get("name", "") or "").strip()
                if not (1 <= len(kname) <= 32 and all((c.isascii() and c.isalnum()) or c in "_." for c in kname)):
                    return self._send(200, _jsonable({"ok": False, "error": "玩家 ID 格式无效，未发送踢出指令"}))
                r = MGR.command("kick " + kname)
                return self._send(200, _jsonable(r))
            if path == "/api/instances/select":
                return self._send(200, _jsonable(MGR.select_instance(body.get("id", ""))))
            if path == "/api/instances/switch-start":
                return self._send(200, _jsonable(MGR.switch_and_start(body.get("id", ""), body.get("mem_gb"))))
            if path == "/api/instances/rules-preview":
                return self._send(200, _jsonable(MGR.rules_preview(body.get("from_id", ""), body.get("to_id", ""))))
            if path == "/api/instances/rules-import":
                return self._send(200, _jsonable(MGR.rules_import(body.get("from_id", ""), body.get("to_id", ""), body.get("what"))))
            if path == "/api/instances/add":
                return self._send(200, _jsonable(MGR.add_instance(body)))
            if path == "/api/instances/update":
                return self._send(200, _jsonable(MGR.update_instance(body.get("id", ""), body)))
            if path == "/api/instances/remove":
                return self._send(200, _jsonable(MGR.remove_instance(body.get("id", ""))))
            if path == "/api/memory/clean":
                excl = []
                try:
                    if MGR.proc is not None and MGR.proc.poll() is None:
                        excl.append(MGR.proc.pid)
                except Exception:
                    pass
                return self._send(200, _jsonable(clean_memory(exclude_pids=excl)))
            if path.startswith("/api/friends/"):
                from . import friends
                if path == "/api/friends/add":
                    r = friends.add_friend(body)
                    if r.get("ok"):
                        r["snapshot"] = friends.snapshot(MGR)
                    return self._send(200, _jsonable(r))
                if path == "/api/friends/update":
                    r = friends.update_friend(body)
                    if r.get("ok"):
                        r["snapshot"] = friends.snapshot(MGR)
                    return self._send(200, _jsonable(r))
                if path == "/api/friends/remove":
                    r = friends.remove_friend(body)
                    r["snapshot"] = friends.snapshot(MGR)
                    return self._send(200, _jsonable(r))
                if path == "/api/friends/profile":
                    r = friends.save_my_profile(MGR, body)
                    if r.get("ok"):
                        r["my"] = friends.my_card_payload(MGR, allow_network=False)
                    return self._send(200, _jsonable(r))
                if path == "/api/friends/my-code":
                    return self._send(200, _jsonable({"ok": True, "my": friends.my_card_payload(MGR, allow_network=True)}))
                if path == "/api/friends/probe":
                    return self._send(200, _jsonable(friends.probe_friends(force=bool(body.get("force")))))
            if path.startswith("/api/pack-share/"):
                from . import pack_share, friend_join
                if path == "/api/pack-share/preview":
                    return self._send(200, _jsonable(friend_join.preview_join(MGR, body)))
                if path == "/api/pack-share/sync-start":
                    return self._send(200, _jsonable(friend_join.start_job(MGR, body)))
                if path == "/api/pack-share/sync-status":
                    return self._send(200, _jsonable({"ok": True, "status": friend_join.job_status()}))
                if path == "/api/pack-share/sync-cancel":
                    return self._send(200, _jsonable(friend_join.cancel_job(body)))
                if path == "/api/pack-share/host-refresh":
                    pack_share.kick_background_refresh(mgr=MGR, force=True)
                    return self._send(200, _jsonable({"ok": True, "refreshing": True}))
            if path.startswith("/api/accounts/"):
                from . import accounts
                if path == "/api/accounts/microsoft/start":
                    return self._send(200, _jsonable(accounts.start_microsoft_login(body.get("client_id") or "")))
                if path == "/api/accounts/microsoft/cancel":
                    return self._send(200, _jsonable(accounts.cancel_microsoft_login(body.get("flow_id") or "")))
                if path == "/api/accounts/yggdrasil/login":
                    return self._send(200, _jsonable(accounts.yggdrasil_login(
                        body.get("server_url") or "", body.get("username") or "", body.get("password") or "")))
                if path == "/api/accounts/select":
                    return self._send(200, _jsonable(accounts.select_account(body.get("id"))))
                if path == "/api/accounts/delete":
                    return self._send(200, _jsonable(accounts.delete_account(body.get("id") or "")))
                if path == "/api/accounts/refresh":
                    return self._send(200, _jsonable(accounts.refresh_account(body.get("id") or "")))
                if path == "/api/accounts/open-url":
                    return self._send(200, _jsonable(accounts.open_auth_url(body.get("url") or "")))
            return self._send(404, _jsonable({"ok": False, "error": "not found"}))
        except Exception as e:
            return self._send(500, _jsonable({"ok": False, "error": str(e)}))
