# 更新日志（Changelog）

## v0.1.0 — 2026-12-28（首次开源发布）

PSL（个人服务器启动器，原名 MC 开服台）首个公开开源版本，以 **Apache License 2.0** 发布。

### 核心能力

- **极简开服桌面体验**：C# WinForms + WebView2 无边框原生壳、命令方块图标与开屏过渡、PCL 风页面平移动效与骨架屏、白天/黑夜双壁纸平滑切换、无多余侧边滚动条、内置面向小白的使用指南。
- **安全整合包初始化与多实例管理**：Server Pack 只读识别与全新目录初始化；Modrinth `.mrpack`（NeoForge / Forge）显式确认后官方加载器安装、SHA 强校验模组下载、配置覆盖与可选辅助模组预设，失败整体精确回滚；多实例切换前预检（Java、启动参数、EULA），切换并启动失败不破坏当前实例。
- **通用服务端启动解析**：自动探测 `JAVA_HOME` / PATH / 常见目录 Java；默认启动参数自动发现 `libraries/**/win_args.txt`（按加载器偏好匹配）或回退 `-jar server.jar`，不再绑定特定 NeoForge 版本目录。
- **模组、备份、玩家与规则管理**：Modrinth 模组搜索下载（多线程分段、SHA512/SHA1 校验）、中文名与分类目录、启用/禁用/回收站删除与文件夹定位；运行中 `save-all flush` 一致性在线备份与离线备份；规则跨实例导入（预览差异、自动备份、保护端口项）；离线联机与 TrueUUID/SkinsRestorer 皮肤引导。
- **账号登录**：微软设备码正版登录与第三方 Yggdrasil 外置登录（含自定义认证服务器地址），token 以 Windows DPAPI 加密落盘。
- **异地联机与「一个地址」分享**：内置樱花映射官方 API 登录/建隧道/开关隧道 + 内置官方 `frpc`（无需另装樱花启动器）；单公网地址复用 Minecraft 协议与 PSL `/.psl/` 整合包名片分发（`pack_mux`）；朋友粘贴地址自动预览整合包、按精确 Java 区间匹配或下载 Mojang 官方 Java 运行时、跨源补齐模组并直接拉起游戏；附带零服务器口令好友系统与一键加白。
- **稳定性与安全加固**：
  - Java 参数引号切分与同 key 去重、OptiFine Tweak/classpath 顺序、QuickPlay 与 `--server` 按 `releaseTime` 自适应、`inheritsFrom` 多级继承、FreeType 漏洞官方补丁坐标替换、安装器依赖预拉取与自产 jar 排除。
  - 自适应分段并发下载（慢段劈半、非 206 镜像回退单流重写防脏字节）、BMCLAPI/MirrorZ 镜像链与白名单 CDN 跳转。
  - 系统性安全审计修复：供应链官方 `.sha1` 强制核对、防 Java `@argfile`/脚本/参数注入、mrpack 路径与压缩炸弹防护、账号 DPAPI 加密、正版服白名单/OP 使用 Mojang 官方 UUID、日志尾部限量读取、`pack_mux` 防慢连接、WebView2 权限 Deny 与 `nosniff`。
- **开源工程化**：去除所有本机私有路径硬编码，源码不跟踪 `frpc.exe`（首次开隧道按官方固定 SHA256 自动下载补齐），提供一键便携构建脚本 `tools/build_release.py`（自带便携 Python + Pillow，普通用户无需安装 Python）。
