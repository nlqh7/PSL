# tools/frp 目录说明

本目录存放内网穿透客户端 `frpc` 的说明与许可证。

- **为什么 git 源码仓库里不放 `frpc.exe`？**
  官方未压缩的 `frpc.exe` 约 15 MB，作为第三方预编译二进制不放入源码历史，保持仓库轻量干净；其上游为 `fatedier/frp`（Apache-2.0，许可证全文见本目录 `LICENSE-frp.txt`）。

- **用户怎么拿到 `frpc.exe`？**
  1. **下载 Release 便携包（推荐普通用户）**：`tools/build_release.py` 打出的 `PSL-*-win-x64.zip` 已经预置好官方未修改的 `frpc.exe` 与本目录许可证，开箱即用。
  2. **直接跑源码**：当你首次真正开启内网隧道时，如果 `tools/frp/frpc.exe` 不存在，`server/tunnel.py` 的 `ensure_bundled_frpc()` 会自动从 GitHub 官方 `fatedier/frp` Release `v0.61.1` 下载 `frp_0.61.1_windows_amd64.zip`，校验：
     - 整包 SHA256 = `e0094cd0baf03d5ff9ce9739199406871ad8788cf51e766f00ad3a9e7a836f3a`
     - 解压出的 `frpc.exe` 单文件 SHA256 = `d9a8cf8bc61bd5c8d57a2a4801316a18291f76d45dc5fd8aaf425bd91b57159d`
     两层哈希完全一致才会原子写入本目录 `frpc.exe`，并附带写入 `LICENSE-frp.txt`。
     - 平时查询状态轮询**不会**触发下载；跳转严格限制为 `github.com` 与 `*.githubusercontent.com` 的 HTTPS 地址。
     - 如需离线或内网环境禁用自动下载，可设置环境变量 `MCSC_NO_FRPC_DOWNLOAD=1`，然后自行把官方 `frpc.exe` 放到本目录，或在「其他线路 → 高级设置」里指定你自定义的 `frpc` 路径（注意高级设置里指定的可执行文件需你自行确认来源可信）。
