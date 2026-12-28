# -*- coding: utf-8 -*-
"""受控 HTTP 下载：域名白名单 + 跳转逐跳校验 + 直连/系统代理自动回退 + SHA1/SHA512 校验 + 原子落盘。

只用于官方安装器、Modrinth CDN 模组与本机隔离测试（localhost）；不执行下载下来的任何脚本。
"""
import hashlib
import os
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "MC-KaiFuTai/2.0 (+local-server-tool)"
DEFAULT_ALLOWED_HOSTS = {
    "cdn.modrinth.com", "api.modrinth.com",
    "maven.neoforged.net", "maven.minecraftforge.net", "maven.fabricmc.net", "meta.fabricmc.net",
    "libraries.minecraft.net", "piston-meta.mojang.com", "launchermeta.mojang.com",
    "piston-data.mojang.com", "resources.download.minecraft.net", "launcher.mojang.com",
    "bmclapi2.bangbang93.com", "mirrors.ustc.edu.cn", "unicom.mirrors.ustc.edu.cn",
    # BMCLAPI 302 实际 CDN 分发域（bmclapi.mcsw.io / bmclapi6.mcsw.io 等，2026-12-28 实测）：
    # host_allowed 按「精确或点边界子域」匹配，因此放 "mcsw.io" 即可精确覆盖 *.mcsw.io。
    # 2026-12-28 下午实测 BMCLAPI 又在官方签名直链中轮询加入芒果帆域 CDN（bmclapi.mangofanfan.cn，
    # 返回 206 与 /download/<sha1>?s=...&e=... 官方签名 URL，文件仍强制核对 Mojang SHA-1）；
    # 以及赞助商专用子域 *.sakura.sld.tw（注意只写 "sakura.sld.tw" 绝不写 "sld.tw"，点边界后缀匹配
    # 保证只放行 *.sakura.sld.tw，绝不会放行公共 DDNS 上其他人的 *.sld.tw 域名）。
    "mcsw.io", "mangofanfan.cn", "sakura.sld.tw",
    # MirrorZ（mirrors.cernet.edu.cn）与 BMCLAPI /maven 跳转链上的高校镜像入口域及 S3 落地域（nth=0..9 实测枚举，精确列名不放 edu.cn 泛后缀）
    "mirrors.cernet.edu.cn",
    "mirror.nyist.edu.cn", "mirror6.nyist.edu.cn", "mirror.lzu.edu.cn",
    "ipv6.mirrors.ustc.edu.cn", "cernet.mirrors.ustc.edu.cn",
    "mirror.nju.edu.cn", "ftp.sjtu.edu.cn", "s3.jcloud.sjtu.edu.cn",
    "mirrors.hit.edu.cn", "mirrors6.hit.edu.cn",
    "cdn-raw.modrinth.com", "mod.mcimirror.top",
    "edge.forgecdn.net", "media.forgecdn.net", "mediafilez.forgecdn.net",
    "authlib-injector.yushi.moe",
}
_PROXY_SLOW_HOSTS = {"maven.neoforged.net", "maven.minecraftforge.net", "api.modrinth.com"}


class DownloadError(RuntimeError):
    pass


class DownloadCancelled(DownloadError):
    """下载被外部主动取消（应立即终止，不得切换镜像继续下载）。"""


def is_local_host(host):
    return (host or "").lower() in ("127.0.0.1", "localhost")


def host_allowed(url, allowed_hosts=None):
    try:
        u = urllib.parse.urlparse(url)
    except Exception:
        return False
    if u.username or u.password:
        return False
    host = (u.hostname or "").lower()
    if u.scheme != "https" and not (u.scheme == "http" and is_local_host(host)):
        return False
    if is_local_host(host):
        return True
    hosts = DEFAULT_ALLOWED_HOSTS if allowed_hosts is None else allowed_hosts
    return any(host == h or host.endswith("." + h) for h in hosts)


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts):
        super().__init__()
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not host_allowed(newurl, self.allowed_hosts):
            raise DownloadError(f"下载重定向到了不在白名单内的地址，已拒绝：{newurl[:120]}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_url(url, use_proxy=False, timeout=20, allowed_hosts=None, headers=None):
    if not host_allowed(url, allowed_hosts):
        raise DownloadError(f"下载地址不在白名单内：{url[:120]}")
    hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    for k, v in (headers or {}).items():
        hdrs[k] = v
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    proxies = None if use_proxy else {}
    proxy_handler = urllib.request.ProxyHandler() if use_proxy else urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(proxy_handler, _CheckedRedirect(allowed_hosts))
    return opener.open(req, timeout=timeout)


def fetch_bytes(url, timeout=10, max_bytes=16 * 1024 * 1024, allowed_hosts=None):
    """小文件读取（JSON / .sha1），直连与系统代理自动回退。"""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    order = (False, True) if host not in _PROXY_SLOW_HOSTS or is_local_host(host) else (True, False)
    errs = []
    for use_proxy in order:
        try:
            with _open_url(url, use_proxy=use_proxy, timeout=timeout, allowed_hosts=allowed_hosts) as r:
                data = r.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise DownloadError(f"响应超过大小限制（>{max_bytes}）")
                return data
        except Exception as e:
            errs.append(f"{'代理' if use_proxy else '直连'}: {e}")
    raise DownloadError(f"读取失败 {url.split('/')[-1]}：" + "；".join(errs))


def _write_stream_to_part(url, part_path, max_bytes, progress_cb, timeout, allowed_hosts, cancel_check=None):
    use_proxy_orders = []
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host in _PROXY_SLOW_HOSTS and not is_local_host(host):
        use_proxy_orders = [True, False]
    else:
        use_proxy_orders = [False, True]
    last_err = None
    for use_proxy in use_proxy_orders:
        try:
            got = 0
            with _open_url(url, use_proxy=use_proxy, timeout=timeout, allowed_hosts=allowed_hosts) as resp:
                # 单流顺序下载必须以 "wb" 从字节 0 覆盖写（若之前分段失败已预分配文件，必须清掉脏字节）
                with open(part_path, "wb") as out:
                    while True:
                        if cancel_check and cancel_check():
                            raise DownloadCancelled("已取消下载")
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        got += len(chunk)
                        if max_bytes and got > max_bytes:
                            raise DownloadError(f"文件超过大小上限（>{max_bytes} 字节）")
                        out.write(chunk)
                        if progress_cb:
                            progress_cb(got)
                    out.flush()
                    os.fsync(out.fileno())
            if got == 0:
                raise DownloadError("下载得到空文件")
            return use_proxy
        except DownloadCancelled:
            try:
                Path(part_path).unlink(missing_ok=True)
            except Exception:
                pass
            raise
        except Exception as e:
            last_err = e
            try:
                Path(part_path).unlink(missing_ok=True)
            except Exception:
                pass
    raise DownloadError(f"{url} -> {last_err}")


def file_digest(path, algo="sha512"):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_digest(path, algo, expected):
    if not expected:
        return True
    actual = file_digest(path, algo)
    return actual == str(expected).strip().lower()


def commit_no_overwrite(part_path, dest_path, overwrite=False):
    dest_path = Path(dest_path)
    if overwrite:
        os.replace(str(part_path), str(dest_path))
        return dest_path
    if dest_path.exists():
        raise DownloadError(f"目标文件已存在，拒绝覆盖：{dest_path.name}")
    try:
        os.link(str(part_path), str(dest_path))  # 同卷硬链接：原子且绝不覆盖
        Path(part_path).unlink(missing_ok=True)
        return dest_path
    except FileExistsError:
        raise DownloadError(f"目标文件已存在，拒绝覆盖：{dest_path.name}")
    except OSError:
        pass  # 文件系统不支持硬链接时退回独占写入
    # 独占创建目标再写入，写完前外部进程不可见替换（同卷临时名后再无覆盖提交由硬链接优先保障）
    fd = os.open(str(dest_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "wb") as out, open(part_path, "rb") as src:
            shutil.copyfileobj(src, out, 1024 * 256)
            out.flush()
            os.fsync(out.fileno())
    except Exception:
        try:
            dest_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    finally:
        try:
            Path(part_path).unlink(missing_ok=True)
        except Exception:
            pass
    return dest_path


def download_verified(urls, dest_path, sha512="", sha1="", max_bytes=1024 ** 3, timeout=45,
                      allowed_hosts=None, overwrite=False, progress_cb=None, expected_size=-1,
                      cancel_check=None, enable_segments=True):
    """按候选 URL 顺序下载并校验哈希；全部失败抛出 DownloadError，不留半文件。

    - 大文件（≥4MB）优先尝试 `range_dl` 自适应分段下载；不支持 Range 或分段异常时自动回退到单流
      顺序下载（`"wb"` 从字节 0 重写 `.part`，杜绝预分配残留字节）。
    - `expected_size > 0` 时先做大小比对提示（最终以 sha1/sha512 哈希为准）。
    - `cancel_check()` 返回 True 时抛 `DownloadCancelled` 立即终止，不继续尝试后续 URL。
    """
    if isinstance(urls, str):
        urls = [urls]
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    algo, expected = ("sha512", sha512) if sha512 else (("sha1", sha1) if sha1 else ("", ""))
    errors = []
    for url in urls:
        if cancel_check and cancel_check():
            raise DownloadCancelled("已取消下载")
        if not host_allowed(url, allowed_hosts):
            errors.append(f"非白名单地址已跳过：{url[:80]}")
            continue
        part = dest_path.parent / f".{dest_path.name}.part-{os.getpid()}-{threading.get_ident()}"
        try:
            did_seg = False
            if enable_segments and not (max_bytes and max_bytes < 4 * 1024 * 1024):
                from . import range_dl
                did_seg = range_dl.try_segmented(
                    url, part, int(expected_size or -1), int(max_bytes or 0), timeout,
                    allowed_hosts, cancel_check=cancel_check, progress_cb=progress_cb,
                )
            if not did_seg:
                _write_stream_to_part(url, part, max_bytes, progress_cb, timeout, allowed_hosts, cancel_check=cancel_check)
            if expected_size and expected_size > 0 and part.stat().st_size != int(expected_size):
                raise DownloadError(f"下载大小与预期不符（{part.stat().st_size}/{expected_size}）")
            if expected and not verify_digest(part, algo, expected):
                raise DownloadError(f"{algo.upper()} 校验不一致（下载文件与官方哈希不符）")
            commit_no_overwrite(part, dest_path, overwrite=overwrite)
            return {
                "path": str(dest_path),
                "size": dest_path.stat().st_size,
                "sha1": file_digest(dest_path, "sha1"),
                "sha512": file_digest(dest_path, "sha512"),
                "source_url": url,
                "hash_verified": algo if expected else "",
                "mode": ("segmented" if did_seg else "stream"),
            }
        except DownloadCancelled:
            try:
                Path(part).unlink(missing_ok=True)
            except Exception:
                pass
            raise
        except Exception as e:
            errors.append(f"{url.split('/')[-1][:48]}: {e}")
            try:
                Path(part).unlink(missing_ok=True)
            except Exception:
                pass
    raise DownloadError("；".join(errors[-3:]) if errors else "没有可尝试的下载地址")
