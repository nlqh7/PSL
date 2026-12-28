using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace MCKaiFuTai
{
    /// <summary>确保本地 MC 开服台 Python 后端（127.0.0.1:17890）在运行；校验服务标识，不误连其它程序。</summary>
    public static class BackendHost
    {
        public const string BaseUrl = "http://127.0.0.1:17890/";
        private const string ServiceId = "mc-kai-fu-tai";
        private const int MinApiVersion = 2;
        private static Process _started;
        private static string _token;

        /// <summary>后端是否由本次桌面外壳进程启动（决定退出时是否优雅关闭它）。</summary>
        public static bool OwnsBackend
        {
            get
            {
                try { return _started != null && !_started.HasExited; }
                catch { return false; }
            }
        }

        /// <summary>当前是否有服务器运行/启动/停止中（读取本地 /api/health）。</summary>
        public static bool IsServerRunning()
        {
            bool responded;
            var body = FetchHealth(out responded);
            if (!responded || !IsOwnHealth(body)) return false;
            var m = Regex.Match(body, "\"running\"\\s*:\\s*(true|false)");
            return m.Success && m.Groups[1].Value == "true";
        }

        private static string FetchToken(bool force)
        {
            if (!force && !string.IsNullOrEmpty(_token)) return _token;
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(BaseUrl);
                req.Timeout = 1500;
                req.ReadWriteTimeout = 1500;
                req.Proxy = null;
                using (var resp = (HttpWebResponse)req.GetResponse())
                using (var rd = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                {
                    var html = rd.ReadToEnd();
                    var m = Regex.Match(html, "name=\"mcsc-token\"\\s+content=\"([^\"]*)\"");
                    if (m.Success) { _token = m.Groups[1].Value; return _token; }
                }
            }
            catch { }
            return null;
        }

        /// <summary>带本地会话 token 的 POST JSON；401 时刷新 token 重试一次。失败返回 null。</summary>
        public static string PostJson(string path, string json, int timeoutMs)
        {
            for (int attempt = 0; attempt < 2; attempt++)
            {
                var token = FetchToken(attempt > 0);
                if (string.IsNullOrEmpty(token)) return null;
                try
                {
                    var req = (HttpWebRequest)WebRequest.Create(BaseUrl + path.TrimStart('/'));
                    req.Method = "POST";
                    req.Timeout = timeoutMs;
                    req.ReadWriteTimeout = timeoutMs;
                    req.Proxy = null;
                    req.ContentType = "application/json; charset=utf-8";
                    req.Headers["X-MCSC-Token"] = token;
                    var bytes = Encoding.UTF8.GetBytes(string.IsNullOrEmpty(json) ? "{}" : json);
                    req.ContentLength = bytes.Length;
                    using (var s = req.GetRequestStream()) s.Write(bytes, 0, bytes.Length);
                    using (var resp = (HttpWebResponse)req.GetResponse())
                    using (var rd = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                        return rd.ReadToEnd();
                }
                catch (WebException we)
                {
                    var hr = we.Response as HttpWebResponse;
                    if (hr != null && (int)hr.StatusCode == 401) { _token = null; continue; }
                    return null;
                }
                catch { return null; }
            }
            return null;
        }

        /// <summary>请求后端优雅停止当前服务器并等待其退出（最长 waitMs）。</summary>
        public static bool StopServer(int waitMs)
        {
            var body = PostJson("api/server/stop", "{}", waitMs);
            if (body == null) return false;
            var sw = Stopwatch.StartNew();
            while (sw.ElapsedMilliseconds < waitMs)
            {
                if (!IsServerRunning()) return true;
                Thread.Sleep(300);
            }
            return !IsServerRunning();
        }

        /// <summary>无服务器运行时优雅退出本外壳启动的后端进程；外部已有的后端不主动关闭。</summary>
        public static bool TryShutdownBackend()
        {
            if (!OwnsBackend) return true;
            if (IsServerRunning()) return false;
            PostJson("api/app/shutdown", "{}", 2000);
            try
            {
                if (_started.WaitForExit(5000)) return true;
                _started.Kill();
                _started.WaitForExit(2000);
                return true;
            }
            catch { return true; }
        }

        private static string FetchHealth(out bool responded)
        {
            responded = false;
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(BaseUrl + "api/health");
                req.Timeout = 800;
                req.ReadWriteTimeout = 800;
                req.Proxy = null;
                using (var resp = (HttpWebResponse)req.GetResponse())
                using (var rd = new StreamReader(resp.GetResponseStream()))
                {
                    responded = true;
                    return rd.ReadToEnd();
                }
            }
            catch
            {
                return null;
            }
        }

        private static bool IsOwnHealth(string body)
        {
            if (string.IsNullOrEmpty(body)) return false;
            if (!Regex.IsMatch(body, "\"service\"\\s*:\\s*\"" + ServiceId + "\"")) return false;
            var m = Regex.Match(body, "\"api_version\"\\s*:\\s*(\\d+)");
            return m.Success && int.Parse(m.Groups[1].Value) >= MinApiVersion;
        }

        public static bool IsOwnBackendUp()
        {
            bool responded;
            var body = FetchHealth(out responded);
            return responded && IsOwnHealth(body);
        }

        /// <summary>0=可启动后端, 1=已有同款后端, 2=端口被其它程序占用</summary>
        public static int Probe(out string detail)
        {
            bool responded;
            var body = FetchHealth(out responded);
            if (responded)
            {
                if (IsOwnHealth(body)) { detail = null; return 1; }
                detail = "127.0.0.1:17890 已被其他程序占用（服务标识不匹配，非 MC 开服台后端），已拒绝连接。";
                return 2;
            }
            detail = null;
            return 0;
        }

        private static string FindRoot()
        {
            var dir = AppDomain.CurrentDomain.BaseDirectory;
            for (int i = 0; i < 8 && !string.IsNullOrEmpty(dir); i++)
            {
                if (File.Exists(Path.Combine(dir, "server_client.py"))) return dir;
                var parent = Directory.GetParent(dir);
                dir = parent == null ? null : parent.FullName;
            }
            return null;
        }

        private static bool IsUsablePythonw(string p)
        {
            try
            {
                if (string.IsNullOrEmpty(p) || !File.Exists(p)) return false;
                if (p.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) >= 0) return false;
                return new FileInfo(p).Length > 0;
            }
            catch { return false; }
        }

        private static string FindPythonw()
        {
            var env = Environment.GetEnvironmentVariable("MCSC_PYTHONW");
            if (IsUsablePythonw(env)) return env;
            // 优先使用随发行包/项目内置的便携 Python 运行时（<root>/runtime/python/pythonw.exe）
            var dir = AppDomain.CurrentDomain.BaseDirectory;
            for (int i = 0; i < 6 && !string.IsNullOrEmpty(dir); i++)
            {
                var portable = Path.Combine(dir, "runtime", "python", "pythonw.exe");
                if (IsUsablePythonw(portable)) return portable;
                var parent = Directory.GetParent(dir);
                dir = parent == null ? null : parent.FullName;
            }
            var localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            var progFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            foreach (var ver in new[] { "Python313", "Python312", "Python311", "Python310" })
            {
                foreach (var baseDir in new[] { localApp, progFiles })
                {
                    if (string.IsNullOrEmpty(baseDir)) continue;
                    var std = Path.Combine(baseDir, "Programs", "Python", ver, "pythonw.exe");
                    if (IsUsablePythonw(std)) return std;
                    var stdNoSub = Path.Combine(baseDir, ver, "pythonw.exe");
                    if (IsUsablePythonw(stdNoSub)) return stdNoSub;
                }
            }
            var path = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (var seg in path.Split(';'))
            {
                if (string.IsNullOrWhiteSpace(seg)) continue;
                try
                {
                    var cand = Path.Combine(seg.Trim(), "pythonw.exe");
                    if (IsUsablePythonw(cand)) return cand;
                }
                catch { }
            }
            return null;
        }

        public static bool EnsureStarted(out string error)
        {
            string detail;
            int state = Probe(out detail);
            if (state == 1) { error = null; return true; }
            if (state == 2) { error = detail; return false; }

            var root = FindRoot();
            if (root == null)
            {
                error = "找不到 server_client.py；请保持项目目录完整（desktop 目录与 server_client.py 同级/子级）。";
                return false;
            }
            var pyw = FindPythonw();
            if (pyw == null)
            {
                error = "找不到 pythonw.exe。请使用包含 runtime/python 的完整便携包，或安装 Python 3.10+（勾选 Add to PATH），也可设置环境变量 MCSC_PYTHONW 指向 pythonw.exe。";
                return false;
            }
            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = pyw,
                    Arguments = "\"server_client.py\"",
                    WorkingDirectory = root,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    WindowStyle = ProcessWindowStyle.Hidden,
                };
                psi.EnvironmentVariables["MCSC_NO_BROWSER"] = "1";
                _started = Process.Start(psi);
            }
            catch (Exception e)
            {
                error = "启动本地后端失败：" + e.Message;
                return false;
            }
            var sw = Stopwatch.StartNew();
            while (sw.ElapsedMilliseconds < 20000)
            {
                if (IsOwnBackendUp()) { error = null; return true; }
                Thread.Sleep(250);
            }
            error = "本地后端启动超时或服务标识不匹配（127.0.0.1:17890 未确认为 MC 开服台后端）。";
            return false;
        }
    }
}
