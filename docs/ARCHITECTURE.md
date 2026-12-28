# PSL 架构与分层边界

本文说明 PSL 的代码分层、模块职责与不可破坏的安全契约。核心原则：**把功能设计、UI 视觉、UI 动效、图标组件、应用图标资产分开**，改一个层面时不去搅乱其它层面。

## 1. 总体技术栈与运行形态

```text
+---------------------------------------------------------------+
| Windows 原生壳（desktop/：C# WinForms + Microsoft.Web.WebView2）|
|  - 无边框窗口 / WS_CAPTION DWM 最小化还原动画 / 托盘 / 关机保护  |
|  - 启动时探测 127.0.0.1:<http_port>/api/health                   |
|    未运行则由便携 runtime/python/pythonw.exe 隐藏拉起 server_client.py |
|  - 开屏独立透明浮窗 -> 后端与前端就绪后一次揭幕（禁 --disable-gpu）|
+---------------------------------------------------------------+
                             | HTTP (仅 127.0.0.1，X-MCSC-Token + Host/Origin 校验)
+---------------------------------------------------------------+
| 前端（原生 HTML + CSS + ES Modules，无 Node 构建链）            |
|  - UI 视觉层：web/css/**                                        |
|  - UI 动效层：10-motion-kit.css + 23-motion-kit.js              |
|  - 图标组件层：web/js/icons/icons.js（唯一 SVG 收口）           |
|  - 功能业务层：web/js/app/**、web/js/v7/**                      |
+---------------------------------------------------------------+
                             | JSON API
+---------------------------------------------------------------+
| Python 后端（server/，标准库为主，Pillow 可选降级）             |
|  - ServerManager 进程/实例/备份/玩家/日志                       |
|  - packs / pack_convert 整合包安全初始化                        |
|  - mods_dl / net_dl / range_dl / dl_mirrors 下载与镜像链        |
|  - tunnel / sakura_api / pack_mux 穿透与单地址协议分流          |
|  - friends / friend_join / client_runtime / crash_diag 朋友进服 |
|  - accounts 微软/Yggdrasil 账号与 DPAPI 凭据存储                |
|  - web.py 本机 HTTP API 与静态文件服务                          |
+---------------------------------------------------------------+
```

- **桌面壳与后端解耦**：壳只负责拉起/探测/关闭后端与展示 WebView2 界面，不重写 Python 业务；后端也可以直接用浏览器打开 `http://127.0.0.1:17890/` 使用（`MCSC_NO_BROWSER=1` 环境变量可禁用自动开浏览器）。
- **单实例与端口归属**：后端独占监听（禁用 SO_REUSEADDR），启动前探测 `/api/health` 的 `service="mc-kai-fu-tai"` 标识；壳关闭窗口时只关闭由它自己启动且已空闲的后端（`OwnsBackend` 判断），绝不杀掉非自己启动的服务进程。

## 2. 五层分离边界（改 UI 不动逻辑，改图标不动业务）

1. **功能设计（业务/数据/生命周期）**
   - 后端：`server/` 各模块 + `server/web.py` 接口层。
   - 前端：`web/js/app/*.js`（早期核心域模块）与 `web/js/v7/*.js`（v7 外壳与各页面业务逻辑），通过 ES Modules 显式 `import`/`export` 通信，入口为 `web/js/app/10-events-init.js` 与 `web/js/v7/12-boot.js`。
   - 约束：业务 JS 模板里**不内嵌 `<svg><path…>` 图标源码**（统一引用 `icons.js` 导出的常量或 `<use href="#icon-...">`），不手写独立的动画帧控制器。
2. **UI 视觉（静态皮肤与排版）**
   - `web/css/styles/*.css` 与 `web/css/v7/*.css`（`10-motion-kit.css` 除外）。
   - 负责配色、圆角、间距、阴影、卡片布局、深浅色变量与壁纸样式。业务页面样式就近放所属文件，不塞入动效文件。
3. **UI 动效层（过渡与微交互）**
   - `web/css/v7/10-motion-kit.css` + `web/js/v7/23-motion-kit.js`。
   - 统一收口切页平移直上曲线、侧栏选中胶囊滑动、弹窗/菜单/自定义下拉开关、折叠曲线与 `prefers-reduced-motion` 降级。业务代码只调用动效层 API，不直接改 `animation` 关键帧。
   - 窗口级最小化/还原 DWM 动画在 `desktop/MainWindow.cs`（保留 `WS_CAPTION` + `WM_NCCALCSIZE` 客户区铺满，禁止把 WinForms `FormBorderStyle` 改成 None 丢动画）。
4. **图标组件层（界面内 SVG）**
   - **唯一文件**：`web/js/icons/icons.js`。
   - 集中存放 `ICON_SPRITE_SVG`（`icon-*` symbol 雪碧图）、幂等挂载函数 `mountIconSprite()` 与业务独立 SVG 常量（模组/穿透/下拉/指南/窗口/顶栏等图标）。
   - 入口模块首行 `import` 保证雪碧图在任何业务模块执行前挂载；`static/index.html` 只保留 `<div id="gf-icon-sprite-mount"></div>` 挂载点。
   - **换界面内图标造型只改这一个文件**。
5. **应用图标资产与工具层（exe / 任务栏 / 托盘 / 开屏图标）**
   - 资产三件套：`static/app-icon.ico`（多尺寸 16–256）、`static/app-icon.png`（高清源图，开屏浮窗直接用 PNG，禁止从 32×32 `Icon.ToBitmap()` 放大）、`static/favicon.ico`。
   - 源设计主图：`assets/icon/command-block-icon-master.png`（1024×1024 透明底命令方块图标）。
   - 生成工具：`tools/icon/build_app_icon.py`。更换应用图标跑 `python tools/icon/build_app_icon.py --src <主图.png> --write` 后重新打包/编译即可，业务代码零改动。

## 3. 后端主要模块职责（`server/`）

| 模块 | 职责 |
| --- | --- |
| `config.py` | 路径、默认设置（中性 `Documents/PSL/Servers` 默认值）、`settings.json` / `instances.json` 原子读写、配置损坏隔离 |
| `manager.py` | `ServerManager`：实例 CRUD、Java 自动探测与启动参数解析（`win_args.txt` 自动发现或 `-jar server.jar`）、启停生命周期、预检、在线一致性备份、玩家白名单/OP（正版 UUID 官方查询）、日志尾部读取、内存清理 |
| `props.py` | `server.properties` 安全读写（键名白名单、换行/控制字符过滤、原子写与备份） |
| `packs.py` | Server Pack / `.mrpack` 只读识别、安全初始化事务（暂存→写入→注册，失败整体回滚）、Zip Slip/ADS/压缩炸弹防护 |
| `pack_convert.py` | Modrinth `.mrpack` 客户端包转服务端（官方安装器、模组哈希校验与 `env.server` 过滤、覆盖包白名单） |
| `mods_dl.py` / `mod_catalog.py` | Modrinth 搜索/版本筛选/下载任务与模组中文名、分类目录 |
| `net_dl.py` / `range_dl.py` / `dl_mirrors.py` | 带白名单逐跳校验的下载器、自适应多段并发与断点续传、BMCLAPI/MirrorZ/CurseForge 多路镜像 URL 修正 |
| `client_runtime.py` | 朋友端客户端运行环境安装（Minecraft 核心、库、资源、NeoForge/Forge/Fabric 安装、FreeType 安全补丁、Mojang Java 运行时区间下载） |
| `friend_join.py` / `crash_diag.py` | 朋友一键补齐进服编排（名片→模组跨源匹配→覆盖安全应用→拉起进服）、崩溃诊断人话输出与路径/token 脱敏 |
| `tunnel.py` / `sakura_api.py` | 内网穿透配置与 frpc sidecar 管理、DPAPI 密钥加解密、官方 frpc 固定 SHA256 自动补齐、樱花官方 API 客户端（HTTPS + 官方域跳转白名单 + 跨域剥离 Authorization） |
| `pack_mux.py` / `pack_share.py` | 单公网端口 TCP 协议分流（Minecraft 握手/SLP 与 `/.psl/` 名片和文件下载共存）、分享名片构建与敏感信息剔除 |
| `friends.py` | 路线 A 零服务器口令好友（PSLF1 口令编解码、MC 原生 Ping 状态探测、一键加白） |
| `accounts.py` | 微软设备码 OAuth 与 Yggdrasil 登录、账号列表、token DPAPI 加密落盘、皮肤头像下载校验与缩放 |
| `skin_setup.py` | 离线联机开关（先备份 `server.properties` 再写入）与 TrueUUID/SkinsRestorer 匹配下载（核验 jar 内加载器描述符） |
| `web.py` / `app.py` | 本机 HTTP 服务、meta token 注入与鉴权、静态资源服务（`nosniff`）、CLI 入口与桌面模式拉起 |

## 4. 安全契约（改动代码时不要破坏）

1. **本地 HTTP 只绑 `127.0.0.1`**；除 `/api/health` 外所有 `/api/*` 必须带 `X-MCSC-Token` 且通过 Host/Origin 校验；`http_port` 仅供本机使用，不对外开放。
2. **EULA 不代签**：未在 `eula.txt` 写明 `eula=true` 且未经界面显式确认前，后端拒绝启动。
3. **不改非空已有目录、不执行整合包脚本**：安全初始化只写全新/空目录；失败回滚本次写入；不静默修改用户已有世界或 `server.properties`（修改 `online-mode` 等敏感项前必须先做唯一时间戳备份）。
4. **下载哈希只信官方值**：镜像只用来加速下载文件字节，官方 `.sha1` 不可用时宁可报错也不盲跑安装器。
5. **凭据只存密文**：账号 token、穿透密钥写入磁盘必须经过 DPAPI 加密，停止隧道/退出登录/更新状态时同样不能回写明文凭据。
6. **子进程永不 `shell=True`**：外部命令（`frpc`、Java、官方安装器、`netsh`、`explorer /select,` 等）一律使用参数列表传递，校验参数防换行与选项注入。

## 5. 测试隔离原则

`tests/` 下的测试使用临时目录合成服务端目录、`mods/*.jar`、`settings.json` 和 `instances.json`，并使用随机空闲端口；对网络请求、子进程、`netsh`、DPAPI 外部副作用均使用 mock 或临时路径重定向。**任何测试都不允许启动真实 Minecraft 服务端、不修改用户真实 `server.properties` / `eula.txt` / `accounts.json`、不弹真实浏览器窗口**。源码仓不包含 `tools/frp/frpc.exe` 二进制，测试若需模拟下载补齐应注入内存构造的假 zip 与自定义哈希（参考 `test_frpc_autofetch.py`）。
