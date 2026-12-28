﻿using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace MCKaiFuTai
{
    /// <summary>PCL 风格无边框窗口：自绘标题栏按钮 + WebView2 渲染本地界面 + 托盘生命周期。</summary>
    public sealed class MainWindow : Form
    {
        private const int WM_NCHITTEST = 0x84;
        private const int WM_NCLBUTTONDOWN = 0xA1;
        private const int WM_QUERYENDSESSION = 0x0011;
        private const int WM_ENDSESSION = 0x0016;
        private const int WM_SYSCOMMAND = 0x0112;
        private const int SC_MINIMIZE = 0xF020;
        private const int SC_RESTORE = 0xF120;
        private const int SW_SHOW = 5;
        private const int SW_MINIMIZE = 6;
        private const int SW_RESTORE = 9;
        private const int WS_MINIMIZEBOX = 0x00020000;
        private const int WS_MAXIMIZEBOX = 0x00010000;
        private const int WS_SYSMENU = 0x00080000;
        private const int WS_CAPTION = 0x00C00000;
        private const int WS_THICKFRAME = 0x00040000;
        private const int WM_NCCALCSIZE = 0x0083;
        [StructLayout(LayoutKind.Sequential)]
        private struct NativeRect { public int Left, Top, Right, Bottom; }
        [StructLayout(LayoutKind.Sequential)]
        private struct NcCalcSizeParams { public NativeRect rgrc0, rgrc1, rgrc2; }
        private const int HTCLIENT = 1;
        private const int HTCAPTION = 2;
        private const int HTLEFT = 10, HTRIGHT = 11, HTTOP = 12, HTTOPLEFT = 13, HTTOPRIGHT = 14,
                          HTBOTTOM = 15, HTBOTTOMLEFT = 16, HTBOTTOMRIGHT = 17;

        [DllImport("user32.dll")]
        private static extern bool ReleaseCapture();
        [DllImport("user32.dll")]
        private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);
        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
        [DllImport("user32.dll")]
        private static extern bool IsZoomed(IntPtr hWnd);
        [DllImport("user32.dll")]
        private static extern bool IsIconic(IntPtr hWnd);
        [DllImport("user32.dll")]
        private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);
        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool ShutdownBlockReasonCreate(IntPtr hWnd, string pwszReason);
        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool ShutdownBlockReasonDestroy(IntPtr hWnd);

        private readonly string _url;
        private readonly Uri _allowedOrigin;
        private readonly string _stateFile;
        private readonly EventWaitHandle _showEvent;
        // 首次/无窗口尺寸存档时默认最大化铺满工作区（避免默认普通窗偏小）；
        // 用户手动调整尺寸或还原后关闭，SaveWindowState 会写入 m=0 与用户尺寸，后续优先尊重用户习惯。
        private bool _startMaximized = true;
        private WebView2 _webView;
        private readonly Label _splash;
        private Task<bool> _backendTask;
        private string _backendError;
        private bool _wvRevealed;
        private bool _userMinimizedDuringLoad;
        private SplashIconWindow _splashIcon;
        private Rectangle _savedNormalBounds = Rectangle.Empty;
        private bool _pendingRestoreBounds;
        private bool _boundsFixQueued;
        private NotifyIcon _tray;
        private PslTrayMenuBundle _trayMenu;
        private System.Windows.Forms.Timer _trayTimer;
        private bool _darkTheme;
        private bool _nativeClosePromptOpen;
        private bool _reallyExit;
        private bool _exitFlow;
        private bool _initBusy;
        private bool _stopBusy;
        private bool _trayPolling;
        private bool _trayHintShown;
        private bool _sessionStop;
        private bool _everRevealed;
        private bool _webRecovering;
        private readonly Queue<DateTime> _webCrashTimes = new Queue<DateTime>();
        private System.Windows.Forms.Timer _splashRevealTimer;
        private int _lastTaskbarPct = -1;
        private static readonly Color LightBg = Color.FromArgb(244, 247, 252);
        private static readonly Color SplashBg = Color.FromArgb(41, 46, 57);
        private static readonly Color DarkBg = Color.FromArgb(19, 23, 32);

        public MainWindow(string url, EventWaitHandle showEvent)
        {
            _url = url;
            _showEvent = showEvent;
            var startUri = new Uri(url);
            _allowedOrigin = new Uri(startUri.GetLeftPart(UriPartial.Authority) + "/");
            Text = "PSL · 个人服务器启动器";
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = LightBg;
            Padding = new Padding(0);
            DoubleBuffered = true;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            float scale = 1f;
            using (var g = CreateGraphics()) scale = g.DpiX / 96f;
            var wa = Screen.PrimaryScreen.WorkingArea;
            int w = Math.Min((int)(1380 * scale), (int)(wa.Width * 0.94));
            int h = Math.Min((int)(880 * scale), (int)(wa.Height * 0.90));
            MinimumSize = new Size((int)(1040 * scale), (int)(680 * scale));
            Size = new Size(w, h);
            _stateFile = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MCKaiFuTai", "window.txt");
            LoadWindowState();

            // 完全仿照 PCL：预启动仅桌面正中浮一张原版程序图标（无背景框/无字/无进度条），
            // 主界面壳在后台并行加载，首帧就绪后直接交叉淡入主窗并做 PCL 原版 Y/-4° 回弹入场。
            Opacity = 0;
            _webView = new WebView2 { Dock = DockStyle.Fill, Visible = true };
            _splash = new Label
            {
                Dock = DockStyle.Fill,
                Text = "",
                TextAlign = ContentAlignment.MiddleCenter,
                ForeColor = Color.FromArgb(70, 86, 110),
                BackColor = LightBg,
                Font = new Font("Microsoft YaHei UI", 12.5f, FontStyle.Regular),
                Visible = false,
            };
            Controls.Add(_webView);
            Controls.Add(_splash);

            InitTray();

            Shown += async (s, e) =>
            {
                ShowSplashIcon(scale);
                if (_startMaximized) WindowState = FormWindowState.Maximized;
                StartShowListener();
                await InitWebViewAsync();
            };
            Resize += (s, e) =>
            {
                if (WindowState == FormWindowState.Normal) MaximizedBounds = Screen.FromControl(this).WorkingArea;
            };
        }

        /* ---------------- 托盘 ---------------- */
        private void InitTray()
        {
            _trayMenu = PslTrayMenuFactory.Create(
                delegate { RestoreFromTray(); },
                async delegate { await StopServerFromTrayAsync(); },
                delegate { BeginExitFlow(true); },
                delegate { ExitShellOnly(); });

            Icon icon = null;
            try { icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
            if (icon == null) icon = SystemIcons.Application;
            _tray = new NotifyIcon
            {
                Icon = icon,
                Text = "PSL · 个人服务器启动器",
                Visible = true,
            };
            _tray.DoubleClick += delegate { RestoreFromTray(); };
            _tray.MouseUp += delegate(object s, MouseEventArgs e)
            {
                if (e.Button == MouseButtons.Right && _trayMenu != null) _trayMenu.ShowPopup(Cursor.Position);
            };

            _trayTimer = new System.Windows.Forms.Timer { Interval = 2000 };
            _trayTimer.Tick += async delegate
            {
                if (_trayPolling || _exitFlow) return;
                _trayPolling = true;
                try
                {
                    bool running = await Task.Run(() => BackendHost.IsServerRunning());
                    if (!_exitFlow) UpdateTrayState(running, null);
                }
                catch { }
                finally { _trayPolling = false; }
            };
            _trayTimer.Start();
        }

        private void UpdateTrayState(bool running, string statusOverride)
        {
            if (_trayMenu != null)
                _trayMenu.SetStatus(statusOverride ?? (running ? "服务器运行中" : "服务器未运行"),
                    running ? "running" : (statusOverride != null ? "busy" : "idle"), running && !_stopBusy);
            if (_tray != null) _tray.Text = running ? "PSL · 服务器运行中" : "PSL";
        }

        private async Task StopServerFromTrayAsync()
        {
            if (_stopBusy) return;
            int choice = PslMessageDialog.ShowDialogPcl(
                Visible && WindowState != FormWindowState.Minimized ? this : null,
                "停止当前服务器",
                "确认停止当前服务器？\r\n在线玩家会被断开，服务端会先保存世界进度。",
                new[] { "停止服务器", "取消" }, true, _darkTheme, 2);
            if (choice != 1) return;
            _stopBusy = true;
            UpdateTrayState(true, "正在停止服务器…");
            bool ok = false;
            try { ok = await Task.Run(() => BackendHost.StopServer(35000)); } catch { }
            _stopBusy = false;
            bool running = false;
            try { running = await Task.Run(() => BackendHost.IsServerRunning()); } catch { }
            UpdateTrayState(running, running ? "服务器仍在运行（停止未完成）" : "服务器已停止");
            if (_tray != null)
            {
                _tray.ShowBalloonTip(2800, "PSL",
                    ok ? "服务器已安全停止。" : "未能确认服务器已停止，请打开主窗口查看。",
                    ok ? ToolTipIcon.Info : ToolTipIcon.Warning);
            }
        }

        private void MinimizeToTray()
        {
            // 保留 WebView2 与当前页面状态：恢复时直接显示，绝不重建网页（避免闪屏/像刷新）
            if (WindowState != FormWindowState.Minimized) WindowState = FormWindowState.Minimized;
            Hide();
            ShowInTaskbar = false;
            if (!_trayHintShown && _tray != null)
            {
                _tray.ShowBalloonTip(2600, "PSL 仍在后台运行",
                    "服务器保持运行，窗口已收进系统托盘；双击托盘图标即可回到原界面。", ToolTipIcon.Info);
                _trayHintShown = true;
            }
        }

        private void RestoreFromTray()
        {
            if (IsDisposed || _reallyExit) return;
            if (!Visible)
            {
                ShowInTaskbar = true;
                Show();
            }
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            Activate();
            BringToFront();
            if (_webView == null && !_initBusy)
            {
                CreateWebViewControl();
                var ignored = InitWebViewAsync();
            }
        }

        private void CreateWebViewControl()
        {
            if (_webView != null) return;
            _webView = new WebView2 { Dock = DockStyle.Fill, Visible = false };
            Controls.Add(_webView);
            _splash.Text = "PSL 个人服务器启动器   ·   正在恢复窗口…";
            _splash.Visible = true;
            _splash.BringToFront();
        }

        protected override void OnClientSizeChanged(EventArgs e)
        {
            base.OnClientSizeChanged(e);
            // 自定义 WM_NCCALCSIZE 后 WinForms 非客户区缓存可能滞后，显式把 WebView2 钉在客户区原点 (0,0)
            if (_webView != null && !IsDisposed)
                _webView.Bounds = new Rectangle(0, 0, ClientSize.Width, ClientSize.Height);
        }

        protected override CreateParams CreateParams
        {
            get
            {
                // 恢复 WS_CAPTION + WS_THICKFRAME：DWM 只为带 WS_CAPTION 的窗口做最小化飞入任务栏/
                // 任务栏点击还原的原生过渡动画与圆角阴影；原生标题栏外观在 WM_NCCALCSIZE 中扩展客户区抹掉。
                CreateParams cp = base.CreateParams;
                cp.Style |= WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU;
                return cp;
            }
        }

        protected override void SetVisibleCore(bool value)
        {
            // WinForms 在最小化到托盘后第一次 Show() 时可能以 Minimized 状态恢复，统一回到正常尺寸
            if (value && !Visible && WindowState == FormWindowState.Minimized && ShowInTaskbar)
                WindowState = FormWindowState.Normal;
            base.SetVisibleCore(value);
        }

        /// <summary>最小化到托盘时释放 WebView2 控件，降低常驻内存；恢复时重建并回到本地界面。</summary>
        private void ReleaseWebView()
        {
            var wv = _webView;
            _webView = null;
            if (wv != null)
            {
                try { Controls.Remove(wv); wv.Dispose(); } catch { }
            }
            _splash.Text = "PSL 个人服务器启动器   ·   正在后台运行…";
            _splash.Visible = true;
            _splash.BringToFront();
        }

        /* ---------------- 退出流程 ---------------- */
        private void PromptServerRunningClose()
        {
            if (_nativeClosePromptOpen || _exitFlow || _reallyExit || IsDisposed) return;
            _nativeClosePromptOpen = true;

            // 兜底解锁计时器：防止网页崩溃或消息丢失导致确认标记永久卡住
            try
            {
                var guard = new System.Windows.Forms.Timer { Interval = 60000 };
                guard.Tick += delegate
                {
                    try { guard.Stop(); guard.Dispose(); } catch { }
                    _nativeClosePromptOpen = false;
                };
                guard.Start();
            }
            catch { }

            bool startedWeb = false;
            try
            {
                if (_webView != null && !_webView.IsDisposed && _webView.CoreWebView2 != null && _wvRevealed)
                {
                    startedWeb = true;
                    var t = _webView.CoreWebView2.ExecuteScriptAsync("window.__pslNativeCloseConfirm ? window.__pslNativeCloseConfirm() : false");
                    t.ContinueWith(task =>
                    {
                        bool ok = false;
                        try { ok = task.Status == TaskStatus.RanToCompletion && !string.IsNullOrEmpty(task.Result) && task.Result.Contains("true"); } catch { }
                        if (!ok)
                        {
                            try
                            {
                                BeginInvoke((Action)(() =>
                                {
                                    if (!_nativeClosePromptOpen || IsDisposed) return;
                                    _nativeClosePromptOpen = false;
                                    ShowCloseFallbackDialog();
                                }));
                            }
                            catch { }
                        }
                    }, TaskScheduler.Default);
                }
            }
            catch { startedWeb = false; }

            if (!startedWeb)
            {
                _nativeClosePromptOpen = false;
                ShowCloseFallbackDialog();
            }
        }

        private void ShowCloseFallbackDialog()
        {
            if (_exitFlow || _reallyExit || IsDisposed) return;
            IWin32Window owner = Visible && WindowState != FormWindowState.Minimized ? (IWin32Window)this : null;
            int r = PslMessageDialog.ShowDialogPcl(owner, "服务器正在运行",
                "可以直接停止服务器并退出，或最小化到托盘让服务器继续在后台运行。",
                new[] { "停止并退出", "最小化到托盘", "取消" }, false, _darkTheme, 3);
            if (r == 1) BeginExitFlow(true);
            else if (r == 2) MinimizeToTray();
        }

        private void BeginExitFlow(bool stopServer)
        {
            if (_exitFlow) return;
            _exitFlow = true;
            if (_trayMenu != null) _trayMenu.SetStatus("正在退出…", "busy", false);
            Task.Run(() =>
            {
                bool ok = true;
                try
                {
                    bool running = BackendHost.IsServerRunning();
                    if (stopServer || running) ok = BackendHost.StopServer(35000);
                    if (ok) BackendHost.TryShutdownBackend();
                }
                catch { ok = false; }
                try
                {
                    BeginInvoke((Action)(() =>
                    {
                        if (!ok)
                        {
                            _exitFlow = false;
                            if (!Visible) RestoreFromTray();
                            bool runningNow = false;
                            try { runningNow = BackendHost.IsServerRunning(); } catch { }
                            UpdateTrayState(runningNow, null);
                            PslMessageDialog.ShowDialogPcl(
                                Visible && WindowState != FormWindowState.Minimized ? this : null,
                                "退出已取消",
                                "未能确认服务器已停止，已取消退出。\r\n请回到主窗口查看状态后再试。",
                                new[] { "确定" }, true, _darkTheme, 1);
                            return;
                        }
                        _reallyExit = true;
                        if (_tray != null) _tray.Visible = false;
                        Close();
                    }));
                }
                catch { }
            });
        }

        private void ExitShellOnly()
        {
            if (_exitFlow) return;
            _reallyExit = true;
            if (_tray != null) _tray.Visible = false;
            Close();
        }

        /* ---------------- Windows 关机/注销保护 ---------------- */
        private void BeginSessionStop()
        {
            if (_sessionStop) return;
            _sessionStop = true;
            Task.Run(() =>
            {
                bool ok = false;
                try { ok = BackendHost.StopServer(35000); } catch { }
                try
                {
                    BeginInvoke((Action)(() =>
                    {
                        if (ok)
                        {
                            try { ShutdownBlockReasonDestroy(Handle); } catch { }
                            try { BackendHost.TryShutdownBackend(); } catch { }
                            _sessionStop = false;
                            _reallyExit = true;
                            if (_tray != null) _tray.Visible = false;
                            try { Close(); } catch { }
                        }
                        else
                        {
                            _sessionStop = false;
                            if (_tray != null)
                            {
                                _tray.ShowBalloonTip(4500, "PSL",
                                    "服务器未能确认停止；为保护存档仍阻止关机。请手动停止服务器后再关机。", ToolTipIcon.Warning);
                            }
                        }
                    }));
                }
                catch { }
            });
        }

        /* ---------------- 窗口状态 ---------------- */
        private void LoadWindowState()
        {
            try
            {
                if (!File.Exists(_stateFile)) return;
                var parts = File.ReadAllText(_stateFile).Trim().Split(';');
                if (parts.Length < 5) return;
                int l, t, w, h, m;
                if (!int.TryParse(parts[0], out l) || !int.TryParse(parts[1], out t) ||
                    !int.TryParse(parts[2], out w) || !int.TryParse(parts[3], out h) ||
                    !int.TryParse(parts[4], out m)) return;
                if (w < MinimumSize.Width || h < MinimumSize.Height) return;
                var rect = new Rectangle(l, t, w, h);
                bool visible = false;
                foreach (var sc in Screen.AllScreens)
                {
                    var inter = Rectangle.Intersect(sc.WorkingArea, rect);
                    if (inter.Width >= 120 && inter.Height >= 80) { visible = true; break; }
                }
                if (!visible) return;
                StartPosition = FormStartPosition.Manual;
                Bounds = rect;
                _startMaximized = m == 1;
            }
            catch { }
        }

        private void SaveWindowState()
        {
            try
            {
                var b = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
                Directory.CreateDirectory(Path.GetDirectoryName(_stateFile));
                File.WriteAllText(_stateFile,
                    b.Left + ";" + b.Top + ";" + b.Width + ";" + b.Height + ";" + (WindowState == FormWindowState.Maximized ? 1 : 0));
            }
            catch { }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            SaveWindowState();
            if (_reallyExit)
            {
                base.OnFormClosing(e);
                return;
            }
            bool running = false;
            try { running = BackendHost.IsServerRunning(); } catch { }
            if (running)
            {
                e.Cancel = true;
                PromptServerRunningClose();
                return;
            }
            // 没有服务器运行：若后端由本外壳启动，则优雅关闭后退出，避免空闲常驻。
            e.Cancel = true;
            BeginExitFlow(false);
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            SetTaskbarProgress(0);
            try { if (_splashIcon != null && !_splashIcon.IsDisposed) { _splashIcon.Close(); _splashIcon.Dispose(); } } catch { }
            try { if (_trayTimer != null) { _trayTimer.Stop(); _trayTimer.Dispose(); } } catch { }
            try { if (_splashRevealTimer != null) { _splashRevealTimer.Stop(); _splashRevealTimer.Dispose(); _splashRevealTimer = null; } } catch { }
            try { if (_tray != null) { _tray.Visible = false; _tray.Dispose(); _tray = null; } } catch { }
            try { if (_trayMenu != null) { _trayMenu.Dispose(); _trayMenu = null; } } catch { }
            base.OnFormClosed(e);
        }

        protected override void OnLoad(EventArgs e)
        {
            base.OnLoad(e);
            var wa = Screen.FromHandle(Handle).WorkingArea;
            MaximizedBounds = wa;
            if (Bounds.Right > wa.Right - 24 || Bounds.Bottom > wa.Bottom - 24 || Bounds.Left < wa.Left - Bounds.Width / 2 || Bounds.Top < wa.Top - 20)
            {
                int w = Math.Min(Width, wa.Width - 40);
                int h = Math.Min(Height, wa.Height - 40);
                Bounds = new Rectangle(wa.Left + (wa.Width - w) / 2, wa.Top + (wa.Height - h) / 2, w, h);
            }
        }

        private void StartShowListener()
        {
            var th = new Thread(() =>
            {
                while (true)
                {
                    bool signaled;
                    try { signaled = _showEvent.WaitOne(500); }
                    catch { break; }
                    if (IsDisposed) break;
                    if (!signaled) continue;
                    if (IsDisposed) break;
                    try { BeginInvoke((Action)RestoreFromTray); }
                    catch { break; }
                }
            });
            th.IsBackground = true;
            th.Start();
        }

        private Task<bool> StartBackendTask()
        {
            if (_backendTask == null)
            {
                _backendTask = Task.Run(() =>
                {
                    try
                    {
                        string err;
                        bool ok = BackendHost.EnsureStarted(out err);
                        _backendError = err;
                        return ok;
                    }
                    catch (Exception ex)
                    {
                        _backendError = ex.Message;
                        return false;
                    }
                });
            }
            return _backendTask;
        }

        /* ---------------- WebView2 ---------------- */
        private async Task InitWebViewAsync()
        {
            var wv = _webView;
            if (wv == null || _initBusy) return;
            _initBusy = true;
            StartBackendTask(); // 立即后台启动/探测后端，与 WebView2 环境初始化并行
            try
            {
                try { wv.DefaultBackgroundColor = LightBg; } catch { }
                var userData = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "MCKaiFuTai", "webview2");
                Directory.CreateDirectory(userData);
                // 保持 WebView2 默认安全隔离（不关闭 Chromium 沙箱）。
                string args = "--disable-features=Translate,msEdgeTranslate --disable-extensions";
                var dbg = Environment.GetEnvironmentVariable("MCSC_DEBUG_PORT");
                if (!string.IsNullOrEmpty(dbg)) args += " --remote-debugging-port=" + dbg;
                var logFile = Environment.GetEnvironmentVariable("MCSC_WEBVIEW_LOG");
                if (!string.IsNullOrEmpty(logFile)) args += " --enable-logging --v=1 --log-file=" + logFile;
                var opts = new CoreWebView2EnvironmentOptions(args);
                var env = await CoreWebView2Environment.CreateAsync(null, userData, opts);
                if (wv != _webView) return;
                await wv.EnsureCoreWebView2Async(env);
                if (wv != _webView) return;
                var st = wv.CoreWebView2.Settings;
                st.AreDefaultContextMenusEnabled = false;
                st.IsStatusBarEnabled = false;
                st.IsZoomControlEnabled = false;
                st.AreDevToolsEnabled = !string.IsNullOrEmpty(dbg);
                st.IsSwipeNavigationEnabled = false;
                wv.CoreWebView2.PermissionRequested += (ps, pe) =>
                {
                    pe.State = CoreWebView2PermissionState.Deny;
                    pe.Handled = true;
                };

                // 防止同一 user-data-dir 的残留 WebView2 浏览器进程向新窗口提供旧版 JS/CSS（旧内存/磁盘缓存
                // 与新 DOM 混跑曾导致「启动服务器 + 设置」旧模板与侧栏/内容串页）。每次启动先清 HTTP 缓存再导航。
                try
                {
                    await wv.CoreWebView2.Profile.ClearBrowsingDataAsync(
                        CoreWebView2BrowsingDataKinds.DiskCache |
                        CoreWebView2BrowsingDataKinds.CacheStorage |
                        CoreWebView2BrowsingDataKinds.ServiceWorkers);
                }
                catch { }

                wv.CoreWebView2.NavigationStarting += (s, e) =>
                {
                    if (!IsSameOrigin(e.Uri)) e.Cancel = true;
                };
                wv.CoreWebView2.NewWindowRequested += (s, e) => { e.Handled = true; };
                wv.CoreWebView2.WebMessageReceived += OnWebMessage;
                wv.CoreWebView2.ProcessFailed += (s, e) =>
                {
                    if (IsDisposed || wv != _webView || _reallyExit || _exitFlow) return;
                    string kind = e.ProcessFailedKind.ToString();
                    try { BeginInvoke((Action)(() => ScheduleWebRecovery("渲染进程异常退出（" + kind + "）"))); } catch { }
                };
                wv.CoreWebView2.NavigationCompleted += (s, e) =>
                {
                    if (IsDisposed || wv != _webView || _reallyExit || _exitFlow || e.IsSuccess) return;
                    // 新导航取代旧导航产生的取消（OperationCanceled）属正常行为，不触发恢复、不打开浏览器
                    if (e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled) return;
                    try { BeginInvoke((Action)(() => ScheduleWebRecovery("页面加载未完成（" + e.WebErrorStatus + "）"))); } catch { }
                };

                // WebView2 全程保持可见（避免隐藏渲染器冻结动画/节流定时器），主窗口 Opacity=0 藏在后台；
                // 等首页数据渲染完成（splash-done）再揭开主窗，避免先露出空壳再二次蹦按钮的闪烁。
                _wvRevealed = false;
                wv.Visible = true;

                bool backendOk = false;
                try { backendOk = await StartBackendTask(); } catch { }
                if (IsDisposed || wv != _webView || _reallyExit) return;
                if (!backendOk)
                {
                    int br = PslMessageDialog.ShowDialogPcl(this, "启动失败",
                        string.IsNullOrEmpty(_backendError) ? "本地服务启动失败，请稍后重试。" : _backendError,
                        new[] { "重试", "退出" }, true, _darkTheme, 1);
                    if (IsDisposed || _reallyExit || _exitFlow) return;
                    if (br == 1)
                    {
                        _backendTask = null;
                        _backendError = null;
                        _initBusy = false;
                        var ignoredRetry = RecoverWebViewAsync();
                        return;
                    }
                    _reallyExit = true;
                    Close();
                    return;
                }

                string navUrl = _url + (_url.Contains("?") ? "&" : "?") + "_boot=" + DateTimeOffset.UtcNow.ToUnixTimeMilliseconds().ToString();
                wv.CoreWebView2.Navigate(navUrl);
                // 等 splash-done 或 2.5s 安全兜底定时器触发揭幕（防消息丢失卡死在图标预启动态）
                ResetSplashRevealTimer(2500);
            }
            catch (Exception ex)
            {
                if (IsDisposed || wv != _webView || _reallyExit || _exitFlow) return;
                ScheduleWebRecovery("渲染组件初始化异常：" + ex.Message);
            }
            finally
            {
                _initBusy = false;
            }
        }

        private void ResetSplashRevealTimer(int intervalMs)
        {
            try { if (_splashRevealTimer != null) { _splashRevealTimer.Stop(); _splashRevealTimer.Dispose(); } } catch { }
            _splashRevealTimer = null;
            if (IsDisposed || _reallyExit || _exitFlow) return;
            _splashRevealTimer = new System.Windows.Forms.Timer { Interval = intervalMs };
            _splashRevealTimer.Tick += (s, e) =>
            {
                try { if (_splashRevealTimer != null) { _splashRevealTimer.Stop(); _splashRevealTimer.Dispose(); _splashRevealTimer = null; } } catch { }
                RevealWebView();
            };
            _splashRevealTimer.Start();
        }

        private void ScheduleWebRecovery(string reason)
        {
            if (IsDisposed || _reallyExit || _exitFlow || _webRecovering) return;
            var now = DateTime.UtcNow;
            while (_webCrashTimes.Count > 0 && (now - _webCrashTimes.Peek()).TotalMinutes > 2) _webCrashTimes.Dequeue();
            _webCrashTimes.Enqueue(now);
            // 2 分钟内最多自动原地恢复 4 次；仍不行才弹原生对话框由用户决定，绝不自动弹外部浏览器
            if (_webCrashTimes.Count > 4)
            {
                ShowWebFallbackChoice();
                return;
            }
            var ignored = RecoverWebViewAsync();
        }

        private async Task RecoverWebViewAsync()
        {
            if (IsDisposed || _reallyExit || _exitFlow || _webRecovering) return;
            _webRecovering = true;
            int delayMs = 400 + Math.Min(4, Math.Max(1, _webCrashTimes.Count)) * 300;
            try { await Task.Delay(delayMs); } catch { }
            if (IsDisposed || _reallyExit || _exitFlow) { _webRecovering = false; return; }
            try
            {
                try { if (_splashRevealTimer != null) { _splashRevealTimer.Stop(); _splashRevealTimer.Dispose(); _splashRevealTimer = null; } } catch { }

                var old = _webView;
                _webView = null;
                _initBusy = false;
                _wvRevealed = false;
                if (old != null)
                {
                    try { Controls.Remove(old); old.Dispose(); } catch { }
                }

                _backendTask = null;
                _webRecovering = false;
                CreateWebViewControl();
                _splash.Text = "PSL 个人服务器启动器\r\n正在恢复界面…";
                _splash.BackColor = _darkTheme ? DarkBg : LightBg;
                _splash.Visible = true;
                _splash.BringToFront();
                var ignored = InitWebViewAsync();
            }
            catch (Exception ex)
            {
                _webRecovering = false;
                try { BeginInvoke((Action)(() => { if (!IsDisposed) ScheduleWebRecovery(ex.Message); })); } catch { }
            }
        }

        private void ShowWebFallbackChoice()
        {
            if (IsDisposed || _reallyExit || _exitFlow || _webRecovering) return;
            int r = PslMessageDialog.ShowDialogPcl(this, "界面暂时未能正常显示",
                "内嵌界面自动恢复多次仍未成功。\r\n你可以重试恢复界面，或手动选择在浏览器中打开。",
                new[] { "重试", "在浏览器打开", "退出" }, true, _darkTheme, 1);
            if (IsDisposed || _reallyExit || _exitFlow) return;
            if (r == 1)
            {
                _webCrashTimes.Clear();
                var ignored = RecoverWebViewAsync();
            }
            else if (r == 2)
            {
                // 仅在用户明确点击「在浏览器打开」时才打开外部浏览器
                try { System.Diagnostics.Process.Start(_url); } catch { }
            }
            else
            {
                BeginExitFlow(false);
            }
        }

        private bool IsSameOrigin(string raw)
        {
            Uri u;
            if (!Uri.TryCreate(raw, UriKind.Absolute, out u)) return false;
            return string.Equals(u.Scheme, Uri.UriSchemeHttp, StringComparison.OrdinalIgnoreCase)
                && u.Host == _allowedOrigin.Host
                && u.Port == _allowedOrigin.Port;
        }

        [ComImport, Guid("56fdf344-fd6d-11d0-958a-006097c9a090"), ClassInterface(ClassInterfaceType.None)]
        private class TaskbarListInstance { }

        [ComImport, Guid("ea1afb91-9e28-4b86-90e9-9e9f8a5eefaf"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface ITaskbarList3
        {
            [PreserveSig] int HrInit();
            [PreserveSig] int AddTab(IntPtr hwnd);
            [PreserveSig] int DeleteTab(IntPtr hwnd);
            [PreserveSig] int ActivateTab(IntPtr hwnd);
            [PreserveSig] int SetActiveAlt(IntPtr hwnd);
            [PreserveSig] int MarkFullscreenWindow(IntPtr hwnd, bool fFullscreen);
            [PreserveSig] int SetProgressValue(IntPtr hwnd, ulong ullCompleted, ulong ullTotal);
            [PreserveSig] int SetProgressState(IntPtr hwnd, int tbpFlags);
        }

        private ITaskbarList3 _taskbarList3;
        private bool _taskbarInitFailed;

        private void SetTaskbarProgress(int pct)
        {
            try
            {
                if (IsDisposed || !IsHandleCreated) return;
                IntPtr hwnd = Handle;
                if (hwnd == IntPtr.Zero) return;
                if (_taskbarList3 == null)
                {
                    if (_taskbarInitFailed) return;
                    try
                    {
                        _taskbarList3 = (ITaskbarList3)new TaskbarListInstance();
                        _taskbarList3.HrInit();
                    }
                    catch { _taskbarInitFailed = true; _taskbarList3 = null; return; }
                }
                if (pct <= 0)
                {
                    _lastTaskbarPct = -1;
                    _taskbarList3.SetProgressState(hwnd, 0); // TBPF_NOPROGRESS
                }
                else
                {
                    int p = Math.Min(100, Math.Max(1, pct));
                    if (p <= _lastTaskbarPct) return; // 任务栏进度单调递增，不 90→76 倒退跳
                    _lastTaskbarPct = p;
                    _taskbarList3.SetProgressState(hwnd, 2); // TBPF_NORMAL
                    _taskbarList3.SetProgressValue(hwnd, (ulong)p, 100UL);
                }
            }
            catch { }
        }

        private void ShowSplashIcon(float scale)
        {
            try
            {
                if (_splashIcon != null && !_splashIcon.IsDisposed) return;
                _splashIcon = new SplashIconWindow(scale);
                _splashIcon.Show();
            }
            catch { }
        }

        /// <summary>首页数据渲染完成（splash-done）后再揭开主窗：一次性 Opacity=1（不走 15ms 分层窗口淡入，避免子合成层闪烁），
        /// 图标 400ms 淡出；页面内整数像素纯 Y 入场位移仅在首次揭幕播放，原地恢复不重复播。</summary>
        private void RevealWebView()
        {
            if (_wvRevealed || _webView == null || _reallyExit || _exitFlow || IsDisposed) return;
            _wvRevealed = true;
            try { if (_splashRevealTimer != null) { _splashRevealTimer.Stop(); _splashRevealTimer.Dispose(); _splashRevealTimer = null; } } catch { }

            // 先一次性设 Opacity=1，再揭开 WebView2，揭幕瞬间即为完整清晰的不透明界面
            try { Opacity = 1.0; } catch { }
            _webView.Visible = true;
            _webView.BringToFront();
            try { _splash.Visible = false; } catch { }

            // 提到普通 Z 序最顶；只在未被用户手动最小化时显示/恢复，且用 SW_SHOW 保持最大化状态，
            // 绝不调用 SW_RESTORE 把已最大化窗口打回普通尺寸。
            if (!_userMinimizedDuringLoad)
            {
                try
                {
                    if (IsIconic(Handle))
                    {
                        ShowWindow(Handle, SW_RESTORE);
                        Activate();
                    }
                    else
                    {
                        ShowWindow(Handle, SW_SHOW);
                        SetWindowPos(Handle, IntPtr.Zero, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040); // SWP_NOSIZE|SWP_NOMOVE|SWP_SHOWWINDOW
                        Activate();
                    }
                }
                catch { }
            }

            try { if (_splashIcon != null && !_splashIcon.IsDisposed) _splashIcon.FadeOutAndClose(400); } catch { }

            if (!_everRevealed)
            {
                _everRevealed = true;
                // 推迟 50ms 在窗口可见后再播入场位移，确保首帧 rAF 不被节流合并
                try
                {
                    var uiTimer = new System.Windows.Forms.Timer { Interval = 50 };
                    uiTimer.Tick += (s, e) =>
                    {
                        try { uiTimer.Stop(); uiTimer.Dispose(); } catch { }
                        try
                        {
                            if (!IsDisposed && _webView != null && _webView.CoreWebView2 != null)
                                _webView.CoreWebView2.ExecuteScriptAsync("window.__mcscPclEnter && window.__mcscPclEnter();");
                        }
                        catch { }
                    };
                    uiTimer.Start();
                }
                catch { }
            }
        }

        /// <summary>对应 .NET SplashScreen 的逐像素 Alpha 无框图标浮窗（UpdateLayeredWindow），不抢焦点、不出现在任务栏。</summary>
        private sealed class SplashIconWindow : Form
        {
            private const int WS_EX_LAYERED = 0x00080000;
            private const int WS_EX_TOOLWINDOW = 0x00000080;
            private const int WS_EX_NOACTIVATE = 0x08000000;
            private const int ULW_ALPHA = 0x02;
            private const byte AC_SRC_OVER = 0x00;
            private const byte AC_SRC_ALPHA = 0x01;
            private const int SWP_NOACTIVATE = 0x0010;
            private const int SWP_NOZORDER = 0x0004;

            [StructLayout(LayoutKind.Sequential)]
            private struct POINT { public int X, Y; public POINT(int x, int y) { X = x; Y = y; } }
            [StructLayout(LayoutKind.Sequential)]
            private struct SIZE { public int cx, cy; public SIZE(int w, int h) { cx = w; cy = h; } }
            [StructLayout(LayoutKind.Sequential, Pack = 1)]
            private struct BLENDFUNCTION { public byte BlendOp, BlendFlags, SourceConstantAlpha, AlphaFormat; }

            [DllImport("user32.dll", SetLastError = true)]
            private static extern bool UpdateLayeredWindow(IntPtr hwnd, IntPtr hdcDst, ref POINT pptDst, ref SIZE psize,
                IntPtr hdcSrc, ref POINT pptSrc, int crKey, ref BLENDFUNCTION pblend, int dwFlags);
            [DllImport("user32.dll")]
            private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, int uFlags);
            [DllImport("user32.dll")]
            private static extern bool SetLayeredWindowAttributes(IntPtr hwnd, uint crKey, byte bAlpha, uint dwFlags);

            private readonly Bitmap _iconBitmap;
            private System.Windows.Forms.Timer _fadeTimer;

            protected override bool ShowWithoutActivation { get { return true; } }
            protected override CreateParams CreateParams
            {
                get
                {
                    var cp = base.CreateParams;
                    cp.ExStyle |= WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE;
                    return cp;
                }
            }

            public SplashIconWindow(float scale)
            {
                FormBorderStyle = FormBorderStyle.None;
                ShowInTaskbar = false;
                // 预启动期间浮在原前台窗口之上，关闭时与主窗交叉淡入后即销毁，不会残留遮挡
                TopMost = true;
                StartPosition = FormStartPosition.Manual;
                int px = (int)Math.Round(192 * scale);
                Size = new Size(px, px);
                var wa = Screen.FromPoint(Cursor.Position).WorkingArea;
                Location = new Point(wa.Left + (wa.Width - px) / 2, wa.Top + (wa.Height - px) / 2 - (int)(18 * scale));

                _iconBitmap = new Bitmap(px, px, System.Drawing.Imaging.PixelFormat.Format32bppPArgb);
                using (var g = Graphics.FromImage(_iconBitmap))
                {
                    g.Clear(Color.Transparent);
                    g.InterpolationMode = System.Drawing.Drawing2D.InterpolationMode.HighQualityBicubic;
                    g.PixelOffsetMode = System.Drawing.Drawing2D.PixelOffsetMode.HighQuality;
                    g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.HighQuality;
                    g.CompositingQuality = System.Drawing.Drawing2D.CompositingQuality.HighQuality;

                    // 旧版 Icon.ExtractAssociatedIcon().ToBitmap() 只拿 32×32 句柄再放大 9 倍导致严重发糊；
                    // 优先读取 512×512 RGBA 高清主图，找不到再用 256×256 图标句柄直接 DrawIconEx 绘制（不走 ToBitmap）。
                    string baseDir = AppDomain.CurrentDomain.BaseDirectory;
                    string[] pngCandidates =
                    {
                        Path.GetFullPath(Path.Combine(baseDir, "..", "..", "static", "app-icon.png")),
                        Path.GetFullPath(Path.Combine(baseDir, "..", "static", "app-icon.png")),
                        Path.Combine(baseDir, "static", "app-icon.png"),
                        Path.Combine(baseDir, "app-icon.png"),
                    };
                    string foundPng = null;
                    foreach (var p in pngCandidates) { try { if (File.Exists(p)) { foundPng = p; break; } } catch { } }
                    if (foundPng != null)
                    {
                        using (var srcImg = Image.FromFile(foundPng))
                        {
                            g.DrawImage(srcImg, new Rectangle(0, 0, px, px), new Rectangle(0, 0, srcImg.Width, srcImg.Height), GraphicsUnit.Pixel);
                        }
                    }
                    else
                    {
                        using (var ico256 = new Icon(Application.ExecutablePath, new Size(256, 256)))
                        {
                            g.DrawIcon(ico256, new Rectangle(0, 0, px, px));
                        }
                    }
                }
            }

            protected override void OnShown(EventArgs e)
            {
                base.OnShown(e);
                PushFrame(255);
            }

            [StructLayout(LayoutKind.Sequential)]
            private struct BITMAPINFOHEADER
            {
                public uint biSize; public int biWidth, biHeight; public ushort biPlanes, biBitCount;
                public uint biCompression, biSizeImage; public int biXPelsPerMeter, biYPelsPerMeter;
                public uint biClrUsed, biClrImportant;
            }
            [StructLayout(LayoutKind.Sequential)]
            private struct BITMAPINFO { public BITMAPINFOHEADER bmiHeader; public uint bmiColors; }

            [DllImport("gdi32.dll")] private static extern IntPtr CreateDIBSection(IntPtr hdc, ref BITMAPINFO pbmi, uint iUsage, out IntPtr ppvBits, IntPtr hSection, uint dwOffset);

            private void PushFrame(byte alpha)
            {
                if (IsDisposed || !IsHandleCreated || _iconBitmap == null) return;
                IntPtr screenDc = IntPtr.Zero, memDc = IntPtr.Zero, hBmp = IntPtr.Zero, oldBmp = IntPtr.Zero, bitsPtr = IntPtr.Zero;
                try
                {
                    int w = _iconBitmap.Width, h = _iconBitmap.Height;
                    screenDc = GetDC(IntPtr.Zero);
                    memDc = CreateCompatibleDC(screenDc);
                    var bi = new BITMAPINFO
                    {
                        bmiHeader = new BITMAPINFOHEADER
                        {
                            biSize = (uint)Marshal.SizeOf(typeof(BITMAPINFOHEADER)),
                            biWidth = w, biHeight = -h, // 负高度=自顶向下
                            biPlanes = 1, biBitCount = 32, biCompression = 0
                        }
                    };
                    hBmp = CreateDIBSection(screenDc, ref bi, 0, out bitsPtr, IntPtr.Zero, 0);
                    oldBmp = SelectObject(memDc, hBmp);

                    // LockBits 直拷 Format32bppPArgb 预乘 Alpha 像素到 DIB（避免 GetHbitmap 丢 Alpha 产生白底）
                    var rect = new Rectangle(0, 0, w, h);
                    var bd = _iconBitmap.LockBits(rect, System.Drawing.Imaging.ImageLockMode.ReadOnly, System.Drawing.Imaging.PixelFormat.Format32bppPArgb);
                    int stride = bd.Stride;
                    byte[] rowBuf = new byte[w * 4];
                    for (int y = 0; y < h; y++)
                    {
                        Marshal.Copy(new IntPtr(bd.Scan0.ToInt64() + y * stride), rowBuf, 0, w * 4);
                        Marshal.Copy(rowBuf, 0, new IntPtr(bitsPtr.ToInt64() + y * w * 4), w * 4);
                    }
                    _iconBitmap.UnlockBits(bd);

                    var size = new SIZE(w, h);
                    var srcPt = new POINT(0, 0);
                    var dstPt = new POINT(Left, Top);
                    var blend = new BLENDFUNCTION
                    {
                        BlendOp = AC_SRC_OVER,
                        BlendFlags = 0,
                        SourceConstantAlpha = alpha,
                        AlphaFormat = AC_SRC_ALPHA
                    };
                    SetWindowPos(Handle, IntPtr.Zero, Left, Top, size.cx, size.cy, SWP_NOACTIVATE | SWP_NOZORDER);
                    UpdateLayeredWindow(Handle, screenDc, ref dstPt, ref size, memDc, ref srcPt, 0, ref blend, ULW_ALPHA);
                }
                catch { }
                finally
                {
                    if (oldBmp != IntPtr.Zero && memDc != IntPtr.Zero) SelectObject(memDc, oldBmp);
                    if (hBmp != IntPtr.Zero) DeleteObject(hBmp);
                    if (memDc != IntPtr.Zero) DeleteDC(memDc);
                    if (screenDc != IntPtr.Zero) ReleaseDC(IntPtr.Zero, screenDc);
                }
            }

            [DllImport("user32.dll")] private static extern IntPtr GetDC(IntPtr hWnd);
            [DllImport("user32.dll")] private static extern int ReleaseDC(IntPtr hWnd, IntPtr hDC);
            [DllImport("gdi32.dll")] private static extern IntPtr CreateCompatibleDC(IntPtr hDC);
            [DllImport("gdi32.dll")] private static extern bool DeleteDC(IntPtr hDC);
            [DllImport("gdi32.dll")] private static extern IntPtr SelectObject(IntPtr hDC, IntPtr hObject);
            [DllImport("gdi32.dll")] private static extern bool DeleteObject(IntPtr hObject);

            public void FadeOutAndClose(int durationMs)
            {
                if (IsDisposed || _fadeTimer != null) return;
                var sw = System.Diagnostics.Stopwatch.StartNew();
                _fadeTimer = new System.Windows.Forms.Timer { Interval = 15 };
                _fadeTimer.Tick += (s, e) =>
                {
                    double t = Math.Min(1.0, sw.ElapsedMilliseconds / (double)durationMs);
                    byte a = (byte)Math.Round(255 * (1 - t));
                    if (t < 1.0) PushFrame(a);
                    else
                    {
                        _fadeTimer.Stop();
                        _fadeTimer.Dispose();
                        _fadeTimer = null;
                        Close();
                        Dispose();
                    }
                };
                _fadeTimer.Start();
            }

            protected override void Dispose(bool disposing)
            {
                if (disposing)
                {
                    try { if (_fadeTimer != null) { _fadeTimer.Stop(); _fadeTimer.Dispose(); _fadeTimer = null; } } catch { }
                    try { if (_iconBitmap != null) _iconBitmap.Dispose(); } catch { }
                }
                base.Dispose(disposing);
            }
        }

        private void OnWebMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            // 消息桥只接受来自受信任本地界面的来源，拒绝其它页面/框架发来的指令。
            if (!IsSameOrigin(e.Source)) return;
            string msg = null;
            try { msg = e.TryGetWebMessageAsString(); } catch { }
            if (string.IsNullOrEmpty(msg)) return;
            if (msg == "splash-painted")
            {
                // 仅首帧 DOM 骨架完成，首页按钮尚未 renderAll；统一等 splash-done 再揭幕
                return;
            }
            if (msg == "splash-done")
            {
                SetTaskbarProgress(0);
                RevealWebView();
                return;
            }
            if (msg.StartsWith("splash-pct:"))
            {
                int pct;
                if (int.TryParse(msg.Substring("splash-pct:".Length), out pct)) SetTaskbarProgress(pct);
                return;
            }
            switch (msg)
            {
                case "min":
                    // 同步 ShowWindow 走 DWM 原生最小化飞入动画（避免 WindowState setter 的 ShowWindowAsync 跳帧）
                    if (WindowState == FormWindowState.Normal) { _savedNormalBounds = Bounds; _pendingRestoreBounds = true; }
                    ShowWindow(Handle, SW_MINIMIZE);
                    break;
                case "max":
                    if (IsZoomed(Handle) || WindowState == FormWindowState.Maximized)
                    {
                        _pendingRestoreBounds = true;
                        ShowWindow(Handle, SW_RESTORE);
                        ApplySavedNormalBounds();
                        QueueSavedNormalBoundsFix();
                    }
                    else
                    {
                        if (WindowState == FormWindowState.Normal) { _savedNormalBounds = Bounds; _pendingRestoreBounds = false; }
                        ShowWindow(Handle, 3); // SW_MAXIMIZE
                    }
                    break;
                case "close":
                    Close();
                    break;
                case "close-choice:stop":
                    _nativeClosePromptOpen = false;
                    BeginExitFlow(true);
                    break;
                case "close-choice:tray":
                    _nativeClosePromptOpen = false;
                    MinimizeToTray();
                    break;
                case "close-choice:cancel":
                    _nativeClosePromptOpen = false;
                    break;
                case "drag":
                    ReleaseCapture();
                    SendMessage(Handle, WM_NCLBUTTONDOWN, (IntPtr)HTCAPTION, IntPtr.Zero);
                    break;
                default:
                    if (msg.StartsWith("theme:"))
                    {
                        bool dark = msg.EndsWith("dark");
                        _darkTheme = dark;
                        BackColor = dark ? DarkBg : LightBg;
                        _splash.BackColor = BackColor;
                        if (_trayMenu != null) _trayMenu.SetTheme(dark);
                    }
                    break;
            }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            try
            {
                int pref = 2; // DWMWCP_ROUND
                DwmSetWindowAttribute(Handle, 33, ref pref, sizeof(int));
            }
            catch { }
        }

        private void ApplySavedNormalBounds()
        {
            if (!_pendingRestoreBounds || _savedNormalBounds.IsEmpty || IsDisposed) return;
            var b = _savedNormalBounds;
            SetWindowPos(Handle, IntPtr.Zero, b.X, b.Y, b.Width, b.Height, 0x0014); // SWP_NOZORDER | SWP_NOACTIVATE
        }

        private void QueueSavedNormalBoundsFix()
        {
            if (!_pendingRestoreBounds || _boundsFixQueued || IsDisposed || !IsHandleCreated) return;
            _boundsFixQueued = true;
            try
            {
                BeginInvoke(new Action(() =>
                {
                    _boundsFixQueued = false;
                    if (!_pendingRestoreBounds || IsDisposed) return;
                    ApplySavedNormalBounds();
                    _pendingRestoreBounds = false;
                }));
            }
            catch { _boundsFixQueued = false; }
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_QUERYENDSESSION && !_reallyExit)
            {
                bool running = false;
                try { running = BackendHost.IsServerRunning(); } catch { }
                if (running)
                {
                    try { ShutdownBlockReasonCreate(Handle, "PSL 个人服务器启动器正在保存服务器世界，请稍候…"); } catch { }
                    BeginSessionStop();
                    m.Result = IntPtr.Zero;
                    return;
                }
            }
            if (m.Msg == WM_ENDSESSION)
            {
                if (m.WParam != IntPtr.Zero) _reallyExit = true;
            }
            if (m.Msg == WM_NCCALCSIZE && m.WParam != IntPtr.Zero)
            {
                // 客户区铺满整个窗口矩形：隐藏 WS_CAPTION/WS_THICKFRAME 的原生标题栏与边框厚度。
                // 最大化时系统默认会把窗口矩形向四周外扩约 11px 隐形缩放边，这里直接把外框与客户区
                // 都收敛到精确的显示器工作区矩形，既不越出屏幕边缘也不遮挡任务栏。
                NcCalcSizeParams nc = (NcCalcSizeParams)Marshal.PtrToStructure(m.LParam, typeof(NcCalcSizeParams));
                if (IsZoomed(m.HWnd) || WindowState == FormWindowState.Maximized)
                {
                    Rectangle wa = Screen.FromHandle(m.HWnd).WorkingArea;
                    nc.rgrc0.Left = wa.Left;
                    nc.rgrc0.Top = wa.Top;
                    nc.rgrc0.Right = wa.Right;
                    nc.rgrc0.Bottom = wa.Bottom;
                }
                nc.rgrc2 = nc.rgrc0;
                Marshal.StructureToPtr(nc, m.LParam, false);
                m.Result = IntPtr.Zero;
                return;
            }
            if (m.Msg == WM_SYSCOMMAND)
            {
                int cmd = ((int)(long)m.WParam) & 0xFFF0;
                if (cmd == SC_MINIMIZE)
                {
                    // 任务栏点击图标最小化：只最小化窗口，保留任务栏按钮与网页；记录精确普通态外框供恢复复原
                    if (WindowState == FormWindowState.Normal) { _savedNormalBounds = Bounds; _pendingRestoreBounds = true; }
                    ShowWindow(Handle, SW_MINIMIZE);
                    m.Result = IntPtr.Zero;
                    return;
                }
                if (cmd == 0xF030) // SC_MAXIMIZE：双击顶栏或 Aero 吸附最大化前记录精确普通态外框
                {
                    if (WindowState == FormWindowState.Normal) { _savedNormalBounds = Bounds; _pendingRestoreBounds = false; }
                    base.WndProc(ref m);
                    return;
                }
                if (cmd == SC_RESTORE)
                {
                    ShowWindow(Handle, SW_RESTORE);
                    ApplySavedNormalBounds();
                    QueueSavedNormalBoundsFix();
                    m.Result = IntPtr.Zero;
                    return;
                }
            }
            if (m.Msg == 0x0005) // WM_SIZE：先让 WinForms 处理完，再排队在 ShowWindow 落位结束后统一钉回原精确外框
            {
                base.WndProc(ref m);
                if (m.WParam == new IntPtr(1) && !_wvRevealed) _userMinimizedDuringLoad = true; // SIZE_MINIMIZED（揭幕前用户主动最小化）
                if (m.WParam == IntPtr.Zero && _pendingRestoreBounds) QueueSavedNormalBoundsFix();
                return;
            }
            if (m.Msg == WM_NCHITTEST && WindowState == FormWindowState.Normal)
            {
                base.WndProc(ref m);
                if ((int)m.Result == HTCLIENT)
                {
                    int sx = unchecked((short)(long)m.LParam);
                    int sy = unchecked((short)((long)m.LParam >> 16));
                    var p = PointToClient(new Point(sx, sy));
                    const int b = 7;
                    bool left = p.X <= b, right = p.X >= ClientSize.Width - b;
                    bool top = p.Y <= b, bottom = p.Y >= ClientSize.Height - b;
                    if (top && left) m.Result = (IntPtr)HTTOPLEFT;
                    else if (top && right) m.Result = (IntPtr)HTTOPRIGHT;
                    else if (bottom && left) m.Result = (IntPtr)HTBOTTOMLEFT;
                    else if (bottom && right) m.Result = (IntPtr)HTBOTTOMRIGHT;
                    else if (left) m.Result = (IntPtr)HTLEFT;
                    else if (right) m.Result = (IntPtr)HTRIGHT;
                    else if (top) m.Result = (IntPtr)HTTOP;
                    else if (bottom) m.Result = (IntPtr)HTBOTTOM;
                }
                return;
            }
            base.WndProc(ref m);
        }
    }
}
