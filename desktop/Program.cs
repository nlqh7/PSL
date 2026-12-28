using System;
using System.Threading;
using System.Windows.Forms;
using System.Runtime.InteropServices;

namespace MCKaiFuTai
{
    internal static class Program
    {
        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);
        [DllImport("user32.dll")]
        private static extern bool IsIconic(IntPtr hWnd);
        [DllImport("user32.dll")]
        private static extern bool IsWindowVisible(IntPtr hWnd);
        [DllImport("user32.dll")]
        private static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")]
        private static extern bool BringWindowToTop(IntPtr hWnd);

        private const string ShowEventName = "MCKaiFuTai.ShowWindow";

        private static void ActivateExisting()
        {
            IntPtr existing = IntPtr.Zero;
            foreach (var p in System.Diagnostics.Process.GetProcessesByName("MC开服台"))
            {
                if (p.MainWindowHandle != IntPtr.Zero) { existing = p.MainWindowHandle; break; }
            }
            // 若被收进了系统托盘（任务栏不显示），通过事件让原窗口完整恢复
            if (existing == IntPtr.Zero || !IsWindowVisible(existing))
            {
                try
                {
                    using (var ev = EventWaitHandle.OpenExisting(ShowEventName)) ev.Set();
                }
                catch { }
                if (existing != IntPtr.Zero)
                {
                    ShowWindow(existing, 9);
                    BringWindowToTop(existing);
                    SetForegroundWindow(existing);
                }
                return;
            }

            // 与任务栏图标一致的切换行为：最小化或后台 -> 打开到前台；当前在前台 -> 收起最小化
            if (IsIconic(existing))
            {
                ShowWindow(existing, 9);
                BringWindowToTop(existing);
                SetForegroundWindow(existing);
            }
            else if (GetForegroundWindow() == existing)
            {
                ShowWindow(existing, 6);
            }
            else
            {
                ShowWindow(existing, 9);
                BringWindowToTop(existing);
                SetForegroundWindow(existing);
            }
        }

        [STAThread]
        private static int Main()
        {
            bool createdNew;
            using (var mutex = new Mutex(true, "MCKaiFuTai.Desktop.SingleInstance", out createdNew))
            {
                if (!createdNew)
                {
                    ActivateExisting();
                    return 0;
                }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                // 先弹出窗口展示开屏动画，本地服务在 MainWindow 内后台并行启动，避免双击后干等 1~3 秒无任何反馈
                using (var showEvent = new EventWaitHandle(false, EventResetMode.AutoReset, ShowEventName))
                {
                    Application.Run(new MainWindow(BackendHost.BaseUrl, showEvent));
                }
            }
            return 0;
        }
    }
}
