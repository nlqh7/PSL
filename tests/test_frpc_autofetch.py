# -*- coding: utf-8 -*-
"""源码克隆未带 frpc.exe 时的官方自动补齐隔离测试（纯离线假 zip + 临时路径，绝不联网、不碰真实 tools/frp/frpc.exe 与 data/tunnel.json）。"""
import hashlib
import io
import os
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="psl_frpc_autofetch_")).resolve()

from server import tunnel  # noqa: E402

FAKE_EXE = b"MZ-fake-frpc-binary-for-unit-test" * 64
FAKE_LICENSE = b"Apache License 2.0 (fake test body)"


def make_zip(exe_bytes=FAKE_EXE, extra_entries=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("frp_0.61.1_windows_amd64/frpc.exe", exe_bytes)
        zf.writestr("frp_0.61.1_windows_amd64/LICENSE", FAKE_LICENSE)
        for name, body in extra_entries:
            zf.writestr(name, body)
    return buf.getvalue()


class FakeOpener:
    def __init__(self, raw=b"", err=None):
        self.raw = raw
        self.err = err
        self.calls = 0

    def open(self, req, timeout=0):
        self.calls += 1
        if self.err is not None:
            raise self.err
        data = self.raw

        class R(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()
        return R(data)


def set_expected_hash(raw_zip, exe_bytes=FAKE_EXE):
    tunnel.FRP_ZIP_SHA256 = hashlib.sha256(raw_zip).hexdigest()
    tunnel.FRP_EXE_SHA256 = hashlib.sha256(exe_bytes).hexdigest()


def main():
    saved_bundled = tunnel.BUNDLED_FRPC
    saved_cfg = tunnel.CFG_FILE
    saved_env = os.environ.get("MCSC_NO_FRPC_DOWNLOAD")
    saved_zip_sha = tunnel.FRP_ZIP_SHA256
    saved_exe_sha = tunnel.FRP_EXE_SHA256
    try:
        tunnel.BUNDLED_FRPC = TMP / "proj" / "tools" / "frp" / "frpc.exe"
        tunnel.CFG_FILE = TMP / "proj" / "data" / "tunnel.json"

        # 1. 已有内置 frpc.exe：直接复用，绝不发起任何下载
        tunnel.BUNDLED_FRPC.parent.mkdir(parents=True, exist_ok=True)
        tunnel.BUNDLED_FRPC.write_bytes(b"EXISTING_FRPC")
        op0 = FakeOpener(err=AssertionError("已有 frpc 不应触发下载"))
        p0 = tunnel.ensure_bundled_frpc(opener=op0)
        assert Path(p0).is_file() and op0.calls == 0, (p0, op0.calls)

        # 2. 缺失时从官方 zip 自动补齐：校验哈希、原子落盘、提取 LICENSE、忽略路径穿越条目
        tunnel.BUNDLED_FRPC.unlink()
        raw_ok = make_zip(extra_entries=[
            ("../evil.exe", b"EVIL"),
            ("frp_0.61.1_windows_amd64/sub/frpc_extra.txt", b"sub"),
        ])
        set_expected_hash(raw_ok)
        op1 = FakeOpener(raw=raw_ok)
        p1 = tunnel.ensure_bundled_frpc(opener=op1)
        assert Path(p1).read_bytes() == FAKE_EXE, "frpc.exe 内容不一致"
        assert op1.calls == 1, "应恰好下载 1 次"
        assert tunnel.BUNDLED_FRPC.parent.joinpath("LICENSE-frp.txt").read_bytes() == FAKE_LICENSE
        assert not (TMP / "evil.exe").exists(), "路径穿越条目被写出！"
        assert not (TMP / "proj" / "tools" / "evil.exe").exists(), "路径穿越条目被写出！"
        assert list(tunnel.BUNDLED_FRPC.parent.glob("*.tmp-*")) == [], "残留临时文件未清理"

        # 3. zip 整体 SHA256 不匹配：拒绝且不写文件
        tunnel.BUNDLED_FRPC.unlink()
        tunnel.BUNDLED_FRPC.parent.joinpath("LICENSE-frp.txt").unlink()
        set_expected_hash(raw_ok)
        bad_zip = raw_ok + b"tampered"
        try:
            tunnel.ensure_bundled_frpc(opener=FakeOpener(raw=bad_zip))
            raise AssertionError("篡改 zip 未被拦截")
        except ValueError as e:
            assert "SHA256" in str(e), str(e)
        assert not tunnel.BUNDLED_FRPC.exists(), "篡改 zip 不应产出 frpc.exe"

        # 4. zip 哈希对但内部 frpc.exe 哈希不匹配（内层哈希固定）：拒绝且清理
        # 模拟下载下来的 zip 内 exe 被替换，通过固定 EXE_SHA256 校验拦截
        tunnel.FRP_EXE_SHA256 = "0" * 64
        try:
            tunnel.ensure_bundled_frpc(opener=FakeOpener(raw=raw_ok))
            raise AssertionError("内部 exe 哈希不符未被拦截")
        except ValueError as e:
            assert "SHA256" in str(e), str(e)
        assert not tunnel.BUNDLED_FRPC.exists()

        # 5. 网络失败（直连失败后回退第二个 opener 成功）：直连+代理双试容错
        set_expected_hash(raw_ok)
        tunnel.FRP_EXE_SHA256 = hashlib.sha256(FAKE_EXE).hexdigest()
        op_fail = FakeOpener(err=ConnectionError("direct failed"))
        op_ok = FakeOpener(raw=raw_ok)
        p5 = tunnel.ensure_bundled_frpc(opener=(op_fail, op_ok))
        assert Path(p5).is_file() and op_fail.calls == 1 and op_ok.calls == 1

        # 6. 禁用自动下载环境变量：不触发下载并给出明确错误
        tunnel.BUNDLED_FRPC.unlink()
        os.environ["MCSC_NO_FRPC_DOWNLOAD"] = "1"
        op_dis = FakeOpener(raw=raw_ok)
        try:
            tunnel.ensure_bundled_frpc(opener=op_dis)
            raise AssertionError("禁用自动下载未生效")
        except ValueError as e:
            assert "MCSC_NO_FRPC_DOWNLOAD" in str(e)
        assert op_dis.calls == 0
        os.environ.pop("MCSC_NO_FRPC_DOWNLOAD", None)

        # 7. _build_command 在本地缺失 frpc 时走自动补齐分支（传无效配置也能拿到 frpc 路径解析后再报配置缺项）
        raw_ok2 = make_zip()
        set_expected_hash(raw_ok2)
        # 只验证 ensure_bundled_frpc 已接入：直接检查函数调用成功且 _build_command 不再报“未找到穿透核心”原提示
        cmd_ready_path = tunnel.ensure_bundled_frpc(opener=FakeOpener(raw=raw_ok2))
        assert Path(cmd_ready_path).is_file()
        # provider=self 且 server_addr 为空时，报的是配置错误而不是找不到 frpc.exe
        try:
            tunnel._build_command({"provider": "self", "server_addr": "", "server_port": 7000}, 25565)
        except ValueError as e:
            assert "未找到穿透核心" not in str(e), f"已补齐 frpc 却仍报找不到：{e}"

        # 8. 重定向安全：仅允许官方 github.com / *.githubusercontent.com 的 https 且无 userinfo
        rh = tunnel._FrpRedirectHandler()
        req = urllib.request.Request("https://github.com/fatedier/frp/releases/download/v0.61.1/x.zip")

        class FakeFP:
            pass

        ok1 = rh.redirect_request(req, FakeFP(), 302, "Found", {}, "https://objects.githubusercontent.com/a/b.zip")
        assert ok1.get_full_url().startswith("https://objects.githubusercontent.com/")
        for bad_url in (
            "http://github.com/fatedier/frp/x.zip",
            "https://evil.com/x.zip",
            "https://fakegithub.com/x.zip",
            "https://user:pass@github.com/x.zip",
        ):
            try:
                rh.redirect_request(req, FakeFP(), 302, "Found", {}, bad_url)
                raise AssertionError(f"危险跳转未拦截：{bad_url}")
            except ValueError:
                pass

        # 9. 恢复环境变量并确认测试未碰真实仓库路径；若开发机有内置 frpc.exe，其内容保持官方原始哈希未变
        assert not str(tunnel.BUNDLED_FRPC).startswith(str(ROOT / "tools")), "测试串到了真实仓库路径"
        real_frpc = ROOT / "tools" / "frp" / "frpc.exe"
        if real_frpc.is_file():
            # 官方 frp 0.61.1 windows_amd64 原版 frpc.exe 固定 SHA256（源码克隆不跟踪该二进制，仅在本地存在时校验未被动过）
            official_sha = "d9a8cf8bc61bd5c8d57a2a4801316a18291f76d45dc5fd8aaf425bd91b57159d"
            assert hashlib.sha256(real_frpc.read_bytes()).hexdigest() == official_sha, "本地真实 frpc.exe 被测试改动！"

        print("PASS test_frpc_autofetch (9 groups)")
    finally:
        tunnel.BUNDLED_FRPC = saved_bundled
        tunnel.CFG_FILE = saved_cfg
        tunnel.FRP_ZIP_SHA256 = saved_zip_sha
        tunnel.FRP_EXE_SHA256 = saved_exe_sha
        if saved_env is None:
            os.environ.pop("MCSC_NO_FRPC_DOWNLOAD", None)
        else:
            os.environ["MCSC_NO_FRPC_DOWNLOAD"] = saved_env
        import shutil
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
