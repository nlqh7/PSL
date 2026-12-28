# desktop — 原生桌面外壳（C# / .NET Framework 4.8 WinForms + WebView2）

PCL 风格、无边框自绘标题栏的应用窗口：加载本地 `http://127.0.0.1:17890/` 界面，通过 WebView2 渲染。
Python 后端与前端逻辑不在此重写；启动时先探测 `/api/health`（校验 `service=mc-kai-fu-tai`、`api_version>=2`），
未运行则用 pythonw 隐藏拉起 `server_client.py`；端口被其它程序占用时会拒绝连接并提示，不会误连。

## 构建

### 一键构建便携发行包（推荐，无需 .NET SDK）

安装 Python 3.12+（构建机用）与 Visual Studio 2022 BuildTools（提供 Roslyn `csc.exe`），在仓库根目录执行：

```bat
python tools/build_release.py --version 0.1.0
```

产物位于 `dist-release/PSL-0.1.0-win-x64.zip`（解压后双击根目录 `MC开服台.exe` 即可运行，内置便携 Python 运行时与 WebView2 Loader，无需用户预装 Python）。脚本会自动从 NuGet 官方源拉取 `Microsoft.Web.WebView2`（1.0.4443.33）与 `.NET Framework 4.8` 引用程序集（若本机缓存没有）。

### 使用 .NET SDK 构建（可选）

```bat
dotnet restore "desktop\MC开服台.csproj" --source https://api.nuget.org/v3/index.json
dotnet build "desktop\MC开服台.csproj" -c Release --no-restore -o "desktop\dist"
```

- WebView2 使用官方 NuGet 包 `Microsoft.Web.WebView2`（1.0.4443.33），所有 NuGet 源均为官方 `https://api.nuget.org/v3/index.json`。
- 产物：`desktop/dist/MC开服台.exe` + WebView2 DLL + exe.config；根目录 `启动服务器客户端.bat` 优先启动它。

## 托盘与生命周期

- 常驻系统托盘：双击恢复窗口；菜单含「显示主窗口 / 状态 / 停止当前服务器 / 退出（运行中则先停服） / 仅退出外壳（保持后台服务器运行）」；每 2 秒读取 `/api/health.running` 更新状态。
- 关闭窗口：无服务器运行 → 若后端由本外壳启动则调用 `POST /api/app/shutdown`（带首页 meta token）优雅退出后端，避免空闲常驻；服务器运行中 → 弹窗选择「是=优雅停服并退出 / 否=最小化到托盘 / 取消」。
- 最小化到托盘会 `Dispose` WebView2 控件以释放界面内存（服务器进程不受影响），恢复窗口时重建 WebView2 并回到本地界面。
- 关机/注销保护：`WM_QUERYENDSESSION` 时若服务器运行则 `ShutdownBlockReasonCreate` 阻止关机并异步优雅停服；停服成功并确认保存后关闭外壳释放阻止；失败则保持阻止并托盘提示。
- 重复启动 exe 通过命名事件 `MCKaiFuTai.ShowWindow` 唤醒已隐藏到托盘的已有窗口（单实例互斥仍保留）。

## 安全约束

- **不关闭 Chromium 沙箱**（启动参数里没有禁用沙箱的开关）；WebView2 SDK 保持官方 NuGet 来源。
- 导航只允许 `http://127.0.0.1:17890` 同源；`WebMessageReceived` 校验 `e.Source` 同源后才处理 min/max/close/drag/theme。
- 后端 `/api/*`（除只读 `/api/health`）要求 `X-MCSC-Token`（每进程随机 token 注入首页 meta，前端 fetch 自动附带），并校验 Host/Origin；
  浏览器或其它本机进程直接调 `/api/state` 会得到 401。
- 说明：在某些自动化/受限测试会话中（父进程令牌禁止 Chromium 沙箱）WebView2 安全沙箱可能无法渲染；应使用普通桌面登录双击 exe 验证，而不是关闭沙箱。

## 结构

- `Program.cs`：单实例互斥 + 唤醒已有窗口事件 + 后端就绪后启动窗口
- `BackendHost.cs`：`/api/health` 服务标识/运行状态校验、隐藏拉起/复用 Python 后端、token 获取、停服请求、空闲后端优雅退出
- `MainWindow.cs`：无边框窗口、WebView2 初始化/释放与重建、边缘缩放/圆角、同源校验后的 JS→C# 消息桥（min/max/close/drag/theme）、托盘、关闭策略、关机保护。
  - 任务栏最小化/还原动画：窗口样式保留 `WS_CAPTION | WS_THICKFRAME`（DWM 只为带 `WS_CAPTION` 的窗口播放原生最小化飞入任务栏与还原动画，系统需开启 `MinAnimate`），在 `WndProc` 的 `WM_NCCALCSIZE` 中把客户区铺满外框（最大化时收敛到精确 `WorkingArea`），并在 `OnClientSizeChanged` 钉死 `_webView.Bounds=(0,0,ClientSize)`；最小化与还原均走同步 `ShowWindow`（避免 WinForms `WindowState` setter 的 `ShowWindowAsync` 跳帧），并用 `_savedNormalBounds` + `WM_SIZE` 后排队 `SetWindowPos` 抵消 DWM 非客户区边距回加造成的尺寸累积漂移。
- 前端配合：`web/js/v7/11-native-frame.js` 在 WebView2 中注入标题栏控制按钮与拖拽；普通浏览器访问时不显示
