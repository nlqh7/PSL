# -*- coding: utf-8 -*-
"""桌面入口：检测/启动本地后端并打开应用窗口。"""
import os, sys, json, time, threading, subprocess, webbrowser
from pathlib import Path
from http.server import ThreadingHTTPServer
from .config import BASE, LOG_DIR, SETTINGS_FILE, load_settings, save_settings
from .manager import ServerManager
from .web import Handler, init_web, SHUTDOWN_EVENT
from .tunnel import init_tunnel

MGR = ServerManager()
init_web(MGR)
init_tunnel(MGR)
WEBVIEW_WINDOW = None
class JsApi:
    """暴露给页面标题栏按钮（pywebview 原生窗口控制）。"""
    def minimize(self):
        try:
            if WEBVIEW_WINDOW is not None:
                WEBVIEW_WINDOW.minimize()
        except Exception:
            pass
        return True

    def toggle_max(self):
        try:
            if WEBVIEW_WINDOW is not None:
                if getattr(WEBVIEW_WINDOW, "_gf_max", False):
                    WEBVIEW_WINDOW.restore()
                    WEBVIEW_WINDOW._gf_max = False
                else:
                    WEBVIEW_WINDOW.maximize()
                    WEBVIEW_WINDOW._gf_max = True
        except Exception:
            pass
        return True

    def close(self):
        try:
            if WEBVIEW_WINDOW is not None:
                WEBVIEW_WINDOW.destroy()
        except Exception:
            pass
        return True


def _chrome_profile_dir():
    """把浏览器运行数据放到用户本地目录，不污染项目根目录。"""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    d = Path(base) / "MCKaiFuTai" / "chrome-profile"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return d


def _find_browser_exe():
    pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    cands = [
        os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(local, "Google", "Chrome", "Application", "chrome.exe") if local else "",
        os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    for c in cands:
        if c and os.path.exists(c):
            return c
    return None


def _launch_app_window(url):
    """用 Chrome/Edge 的 --app 模式打开无地址栏的独立桌面窗口（比 WebView2 稳定，不黑屏）。"""
    exe = _find_browser_exe()
    if not exe:
        try:
            webbrowser.open(url)
        except Exception:
            pass
        return False
    args = [exe, f"--app={url}", f"--user-data-dir={_chrome_profile_dir()}", "--window-size=1380,880",
            "--no-first-run", "--no-default-browser-check",
            "--disable-features=Translate,msEdgeTranslate", "--disable-extensions"]
    try:
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        return True
    except Exception:
        try:
            webbrowser.open(url)
        except Exception:
            pass
        return False


def main():
    global WEBVIEW_WINDOW
    s = load_settings()
    if not SETTINGS_FILE.exists():
        save_settings(s)
    port = int(s.get("http_port", 17890))
    url = f"http://127.0.0.1:{port}/"

    def _log_scheduler(msg):
        try:
            LOG_DIR.mkdir(exist_ok=True)
            with open(LOG_DIR / "backup_scheduler.log", "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
        except Exception:
            pass

    def _backup_scheduler():
        last_logged = None
        while not SHUTDOWN_EVENT.is_set():
            try:
                res = MGR.auto_backup_tick()
                if isinstance(res, dict) and res.get("ok") is False:
                    msg = f"自动备份失败：{res.get('error')}"
                    if msg != last_logged:
                        _log_scheduler(msg)
                        last_logged = msg
                elif isinstance(res, dict) and res.get("ok"):
                    last_logged = None
            except Exception as e:
                msg = f"自动备份调度异常：{type(e).__name__}: {e}"
                if msg != last_logged:
                    _log_scheduler(msg)
                    last_logged = msg
            if SHUTDOWN_EVENT.wait(20):
                break

    # 先探测是否已有本软件后端在监听（校验 service/api_version，避免误连其它程序或重复绑定）
    def _is_own_backend():
        try:
            import urllib.request as _ur, json as _json
            with _ur.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.2) as _r:
                d = _json.loads(_r.read().decode("utf-8"))
                return d.get("service") == "mc-kai-fu-tai" and int(d.get("api_version") or 0) >= 2
        except Exception:
            return False

    already = _is_own_backend()
    if not already:
        class _ExclusiveHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = False
            allow_reuse_port = False
        try:
            httpd = _ExclusiveHTTPServer(("127.0.0.1", port), Handler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            threading.Thread(target=_backup_scheduler, daemon=True).start()
        except OSError as e:
            if _is_own_backend():
                already = True
                print("[MCServerClient] 已有实例在运行，复用端口：", e, flush=True)
            else:
                print(f"[MCServerClient] 端口 {port} 已被其他程序占用，且不是 MC 开服台后端：{e}", flush=True)
                return

    no_ui = os.environ.get("MCSC_NO_BROWSER") == "1"
    if no_ui or "--browser" in sys.argv:
        print(f"[MCServerClient] {url}", flush=True)
        if not no_ui:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        if already:
            return
        try:
            while not SHUTDOWN_EVENT.wait(0.5):
                pass
        finally:
            from . import tunnel
            tunnel.stop_tunnel()
        return

    if already and "--open-ui" not in sys.argv and "--browser" not in sys.argv and "--app" not in sys.argv:
        print(f"[MCServerClient] 后端已在运行，不重复打开窗口：{url}", flush=True)
        return
    mode = s.get("desktop_mode", "browser")
    if "--app" in sys.argv:
        _launch_app_window(url)
        return
    if not already and mode == "browser":
        try:
            webbrowser.open(url)
        except Exception:
            pass
        while not SHUTDOWN_EVENT.wait(0.5):
            pass
        return
    if mode == "pywebview" or "--pywebview" in sys.argv:
        try:
            # 不传 --disable-gpu（已知会诱发 WebView2 0x80000003 崩溃）
            os.environ.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)
            import webview
            WEBVIEW_WINDOW = webview.create_window(
                "PSL · 个人服务器启动器", url,
                width=1380, height=880, min_size=(1040, 680),
                frameless=True, easy_drag=False, js_api=JsApi(),
                background_color="#121214",
            )
            print(f"[MCServerClient] pywebview -> {url}", flush=True)
            webview.start()
            return
        except Exception as e:
            print("[MCServerClient] pywebview 不可用，改用 Chrome 应用窗口：", e, flush=True)

    if already:
        _launch_app_window(url)
        return
    print(f"[MCServerClient] app window -> {url}", flush=True)
    _launch_app_window(url)
    try:
        while not SHUTDOWN_EVENT.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
