# 安全策略（Security Policy）

PSL 是一款本机优先的 Minecraft 开服与联机工具，会处理整合包解压、模组/加载器下载、账号与穿透密钥存储、HTTP 管理接口以及公网隧道转发。我们非常重视安全漏洞报告。

## 支持的版本

| 版本 | 支持状态 |
| --- | --- |
| `main` 最新提交与最新 Release | ✅ 支持安全修复 |

## 如何报告漏洞（请勿公开披露未修复漏洞）

请使用 GitHub 仓库的 **Private Vulnerability Reporting（私密漏洞报告）** 功能：

1. 打开仓库主页的 **Security** 标签页。
2. 点击 **Advisories** → **Report a vulnerability**。
3. 请尽量附带：
   - 受影响版本（Release tag 或 commit hash）；
   - 触发路径与最小复现步骤或 PoC（可在本地隔离目录复现，请不要对公网他人服务做测试）；
   - 影响范围评估（例如：本机跨源调用、恶意整合包写入、路径穿越、供应链哈希绕过、凭据泄露、SSRF 等）；
   - 可行的缓解或修复建议（如有）。

我们会在确认后尽快评估并修复，修复后发布新版本并更新 Release 说明。

## 安全使用建议（普通用户）

- **不要把管理后端端口（默认 17890）映射到公网。** PSL 后端只监听 `127.0.0.1`，API 鉴权 token 每次进程启动随机生成，但它不是给公网暴露设计的。
- **谨慎开启公网穿透白名单策略。** 开启公网隧道把服务端暴露到互联网时，建议开启 `white-list=true` 并确认进入白名单的玩家身份；使用离线登录（`online-mode=false`）时尤其要配合白名单或身份插件，谨防陌生人扫到公网端口破坏存档。
- **下载整合包来源要可信。** PSL 会对 `.mrpack` 和压缩包做路径穿越、脚本注入和体积上限防护，并在安装官方加载器时强校验 Mojang/Forge/NeoForge 官方 `.sha1`，但模组本身的恶意行为（游戏内逻辑）不属于哈希校验能阻止的范围，请选择可信整合包来源。
- **不要把账号 token / 樱花访问密钥贴进日志或截图。** PSL 会在错误信息与日志中尽量做脱敏，并用 Windows 本机账户加密（DPAPI）存储凭据，但明文粘贴到群聊/公开 Issue 仍会泄露账号。

## 内部安全模型摘要（供审计参考）

- **本机 HTTP 面**：绑定 `127.0.0.1`；校验 `Host` 精确端口防 DNS Rebinding；校验 `Origin`/`Referer`；除 `/api/health` 外要求 `X-MCSC-Token`（`hmac.compare_digest` 比对）；非上传请求体 2MB 上限与 socket 超时；响应带 `X-Content-Type-Options: nosniff`。
- **公网分享单端口（`pack_mux.py`）**：与 Minecraft TCP 流复用同一个隧道端口；请求头 10 秒墙钟截止防 slowloris，连接数上限限制；`/.psl/` 下载接口只按名片内登记的 SHA-1 文件名分发白名单文件（拒绝任意路径读取），Range 请求严格解析。
- **下载信任链**：根版本清单与 Java 根元数据只从 Mojang 官方拉取；安装器 `.sha1` 只信官方；跳转逐跳校验白名单域（HTTPS、点边界后缀匹配、拒绝 URL 内嵌账密）；落盘前强哈希校验。
- **密钥存储**：账号 token 与穿透密钥落盘使用 Windows DPAPI 加密并收窄文件 ACL，内存中使用标准字段，停止隧道落盘不写明文。
- **桌面壳（WebView2）**：不关闭 Chromium 沙箱，默认 Deny 页面权限请求，限制同源导航与 `WebMessageReceived` 来源校验；只自动拉起并管理自己启动的后端进程（`OwnsBackend`）。
