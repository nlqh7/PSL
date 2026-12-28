# -*- coding: utf-8 -*-
"""单地址 TCP 协议分流（Mux）与只读整合包分发服务。

原理（独立实现）：
- 一条公网 TCP 隧道只能指向一个本地端口。朋友在 PSL 里粘贴同一个地址时：
  * Minecraft 客户端直连 / MC Server List Ping：首包是 MC 握手帧，首字节为包长 VarInt、第二字节为
    握手 packet_id=0x00（与 HTTP 的 'GET '/'HEAD' 第二字节 'E'=0x45 绝不冲突）→ 原样透传到 127.0.0.1:<MC端口>。
  * 朋友 PSL 拉取整合包名片 / 房主直传模组文件：发 HTTP GET/HEAD → 分流到本模块内置的「只读分发响应器」。
- 本模块绝不监听管理后台端口，也不把 HTTP 请求转发给 127.0.0.1:17890；只响应白名单内的三个精确路径：
  * GET/HEAD /                                  → 简洁 HTML 名片说明页（可用浏览器直接打开分享地址查看）
  * GET/HEAD /.psl/manifest.json （兼容 /manifest.json） → 当前整合包名片 JSON
  * GET/HEAD /.psl/files/<40位hex sha1>          → 仅按内存映射表中的精确 sha1 提供模组 jar 或配置 zip 字节流
- 任何目录遍历、百分号编码、反斜杠、其它方法或其它路径一律返回 4xx，绝不暴露目录列表或本地文件。

隧道集成：
- 云端隧道匹配仍按真实 MC 端口 local_port 完成；仅在本地落盘 frpc 配置前用
  rewrite_local_port_for_mux(text, mux_port) 把 TCP 代理块的 localPort 指向 mux 本地监听端口。
- 隧道停止时同步停止 mux，关闭全部活动 socket，不留下后台监听口。
"""
from __future__ import annotations

import html
import json
import re
import socket
import threading
import time
import urllib.parse
from pathlib import Path

_HTTP_PREFIXES = (b"GET ", b"HEAD", b"POST", b"PUT ", b"DELE", b"OPTI", b"PATC", b"HTTP")
_SHA1_PATH_RE = re.compile(r"^/\.psl/files/([0-9a-fA-F]{40})$")
_RANGE_RE = re.compile(r"^bytes=(\d+)-(\d*)$")

_STATUS_TEXT = {
    200: "OK", 206: "Partial Content", 400: "Bad Request", 403: "Forbidden",
    404: "Not Found", 405: "Method Not Allowed", 413: "Payload Too Large",
    416: "Range Not Satisfiable", 500: "Internal Server Error", 503: "Service Unavailable",
}


def rewrite_local_port_for_mux(text: str, mux_port: int) -> str:
    """把 frpc 配置文本中「TCP 代理块」里的 localPort / local_port 改为 mux_port。

    同时兼容：
    - TOML：`[[proxies]]` 块内 `localPort = 25565`（保留缩进、键名大小写、引号与行尾注释）；
    - INI：`[xxx]` 块（排除 `[common]`）内 `local_port = 25565` 或 `localPort = 25565`。
    UDP 代理、HTTP/HTTPS 代理与全局段一律不改。纯字符串转换，无副作用。
    """
    mux_port = int(mux_port)
    lines = str(text or "").splitlines(keepends=True)
    # 切分为块：(header_or_None, block_lines)
    blocks: list[tuple[str | None, list[str]]] = []
    cur_hdr: str | None = None
    cur_lines: list[str] = []
    for ln in lines:
        s = ln.strip()
        is_hdr = bool(re.match(r"^\[{1,2}[^\[\]]+\]{1,2}$", s))
        if is_hdr:
            if cur_hdr is not None or cur_lines:
                blocks.append((cur_hdr, cur_lines))
            cur_hdr = s
            cur_lines = [ln]
        else:
            cur_lines.append(ln)
    if cur_hdr is not None or cur_lines:
        blocks.append((cur_hdr, cur_lines))

    kv_re = re.compile(r"^(\s*)(type)\s*=\s*(['\"]?)([A-Za-z]+)\3(\s*(?:#.*)?(?:\r?\n)?)$", re.IGNORECASE)
    port_re = re.compile(r"^(\s*)(localPort|local_port)(\s*=\s*)(['\"]?)(\d+)\4(\s*(?:#.*)?(?:\r?\n)?)$")

    out_lines: list[str] = []
    for hdr, blines in blocks:
        ptype = None
        for ln in blines:
            m = kv_re.match(ln)
            if m:
                ptype = m.group(4).strip().lower()
                break
        is_toml_proxy = hdr is not None and hdr.startswith("[[")
        is_ini_proxy = (
            hdr is not None and not hdr.startswith("[[")
            and hdr.strip().strip("[]").strip().lower() not in ("common", "client")
        )
        eligible = (is_toml_proxy or is_ini_proxy) and (ptype in (None, "tcp"))
        for ln in blines:
            if eligible:
                pm = port_re.match(ln)
                if pm:
                    eol = "\r\n" if ln.endswith("\r\n") else ("\n" if ln.endswith("\n") else "")
                    # 保留原有换行
                    ln_body = ln[:-len(eol)] if eol else ln
                    q = pm.group(4)
                    prefix = ln_body[:pm.start(5)]
                    suffix = ln_body[pm.end(5):]
                    ln = f"{prefix}{q}{mux_port}{q}{suffix}{eol}"
            out_lines.append(ln)
    return "".join(out_lines)


class PackMux:
    """绑定在 0.0.0.0 的临时本地端口（避免端口冲突）；仅暴露只读名片与精确 sha1 文件。"""

    MAX_CONNS = 64

    def __init__(self, bind_host: str = "0.0.0.0", port: int = 0):
        self.bind_host = bind_host
        self.req_port = int(port)
        self.port = 0
        self.local_mc_port = 25565
        self.mgr = None
        self._srv: socket.socket | None = None
        self._stop = threading.Event()
        self._conns: set[socket.socket] = set()
        self._c_lock = threading.Lock()
        self._sem = threading.BoundedSemaphore(self.MAX_CONNS)
        self._accept_thread: threading.Thread | None = None

    def start(self, local_mc_port: int = 25565, mgr=None) -> int:
        if local_mc_port:
            self.local_mc_port = int(local_mc_port)
        if mgr is not None:
            self.mgr = mgr
        if self._srv is not None:
            return self.port
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.bind((self.bind_host, self.req_port))
            srv.listen(128)
        except Exception:
            try:
                srv.close()
            except Exception:
                pass
            raise
        self._srv = srv
        self.port = int(srv.getsockname()[1])
        self._stop.clear()
        self._accept_thread = threading.Thread(target=self._accept_loop, name="psl-pack-mux-accept", daemon=True)
        self._accept_thread.start()
        return self.port

    def stop(self) -> None:
        self._stop.set()
        srv, self._srv = self._srv, None
        if srv is not None:
            try:
                srv.close()
            except Exception:
                pass
        with self._c_lock:
            socks = list(self._conns)
            self._conns.clear()
        for s in socks:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass
        t = self._accept_thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._accept_thread = None
        self.port = 0

    def status(self) -> dict:
        with self._c_lock:
            n = len(self._conns)
        return {
            "running": self._srv is not None and not self._stop.is_set(),
            "port": self.port if self._srv is not None else 0,
            "local_mc_port": self.local_mc_port,
            "active_conns": n,
        }

    def _track_add(self, s: socket.socket) -> None:
        with self._c_lock:
            self._conns.add(s)

    def _track_remove(self, s: socket.socket) -> None:
        with self._c_lock:
            self._conns.discard(s)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            srv = self._srv
            if srv is None:
                break
            try:
                conn, _addr = srv.accept()
            except OSError:
                break
            if not self._sem.acquire(blocking=False):
                try:
                    self._send_simple_error(conn, 503)
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass
                continue
            self._track_add(conn)
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    # ---------------- 分流入口 ----------------

    def _handle_conn(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(8.0)
            peek = b""
            deadline = time.time() + 8.0
            while len(peek) < 4 and time.time() < deadline and not self._stop.is_set():
                try:
                    chunk = conn.recv(4, socket.MSG_PEEK)
                except socket.timeout:
                    continue
                if not chunk:
                    return
                peek = chunk
            if not peek:
                return
            if peek[:4] in _HTTP_PREFIXES:
                self._serve_http(conn)
            else:
                self._relay_mc(conn)
        except Exception:
            pass
        finally:
            self._track_remove(conn)
            try:
                conn.close()
            except Exception:
                pass
            try:
                self._sem.release()
            except Exception:
                pass

    # ---------------- MC TCP 原样透传 ----------------

    def _relay_mc(self, client: socket.socket) -> None:
        target_port = int(self.local_mc_port)
        try:
            upstream = socket.create_connection(("127.0.0.1", target_port), timeout=6.0)
        except Exception:
            # MC 未开服：直接关闭该 TCP 连接，让 MC 客户端走标准「无法连接服务器」提示
            return
        self._track_add(upstream)
        client.settimeout(60.0)
        upstream.settimeout(60.0)
        stop_local = threading.Event()

        def _pipe(src: socket.socket, dst: socket.socket):
            try:
                while not self._stop.is_set() and not stop_local.is_set():
                    try:
                        buf = src.recv(65536)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not buf:
                        break
                    try:
                        dst.sendall(buf)
                    except OSError:
                        break
            finally:
                stop_local.set()
                try:
                    dst.shutdown(socket.SHUT_WR)
                except Exception:
                    pass

        t_up = threading.Thread(target=_pipe, args=(client, upstream), daemon=True)
        t_down = threading.Thread(target=_pipe, args=(upstream, client), daemon=True)
        t_up.start()
        t_down.start()
        try:
            # 最多看守 2 小时；stop() 关闭 socket 会立即让循环退出
            deadline = time.time() + 7200
            while not self._stop.is_set() and time.time() < deadline:
                if not t_up.is_alive() and not t_down.is_alive():
                    break
                t_up.join(timeout=1.0)
                t_down.join(timeout=1.0)
        finally:
            stop_local.set()
            for s in (upstream, client):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
            try:
                upstream.close()
            except Exception:
                pass
            self._track_remove(upstream)

    # ---------------- 只读 HTTP 分发 ----------------

    @staticmethod
    def _send_raw(conn: socket.socket, data: bytes) -> None:
        try:
            conn.sendall(data)
        except Exception:
            pass

    def _send_simple_error(self, conn: socket.socket, code: int, msg: str = "") -> None:
        body = json.dumps({"ok": False, "error": msg or _STATUS_TEXT.get(code, "Error")}, ensure_ascii=False).encode("utf-8")
        hdr = (
            f"HTTP/1.1 {code} {_STATUS_TEXT.get(code, 'Error')}\r\n"
            f"Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "Cache-Control: no-store\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "Server: PSL-PackShare\r\n\r\n"
        ).encode("utf-8")
        self._send_raw(conn, hdr + body)

    def _serve_http(self, conn: socket.socket) -> None:
        buf = b""
        deadline = time.monotonic() + 10.0
        while b"\r\n\r\n" not in buf:
            if len(buf) > 16384:
                self._send_simple_error(conn, 400, "请求头过大")
                return
            remain = deadline - time.monotonic()
            if remain <= 0:
                return  # 防慢速涓流连接（slowloris）长期占住并发名额
            try:
                conn.settimeout(min(8.0, max(0.2, remain)))
                chunk = conn.recv(4096)
            except Exception:
                return
            if not chunk:
                return
            buf += chunk
        try:
            conn.settimeout(10.0)
        except Exception:
            pass
        head = buf.split(b"\r\n\r\n", 1)[0].decode("iso-8859-1", errors="replace")
        lines = head.split("\r\n")
        if not lines:
            self._send_simple_error(conn, 400)
            return
        parts = lines[0].split(" ")
        if len(parts) != 3:
            self._send_simple_error(conn, 400)
            return
        method, target, _ver = parts
        method = method.upper()
        if method not in ("GET", "HEAD"):
            self._send_simple_error(conn, 405, "仅支持 GET/HEAD")
            return

        # 严格路径匹配：不接受任何百分号编码、反斜杠、点段或查询参数混淆
        raw_target = target.strip()
        sp = urllib.parse.urlsplit(raw_target)
        raw_path = sp.path or "/"
        if "%" in raw_path or "\\" in raw_path or ".." in raw_path or "//" in raw_path:
            self._send_simple_error(conn, 400, "路径不合法")
            return

        headers_lc = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers_lc[k.strip().lower()] = v.strip()

        if raw_path in ("/.psl/manifest.json", "/manifest.json"):
            self._serve_manifest(conn, head_only=(method == "HEAD"))
            return
        m = _SHA1_PATH_RE.match(raw_path)
        if m:
            self._serve_file(conn, m.group(1).lower(), head_only=(method == "HEAD"), range_hdr=headers_lc.get("range", ""))
            return
        if raw_path == "/" or raw_path == "/index.html":
            self._serve_index_html(conn, head_only=(method == "HEAD"))
            return
        self._send_simple_error(conn, 404, "不存在的分享路径")

    def _load_manifest_and_table(self):
        from . import pack_share
        m = pack_share.current_manifest()
        tbl = pack_share.current_files_table()
        if m is None or not tbl:
            m2, t2 = pack_share.get_manifest_for_serving(mgr=self.mgr)
            if m2 is not None:
                m, tbl = m2, t2
        return m, tbl

    def _serve_manifest(self, conn: socket.socket, head_only: bool = False) -> None:
        try:
            m, _tbl = self._load_manifest_and_table()
        except Exception as e:
            self._send_simple_error(conn, 503, f"名片生成中，请稍后重试（{type(e).__name__}）")
            return
        if not m:
            self._send_simple_error(conn, 503, "房主尚未准备好整合包名片，请确认 PSL 实例已配置")
            return
        body = json.dumps(m, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        hdr = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "Cache-Control: no-store\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "Server: PSL-PackShare\r\n\r\n"
        ).encode("utf-8")
        self._send_raw(conn, hdr if head_only else hdr + body)

    def _serve_index_html(self, conn: socket.socket, head_only: bool = False) -> None:
        m, _tbl = self._load_manifest_and_table()
        if m:
            st = m.get("stats") or {}
            title = html.escape(str(m.get("name") or "个人服务器整合包"))
            mc = html.escape(str(m.get("mc") or ""))
            loader = html.escape(str(m.get("loader") or ""))
            mods = int(st.get("mods_total") or 0)
            ov = int((m.get("overrides") or {}).get("count") or 0)
            page = (
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                f"<title>PSL 整合包名片 · {title}</title>"
                "<style>body{font-family:system-ui,'Microsoft YaHei',sans-serif;max-width:560px;margin:64px auto;padding:0 24px;color:#1e293b;line-height:1.7}"
                ".card{border:1px solid #dbe4f0;border-radius:12px;padding:24px 28px;background:#fff}"
                "h1{font-size:22px;margin:0 0 6px;color:#0f172a}.meta{color:#475569;font-size:14px}"
                ".pill{display:inline-block;background:#eff6ff;color:#1370f3;border-radius:6px;padding:2px 10px;font-size:13px;margin-top:10px}"
                "p{font-size:14px;margin:14px 0 0}a{color:#1370f3;text-decoration:none}</style></head><body><div class='card'>"
                f"<h1>{title}</h1><div class='meta'>Minecraft {mc} · {loader}</div>"
                f"<div class='pill'>{mods} 个客户端模组 · {ov} 个配置项已就绪</div>"
                "<p>这是由 <b>PSL（个人服务器启动器）</b> 托管的整合包分享地址。在另一台电脑的 PSL 中打开「邀请联机」，把本地址粘贴到好友输入框，即可自动识别并补齐整合包、直接启动游戏进入服务器。</p>"
                "<p>本地址也可以直接粘贴到原版 Minecraft 或任何启动器的「多人游戏 → 添加服务器」中连接（游戏流量走同一个地址）。</p>"
                "<p><a href='/.psl/manifest.json'>查看原始名片 JSON</a></p></div></body></html>"
            ).encode("utf-8")
        else:
            page = (
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>PSL</title></head>"
                "<body style='font-family:sans-serif;padding:40px;color:#334155'>PSL 分享地址已在线，房主整合包名片尚未就绪。</body></html>"
            ).encode("utf-8")
        hdr = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(page)}\r\n"
            "Connection: close\r\n"
            "Cache-Control: no-store\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'\r\n"
            "Server: PSL-PackShare\r\n\r\n"
        ).encode("utf-8")
        self._send_raw(conn, hdr if head_only else hdr + page)

    def _serve_file(self, conn: socket.socket, sha1: str, head_only: bool = False, range_hdr: str = "") -> None:
        _m, tbl = self._load_manifest_and_table()
        ent = (tbl or {}).get(sha1)
        if not ent:
            self._send_simple_error(conn, 404, "文件不在当前分享清单中")
            return

        fobj = None
        total_size = 0
        mem_data = b""
        try:
            if ent.get("kind") == "bytes":
                mem_data = ent.get("data") or b""
                total_size = len(mem_data)
            else:
                p = Path(ent.get("path") or "")
                fobj = open(p, "rb")
                total_size = int(os_fstat_size(fobj))
        except Exception:
            if fobj is not None:
                try:
                    fobj.close()
                except Exception:
                    pass
            self._send_simple_error(conn, 404, "文件当前不可用")
            return

        start, end = 0, max(0, total_size - 1)
        status = 200
        extra = ""
        if range_hdr:
            r_raw = range_hdr.strip()
            rm = _RANGE_RE.match(r_raw) if len(r_raw) <= 64 else None
            r_start = r_end = 0
            if rm:
                try:
                    r_start = int(rm.group(1))
                    r_end = int(rm.group(2)) if rm.group(2) else total_size - 1
                except Exception:
                    rm = None
            if not rm:
                if fobj:
                    fobj.close()
                self._send_simple_error(conn, 416, "Range 格式不支持")
                return
            if r_start >= total_size or r_start > r_end or r_end >= total_size:
                if fobj:
                    fobj.close()
                self._send_simple_error(conn, 416, "Range 越界")
                return
            start, end = r_start, r_end
            status = 206
            extra = f"Content-Range: bytes {start}-{end}/{total_size}\r\n"

        length = 0 if total_size == 0 else (end - start + 1)
        hdr = (
            f"HTTP/1.1 {status} {_STATUS_TEXT.get(status, 'OK')}\r\n"
            "Content-Type: application/octet-stream\r\n"
            f"Content-Length: {length}\r\n"
            f"{extra}"
            "Accept-Ranges: bytes\r\n"
            "Connection: close\r\n"
            "Cache-Control: no-store\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "Server: PSL-PackShare\r\n\r\n"
        ).encode("utf-8")
        try:
            conn.sendall(hdr)
            if head_only or length == 0:
                return
            conn.settimeout(90.0)
            if mem_data:
                view = memoryview(mem_data)[start:start + length]
                conn.sendall(view)
            else:
                fobj.seek(start)
                left = length
                while left > 0 and not self._stop.is_set():
                    chunk = fobj.read(min(262144, left))
                    if not chunk:
                        break
                    conn.sendall(chunk)
                    left -= len(chunk)
        except Exception:
            pass
        finally:
            if fobj is not None:
                try:
                    fobj.close()
                except Exception:
                    pass


def os_fstat_size(fobj) -> int:
    import os
    return int(os.fstat(fobj.fileno()).st_size)


# ---------------------------------------------------------------------------
# 模块级单例
# ---------------------------------------------------------------------------

_SINGLETON_LOCK = threading.RLock()
_MUX: PackMux | None = None


def ensure_mux(local_mc_port: int = 25565, mgr=None) -> PackMux:
    global _MUX
    with _SINGLETON_LOCK:
        if _MUX is not None and _MUX.status().get("running"):
            if local_mc_port:
                _MUX.local_mc_port = int(local_mc_port)
            if mgr is not None:
                _MUX.mgr = mgr
            return _MUX
        m = PackMux()
        m.start(local_mc_port=int(local_mc_port or 25565), mgr=mgr)
        _MUX = m
        return m


def stop_mux() -> None:
    global _MUX
    with _SINGLETON_LOCK:
        m, _MUX = _MUX, None
    if m is not None:
        m.stop()


def mux_status() -> dict:
    with _SINGLETON_LOCK:
        if _MUX is None:
            return {"running": False, "port": 0, "local_mc_port": 0, "active_conns": 0}
        return _MUX.status()
