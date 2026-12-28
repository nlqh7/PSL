# -*- coding: utf-8 -*-
"""通用默认启动参数解析隔离测试（纯临时目录，不启动 Java）：显式配置保持严格、留空自动找 win_args.txt 或回退 server.jar。"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.config import DEFAULT_SETTINGS  # noqa: E402
from server.manager import _resolve_launch_tail  # noqa: E402


def main():
    assert DEFAULT_SETTINGS["launch_arg_file"] == "", DEFAULT_SETTINGS["launch_arg_file"]
    assert DEFAULT_SETTINGS["java_path"] == ""
    assert "1MC" not in DEFAULT_SETTINGS["server_dir"]

    with tempfile.TemporaryDirectory(prefix="psl_launch_tail_") as td:
        sd = Path(td)
        # 1. 显式配置存在 -> 严格用显式相对路径（斜杠规整为 /）
        (sd / "args").mkdir()
        (sd / "args" / "win.txt").write_text("-X", encoding="utf-8")
        ok, tail, err = _resolve_launch_tail(sd, {"launch_arg_file": "args\\win.txt"}, {})
        assert ok and tail == ["@args/win.txt"], (ok, tail, err)

        # 2. 显式配置不存在 -> 明确报错
        ok, tail, err = _resolve_launch_tail(sd, {"launch_arg_file": "missing.txt"}, {})
        assert not ok and "启动参数文件不存在" in err and tail == []

        # 3. 留空 + 任意版本 NeoForge win_args.txt（不再是写死 21.1.192） -> 自动发现
        nf = sd / "libraries" / "net" / "neoforged" / "neoforge" / "21.1.220" / "win_args.txt"
        nf.parent.mkdir(parents=True)
        nf.write_text("-p x", encoding="utf-8")
        ok, tail, err = _resolve_launch_tail(sd, {"launch_arg_file": "", "loader": "NeoForge 21.1.220"}, DEFAULT_SETTINGS)
        assert ok and tail == ["@libraries/net/neoforged/neoforge/21.1.220/win_args.txt"], (ok, tail, err)

        # 4. 同时存在 Forge 与 NeoForge：按实例 loader 字段选择 Forge
        fg = sd / "libraries" / "net" / "minecraftforge" / "forge" / "1.20.1-47.3.0" / "win_args.txt"
        fg.parent.mkdir(parents=True)
        fg.write_text("-p y", encoding="utf-8")
        ok, tail, err = _resolve_launch_tail(sd, {"launch_arg_file": "", "loader": "Forge 47.3.0"}, DEFAULT_SETTINGS)
        assert ok and "minecraftforge" in tail[0], (ok, tail, err)
        ok, tail, err = _resolve_launch_tail(sd, {"launch_arg_file": "", "loader": "NeoForge"}, DEFAULT_SETTINGS)
        assert ok and "neoforged" in tail[0], (ok, tail, err)

    # 5. 无 win_args.txt 但有 server.jar -> 回退 -jar server.jar；都没有 -> 人话报错
    with tempfile.TemporaryDirectory(prefix="psl_launch_jar_") as td:
        sd = Path(td)
        (sd / "server.jar").write_bytes(b"PK\x03\x04fake")
        ok, tail, err = _resolve_launch_tail(sd, {}, DEFAULT_SETTINGS)
        assert ok and tail == ["-jar", "server.jar"], (ok, tail, err)
        (sd / "server.jar").unlink()
        ok, tail, err = _resolve_launch_tail(sd, {}, DEFAULT_SETTINGS)
        assert not ok and "server.jar" in err and "win_args.txt" in err

    print("PASS test_launch_args_resolve (5 groups)")


if __name__ == "__main__":
    main()
