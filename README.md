# PSL · 个人服务器启动器（Personal Server Launcher）

<div align="center">
  <img src="static/app-icon.png" alt="PSL 图标" width="96" />
  <h3>本机优先、干净极简、对小白友好的 Minecraft 开服与联机工具</h3>
  <p>
    <a href="https://github.com/nlqh7/PSL/blob/main/LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" /></a>
    <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011%20x64-blue" />
    <img alt="Backend" src="https://img.shields.io/badge/Backend-Python%20标准库-green" />
    <img alt="Desktop" src="https://img.shields.io/badge/Shell-WinForms%20%2B%20WebView2-purple" />
  </p>
</div>

PSL（原名 MC 开服台）把「开一台整合包服务器、让朋友跨网络一起进服」做成一键流程：管理多实例、安全初始化 `.mrpack` / Server Pack、启停与世界备份、`server.properties` 规则编辑、模组中英文管理与 Modrinth 下载、在线备份一致性保护、日志与崩溃人话诊断、微软正版 / 第三方 Yggdrasil 登录，以及**内置樱花映射穿透 + 「一个地址」整合包自动补齐进服**。

## 特别致敬 PCL（Plain Craft Launcher）

> **PSL 是一款非官方社区作品，与 Mojang、微软、龙腾猫跃、PCL Community 或樱花映射均无隶属或官方授权关系。**

PSL 的极简桌面交互、首屏克制布局、页面平移直上曲线与骨架屏动效、账号登录窗口结构、通用弹窗与控件几何规范、模组下载多源与镜像容错、Java 精确版本区间判定、崩溃诊断规则、自适应分段并发下载、CurseForge URL 多路修正、FreeType 安全补丁表等大量优秀经验，都受益于 **PCL** 多年积累的实践。

在此郑重感谢：
- **龙腾猫跃（Hex-Dragon）** 与原版 PCL：<https://github.com/Hex-Dragon/PCL2>
- **PCL Community** 与社区维护分支 PCL2-CE：<https://github.com/PCL-Community/PCL2-CE>（参考了其中 Apache-2.0 范围文件的思路，`Copyright (c) PCL Community contributors`）

**开源许可证与参考边界说明**：PSL 整体以 **Apache License 2.0** 开源（见 [`LICENSE`](LICENSE)）。PSL 后端（Python 标准库）、前端（原生 HTML/CSS/ES Modules）与桌面壳（C# WinForms）均**独立从零编写**，**未复制或逐行翻译 PCL 自定义许可证（非 Apache）范围内的 VB/C# 源码**，也**不搬运、不伪造 PCL 私有二进制 jar、不连接 PCL 下载服务器**。所有参考边界、模块对应与第三方归属详见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

## 界面预览

| 启动页 · 白天壁纸 | 启动页 · 黑夜模式专属夜景 |
| :---: | :---: |
| ![启动页浅色](docs/images/01-home-light.png) | ![启动页黑夜](docs/images/02-home-dark.png) |
| **邀请联机 · 好友与内网穿透一站直达** | **账号登录 · 正版微软与第三方 Yggdrasil** |
| ![邀请联机](docs/images/03-invite-light.png) | ![微软登录](docs/images/04-login-ms-light.png) |

- 整窗壁纸铺底 + 克制的玻璃/实底卡片，白天与黑夜有各自的壁纸，切换平滑过渡；侧边无多余滚动条，切页为平移直上曲线动效。
- 首屏干净到只留主按钮，不把检查项、KPI 和配置堆在首页；使用说明统一收在「使用指南」（顶栏 `?` 可按当前页面精准跳对应攻略）。

## 快速开始（普通用户，无需安装 Python 或樱花启动器）

### 1. 下载便携版（推荐）

前往 GitHub Releases 下载最新版 `PSL-x.y.z-win-x64.zip`：

1. 解压到任意文件夹（路径建议不含特殊权限目录，例如 `D:\PSL`）。
2. 双击根目录的 **`MC开服台.exe`**（或 `启动服务器客户端.bat`）。
3. 解压包**自带便携 Python 运行时（含头像处理所需的 Pillow）、WebView2 Loader 和官方 `frpc.exe`**——电脑上**不需要预装 Python，也不需要另外下载安装樱花映射启动器**。
   - 系统需有 WebView2 Runtime（Windows 11 及多数 Windows 10 已自带；缺失时按微软官方引导安装 Evergreen Bootstrapper 即可）。
   - 开 Java 服务端仍需对应版本的 **JDK/JRE**（MC 1.20.5+ 建议 Java 21，1.18–1.20.4 用 Java 17，老版本 1.12.2/1.7.10 用 Java 8）。PSL 会按 `JAVA_HOME` → 系统 PATH → 常见安装目录自动探测；探测不到时在界面「配置 Java 路径」填入 `java.exe` 完整路径即可。**朋友端加入整合包服时，PSL 会按精确 Java 版本区间自动匹配本机或自动下载 Mojang 官方 Java 运行时，朋友不需要手动装 JDK。**

### 2. 房主开服 → 发一个地址 → 朋友自动补齐进服

1. **导入或新建服务端**
   - 支持把完整的 NeoForge / Forge **Server Pack（服务端整合包）** 或 Modrinth **客户端整合包 `.mrpack`** 拖入向导安全初始化（显式确认后才安装官方加载器、下载并强哈希校验服务端模组、应用配置覆盖；失败**整体精确回滚**，绝不覆盖已有非空目录，也不执行包内脚本）。
   - 也可以指向已有的服务端目录；PSL 会自动寻找 `libraries/**/win_args.txt`，或回退使用目录里的 `server.jar`。
2. **启动服务端与 EULA**
   - 首次启动某服务端前，PSL 会明确提示阅读并确认 [Minecraft EULA](https://aka.ms/MinecraftEULA)，确认后才写入 `eula.txt`（绝不代签、保留原文件其它行）。
3. **开启异地联机（樱花映射 SakuraFrp）**
   - 进入「邀请联机」，在穿透卡用你自己的**樱花映射访问密钥**登录（还没有樱花账号可在 [natfrp.com](https://www.natfrp.com/) 免费注册；PSL 直连樱花**官方开放 API** 并调用包内官方 `frpc` 连接隧道）。
   - 可一键创建默认本地端口（25565）的 Minecraft TCP 隧道，或直接用你账号里已有的隧道开关启动；公网地址（`域名:端口`）显示在卡片上，一键复制。
   - 开启公网隧道前会做**安全底线确认**（未开白名单时会明确提示，确认开启白名单前自动备份 `server.properties`）。
   - 源码克隆用户若未带 `tools/frp/frpc.exe`，PSL 会在**首次真正开启隧道时**自动从官方 `fatedier/frp` v0.61.1 GitHub Release 下载，并强校验固定 SHA256（整包与单文件双层校验）后才原子落盘；日常状态查询轮询绝不触发下载。
4. **朋友侧体验**
   - 朋友只需把 `域名:端口` 粘贴进 PSL「邀请联机」的好友输入框：自动静默识别房主共享的**整合包名片**并展开预览。
   - 点「一键补齐并进服」即可：自动安装/匹配客户端核心与加载器（官方源 + BMCLAPI/MirrorZ 镜像链）、按 SHA-1/指纹跨 Modrinth、MCIM、CurseForge 多路镜像匹配下载模组（下载不到公网直链时由房主本机模组经 SHA-1 强校验直传兜底，跳过纯服务端模组）、安全应用非敏感配置覆盖（脚本与 `server.properties`/token/rcon 等不分发），然后自动拉起游戏并直达进服（新版本 `--quickPlayMultiplayer`，老版本 `--server --port`）。
   - 朋友需要先在 PSL 登录**自己的微软正版账号**或 **Yggdrasil 外置登录账号**（PSL 不绕过正版校验；未登录也可先「仅下载」补齐环境）。游戏若崩溃，结果卡会给出崩溃诊断人话结论与涉事模组提示。

### 3. 其它联机方式

- **局域网 / 已装虚拟组网**：若你和朋友已在同一局域网，或已安装 Tailscale / ZeroTier / EasyTier 等组网工具，邀请页会自动识别虚拟组网网卡地址单独列出供复制（PSL 不自动部署这些第三方组网软件）。
- **零服务器好友系统（路线 A）**：不依赖中心化好友服务器，通过 PSL 口令（`PSLF1...`）互相添加好友、用 Minecraft 原生 Server List Ping 探测在线状态、房主行内一键加白名单。

## 安全设计要点

- **仅监听 `127.0.0.1`**：桌面后端只绑定回环地址，带 `Host` 精确端口匹配防 DNS Rebinding、`Origin/Referer` 校验与每进程随机 `X-MCSC-Token` 鉴权（除 `/api/health` 外所有 `/api/*` 强制鉴权，`/api/state` 等敏感信息 401 拦截）。**切勿把 17890 管理端口映射到公网。**
- **供应链强校验**：加载器安装器与核心元数据哈希**只信官方 `.sha1`**（加速可用 BMCLAPI/MirrorZ 下载文件，但哈希必须核对官方值）；`version_manifest_v2.json` 与 Java 运行时根清单只从 Mojang 官方拉取；模组、库与补丁按 SHA-1/SHA-512 强校验后原子落盘，FreeType 漏洞按官方补丁表自动修补。
- **整合包与解压安全**：防 Zip Slip / NTFS ADS（`:` 备用数据流）/ Windows 保留文件名 / 压缩炸弹；`.mrpack` 覆盖层禁止写入 `libraries/`、`user_jvm_args.txt`、脚本文件和非 `mods` 目录的 `.jar`，杜绝借整合包注入 `-javaagent` 或启动脚本。
- **凭据本机加密**：账号 token 与穿透密钥使用 Windows DPAPI（绑定当前 Windows 用户本机）加密后落盘并收窄文件 ACL；配置/控制台输入清洗换行与控制字符防命令注入；只读日志尾部避免超大日志撑爆内存；正版服白名单/OP 走 Mojang 官方 UUID。
- **WebView2 安全**：保留 Chromium 沙箱，拒绝页面权限请求（摄像头/麦克风/定位等默认 Deny），限制同源导航与消息来源。

更多披露流程见 [`SECURITY.md`](SECURITY.md)。

## 从源码运行与构建

### 运行源码（开发者）

源码后端只依赖 **Python 3.12+ 标准库**（头像渲染可选 Pillow，缺失时自动优雅降级为空头像，不影响启动）：

```bash
# 方式一：直接命令行起本机后端（默认 http://127.0.0.1:17890/，设置 MCSC_NO_BROWSER=1 可不自动开浏览器）
python server_client.py

# 方式二：使用桌面壳
# 1. 生成开发用便携 Python 到 runtime/python/（可选，也可让壳自动找系统 Python）
python tools/build_release.py --stage-dev-runtime
# 2. 编译桌面壳或构建整个便携包
python tools/build_release.py --version 0.1.0
```

桌面壳说明见 [`desktop/README.md`](desktop/README.md)。

### 一键构建 Windows 便携发行包

只需本机有 **Python 3.12+** 和 **Visual Studio 2022 BuildTools**（提供 Roslyn `csc.exe`，无需安装 .NET SDK）：

```bash
python tools/build_release.py --version 0.1.0 --out dist-release
```

产物为 `dist-release/PSL-0.1.0-win-x64.zip`：脚本会自动从 NuGet 官方源获取 WebView2 与 .NET 4.8 引用程序集、编译桌面壳、组装白名单便携 Python 运行时（只含标准库 + Pillow，不夹带构建机第三方包）、附带官方 `frpc.exe`，并且**绝不打包** `settings.json`、`instances.json`、`data/`、`logs/` 等任何本机运行数据。

## 目录结构与代码分层

本项目把**功能设计、UI 视觉、UI 动效、图标组件、应用图标资产**严格分层，互不掺杂（详见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)）：

```text
server_client.py             薄启动入口
server/                      Python 标准库后端（配置/进程/备份/整合包/下载/穿透/好友/单地址分流/账号/HTTP）
web/
  css/                       静态视觉皮肤（颜色、圆角、排版、暗色主题，不写业务逻辑）
  js/
    app/  v7/                功能业务模块（数据、状态、接口与交互流程）
    icons/icons.js           界面内 SVG 图标组件唯一收口（雪碧图 + 独立图标常量，业务代码不散写 SVG）
  ...                        UI 动效层在 css/v7/10-motion-kit.css 与 js/v7/23-motion-kit.js 独立收口
static/                      应用图标资产（ico/png/favicon）与壁纸、index.html
assets/icon/                 应用图标 1024² 透明底高清主图（命令方块轮廓）
desktop/                     C# WinForms + WebView2 原生无边框壳（托盘、DWM 动画、原生弹窗、开屏交接）
tools/
  build_release.py           一键便携发行包构建脚本
  icon/build_app_icon.py     由主图生成 ico/png/favicon 三件套图标资产
  frp/                       frp 许可证与说明（源码仓不存二进制，运行时按需强哈希补齐）
tests/                       隔离测试（临时目录合成样本，绝不启动真实 MC 服或改动真实配置）
docs/                        架构文档与 README 预览图
```

更换应用图标只需替换 `assets/icon/command-block-icon-master.png` 后运行 `python tools/icon/build_app_icon.py --write` 并重新打包——窗口图标、任务栏、托盘与开屏图标会自动一起更新，业务代码完全不用动。

## 运行测试

测试全部在临时目录与随机端口隔离运行，不启动真实 Minecraft 服务器、不改真实世界或配置：

```bash
# 单跑某个测试文件（Python 3.12+ 标准库即可）
python tests/test_launch_args_resolve.py
python tests/test_frpc_autofetch.py
python tests/test_security_audit.py
```

更多说明见 [`tests/README.md`](tests/README.md) 与 `.github/workflows/tests.yml` 的持续集成配置。

## 开源许可证与第三方组件

- **PSL 本体**：Apache License 2.0（见 [`LICENSE`](LICENSE) 与 [`NOTICE`](NOTICE)）。
- **第三方组件与服务致谢**：
  - **frp**（`fatedier/frp`，Apache-2.0，Copyright (c) fatedier and contributors）：内置穿透客户端核心 `frpc`。源码仓库不跟踪其二进制；Release 包内附带官方未修改二进制并保留 `LICENSE-frp.txt`。
  - **樱花映射（SakuraFrp / natfrp）**：提供穿透节点与官方开放 API（PSL 使用自己的 API 客户端 + 内置官方 `frpc` 连接，非樱花官方软件）。
  - **Mojang / Microsoft / Minecraft**：游戏本体、库、资源与官方 Java 运行时版权归 Mojang AB / Microsoft 所有，PSL 只在运行时从官方或公开镜像拉取，不在仓库中分发任何 Minecraft jar/资源文件。
  - **NeoForge / Minecraft Forge / Fabric、Modrinth、MCIM 镜像、BMCLAPI、MirrorZ 与各公开高校镜像站、CurseForge**：提供加载器与公开模组/镜像服务，感谢所有维护者。
  - 完整声明与许可边界见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

---

`NOT AN OFFICIAL MINECRAFT PRODUCT. NOT APPROVED BY OR ASSOCIATED WITH MOJANG OR MICROSOFT.`

PSL 为非官方开源社区项目，仅供学习交流使用。使用樱花映射等第三方穿透服务时请遵守对应服务商的使用条款；将本地服务暴露到公网时请务必开启白名单并注意安全风险。
