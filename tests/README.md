# 测试说明

`tests/` 下的 `test_*.py` 都是**可直接用 Python 标准库运行的隔离测试脚本**（不强制要求 pytest，直接 `python tests/xxx.py` 即可，每个文件末尾也有 `if __name__ == "__main__"` 入口）。

## 隔离红线

- 测试使用 `tempfile` 临时目录作为服务端目录、模组目录、配置目录与 `LOCALAPPDATA`，退出时自动清理；
- 使用随机空闲端口，**不占用或连接**正在运行的正式实例（默认 `17890`）；
- **绝不启动真实的 Minecraft 服务端**（Java 进程均用临时脚本/mock 替代），**绝不修改真实世界的 `server.properties` / `eula.txt` / 白名单 / 玩家存档**；
- 涉及外网 API、樱花接口、下载源的用例均注入假连接/假响应或内存合成的 zip，不需要真实账号密钥。

## 运行示例

```bash
python tests/test_launch_args_resolve.py     # 通用启动参数解析（win_args.txt 自动发现 / -jar 回退）
python tests/test_frpc_autofetch.py          # frpc 自动补齐双层哈希/重定向/原子写（纯离线，不联网）
python tests/test_tunnel_security.py         # DPAPI 密钥、TOML 注入、脱敏与樱花 API 跳转
python tests/test_security_audit.py          # 系统性安全审计回归（官方哈希、mrpack 防注入、白名单 UUID 等）
python tests/test_pack_init_transaction.py   # 整合包初始化事务与回滚
```

`.github/workflows/tests.yml` 在 GitHub Actions `windows-latest` 上自动运行一组纯离线、零外部二进制依赖的测试子集（全新克隆源码、未下载 `frpc.exe` 的环境下全部通过）。
