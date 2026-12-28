# -*- coding: utf-8 -*-
"""自适应多连接分段下载引擎（纯标准库，供 net_dl / client_runtime 使用）。

规则与参数参考 PCL2-CE `Network/Downloader/AdaptiveRangeDownloader.cs`（公开算法参数与调度思想）与
PCL 原版 `ModNet.vb`；本文件为独立 Python 实现（不依赖 C# 代码）。

核心机制：
1. 小文件（< 4MB）直接跳过，不发探测请求，交给单流顺序下载。
2. 探测用 `Range: bytes=0-0` + `Accept-Encoding: identity`，必须返回 **206** 且 `Content-Range` 的
   unit=bytes、from=0、to=0、total>0（且与已知 expected_size 一致、不超过 max_bytes）才进入分段模式。
3. 目标段大小 8MB（分段数 `ceil(total/8MB)`，上限 128），并发 worker 数 `min(段数, 8)`。
   - 每个分段都带 `Range: cur-end` 与 `Accept-Encoding: identity`。
   - 严格校验最终响应：必须 HTTP 206，且 `Content-Range` 解析出的 (from, to, total) 与请求区间和总长完全一致；
     任一项不符**立即关流**抛 `_RangeRejected`（实测 `mirrors.ustc.edu.cn/bmclapi/...` 对 Range 返回 200 全量流，
     不拦截就会把全文件错写到偏移处！），整文件回退到调用方的单流顺序下载（从字节 0 截断重写 `.part`）。
4. 慢段劈半接力：分段运行 ≥ 8s、剩余 ≥ 1MB 时每 0.5s 采样速率；当「自身速率 < 其他活跃段中位数/4 且中位数 ≥ 128KB/s」
   或「自身 < 50KB/s 且最快段 ≥ 128KB/s」时判定慢段（确保至少有一个分段明显更快，避免全源限速时全体反复重启）。
   慢连接关闭后，若剩余 ≥ 2MB 且段总数 < 128 则从当前位置中点劈成两段归还共享队列，否则原段从当前位置续传归还队列；
   失败重试最多 2 次（重试前随机等 0.25~1.0s），已写入的字节不重下、进度字节只累计一次（用 cur - base 精确计算）。
5. 任何分段异常、取消或回退都不直接触碰目标路径：只在临时 `.part` 文件内工作，由 `net_dl.download_verified`
   做最终 SHA1/SHA512 校验后再原子提交；取消立即终止所有 worker 并抛 `net_dl.DownloadCancelled`。
"""
from __future__ import annotations

import math
import os
import queue
import random
import re
import threading
import time
import urllib.parse
from collections import deque

from . import net_dl

SMALL_FILE_THRESHOLD = 4 * 1024 * 1024       # 4 MB：小于此不启用分段
TARGET_SEGMENT_SIZE = 8 * 1024 * 1024        # 8 MB：目标单段大小
MAX_INITIAL_SEGMENTS = 128                   # 初始分段数上限
MAX_EXPANDED_SEGMENTS = 128                  # 劈半后总段数上限（防碎片化）
MAX_WORKERS = 8                              # 单文件最大并发连接数
CHUNK_SIZE = 64 * 1024                       # 单次读取 64 KB
SEGMENT_SOCKET_TIMEOUT = 15                  # 单次连接/读超时 15s

SLOW_CHECK_SECONDS = 8.0                     # 至少运行 8s 后才评估慢段
SLOW_SPEED_BPS = 50 * 1024.0                 # 绝对慢速阈值 50 KB/s
CLEARLY_FAST_BPS = 128 * 1024.0              # 明显较快阈值 128 KB/s
SLOW_CHECK_MIN_REMAINING = 1 * 1024 * 1024   # 剩余 >=1MB 才评估（收尾段不折腾）
SLOW_SPLIT_MIN_REMAINING = 2 * 1024 * 1024   # 剩余 >=2MB 才允许劈半

MAX_SEGMENT_RETRIES = 2                      # 单段最多重试 2 次
PROGRESS_INTERVAL = 0.2                      # 进度回调 200ms 节流（5Hz）

_CR_RE = re.compile(r"^\s*bytes\s+(\d+)\s*-\s*(\d+)\s*/\s*(\d+)\s*$", re.I)


class _RangeRejected(Exception):
    """服务端不支持或不遵守本次分段请求（非 206 或 Content-Range 不匹配）→ 整文件回退单流。"""


class _SlowSegment(Exception):
    """慢段：主动断开连接，归还剩余任务（劈半或续传）给其他 worker 接力。"""


def parse_content_range(value: str):
    """解析 `bytes 0-0/12345` → `(0, 0, 12345)`；非法返回 None。"""
    m = _CR_RE.match(str(value or ""))
    if not m:
        return None
    a, b, t = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if a < 0 or b < a or t <= b:
        return None
    return a, b, t


def _proxy_orders(url: str) -> list[bool]:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host in net_dl._PROXY_SLOW_HOSTS and not net_dl.is_local_host(host):
        return [True, False]
    return [False, True]


def _open_range(url: str, start: int, end: int, timeout: float, allowed_hosts):
    """打开一个 Range 请求（按直连/代理顺序尝试），返回 response 对象；调用方负责关闭。"""
    hdrs = {
        "Range": f"bytes={start}-{end}",
        "Accept-Encoding": "identity",
    }
    last_err = None
    for use_proxy in _proxy_orders(url):
        try:
            return net_dl._open_url(
                url, use_proxy=use_proxy,
                timeout=min(float(timeout or SEGMENT_SOCKET_TIMEOUT), SEGMENT_SOCKET_TIMEOUT),
                allowed_hosts=allowed_hosts, headers=hdrs,
            )
        except net_dl.DownloadCancelled:
            raise
        except Exception as e:
            last_err = e
    raise net_dl.DownloadError(f"Range 连接失败：{last_err}")


def _probe_size_and_url(url: str, expected_size: int, max_bytes: int, timeout: float, allowed_hosts, cancel_check=None):
    """探测是否支持分段并返回 (total, resolved_url)。

    BMCLAPI 等镜像主入口会在每次请求时按负载均衡 302 到不同 CDN 节点（有的支持 Range，有的返回 200 全量）。
    若每个分段都各自请求原始入口 URL，N 个分段会落到 N 个不同镜像且反复打主入口触发 429 限流。
    因此探测成功时顺便拿到响应最终 URL（仅限白名单内 https 地址）作为所有分段共用的签名直链。
    """
    if expected_size and expected_size >= 0 and expected_size < SMALL_FILE_THRESHOLD:
        return None, None
    if cancel_check is not None and cancel_check():
        raise net_dl.DownloadCancelled("已取消下载")
    try:
        resp = _open_range(url, 0, 0, timeout, allowed_hosts)
    except net_dl.DownloadCancelled:
        raise
    except Exception:
        return None, None
    try:
        status = getattr(resp, "status", None) or resp.getcode()
        cr = parse_content_range(resp.headers.get("Content-Range") or "")
        if status != 206 or cr is None:
            return None, None
        f0, t0, total = cr
        if f0 != 0 or t0 != 0 or total <= 0:
            return None, None
        if expected_size and expected_size > 0 and total != expected_size:
            return None, None
        if max_bytes and total > max_bytes:
            return None, None
        if total < SMALL_FILE_THRESHOLD:
            return None, None
        # 读掉这 1 字节探测体再关闭，避免带未读数据 close 触发 TCP RST
        try:
            resp.read(16)
        except Exception:
            pass
        resolved = url
        try:
            cand = resp.geturl()
            if cand and isinstance(cand, str) and net_dl.host_allowed(cand, allowed_hosts):
                resolved = cand
        except Exception:
            pass
        return total, resolved
    except Exception:
        return None, None
    finally:
        try:
            resp.close()
        except Exception:
            pass


def probe_size(url: str, expected_size: int, max_bytes: int, timeout: float, allowed_hosts, cancel_check=None):
    """探测是否支持分段：返回 total 字节数，不支持返回 None（对外契约保持不变）。"""
    total, _ = _probe_size_and_url(url, expected_size, max_bytes, timeout, allowed_hosts, cancel_check=cancel_check)
    return total


class _Session:
    def __init__(self, url, part_path, total, timeout, allowed_hosts, cancel_check, progress_cb, fallback_url=None):
        self.url = url
        self.fallback_url = fallback_url or url
        self.part_path = str(part_path)
        self.total = int(total)
        self.timeout = timeout
        self.allowed_hosts = allowed_hosts
        self.cancel_check = cancel_check
        self.progress_cb = progress_cb

        self.lock = threading.RLock()
        self.q: queue.Queue = queue.Queue()
        self.pending_tasks = 0                 # 队列中 + 正在处理的分段任务数
        self.next_seg_id = 1
        self.segments_created = 0
        self.stop_reason: Exception | None = None
        self.range_rejected = False

        self.active_rates: dict[int, tuple[float, float]] = {}  # seg_id -> (rate, ts)
        self.completed_rates: deque = deque(maxlen=8)

        self.last_prog_t = 0.0
        self.last_prog_b = 0

        self.fh = None
        self.write_lock = threading.Lock()

    # 进度字节 = 所有曾创建分段的 (cur - base) 之和（劈半时原段 cur 不变、新段 cur=base，永不重复计数）
    def report_progress(self, force=False):
        if not self.progress_cb:
            return
        now = time.monotonic()
        with self.lock:
            done = sum(s["cur"] - s["base"] for s in self.all_segments)
            if not force and (now - self.last_prog_t) < PROGRESS_INTERVAL:
                return
            self.last_prog_t = now
        try:
            self.progress_cb(int(done))
        except Exception:
            pass

    def put_seg(self, seg: dict, new_task=False):
        with self.lock:
            self.all_segments.append(seg)
            self.segments_created += 1
            if new_task:
                self.pending_tasks += 1
        self.q.put(seg)

    def finish_one_task(self):
        with self.lock:
            self.pending_tasks -= 1
            done_all = (self.pending_tasks == 0)

    def cancel_requested(self) -> bool:
        return bool(self.cancel_check and self.cancel_check())


def _validate_segment_response(resp, req_start: int, req_end: int, total: int):
    status = getattr(resp, "status", None) or resp.getcode()
    cr = parse_content_range(resp.headers.get("Content-Range") or "")
    if status != 206 or cr is None:
        raise _RangeRejected(f"分段响应非 206（HTTP {status}）")
    f0, t0, tt = cr
    if f0 != req_start or t0 != req_end or tt != total:
        raise _RangeRejected(f"Content-Range 与请求不一致（{cr} != {req_start}-{req_end}/{total}）")


def _write_at(sess: _Session, offset: int, buf: bytes):
    with sess.write_lock:
        sess.fh.seek(offset)
        sess.fh.write(buf)


def _worker_loop(sess: _Session):
    while True:
        with sess.lock:
            if sess.stop_reason is not None or sess.range_rejected:
                return
            if sess.pending_tasks == 0:
                return
        if sess.cancel_requested():
            with sess.lock:
                if sess.stop_reason is None:
                    sess.stop_reason = net_dl.DownloadCancelled("已取消下载")
            return

        # 阻塞等待队列任务（带超时以便及时响应其他 worker 结束/停止）
        try:
            seg = sess.q.get(timeout=0.2)
        except queue.Empty:
            continue

        # 已写满的分段直接收尾并递减任务计数（劈半/末尾重入队恰好已完成的情况）
        if seg["cur"] > seg["end"]:
            sess.q.task_done()
            sess.finish_one_task()
            continue

        try:
            _run_segment(sess, seg)
            with sess.lock:
                if seg["cur"] >= seg["end"] + 1:
                    sess.active_rates.pop(seg["id"], None)
                    r = seg.get("last_rate", 0.0)
                    if r > 0:
                        sess.completed_rates.append(r)
            sess.q.task_done()
            sess.finish_one_task()
            # 若为原段劈半，队列里还有另一半，pending_tasks 已由调用处调整；这里正常递减自身这一项
        except Exception as exc:
            sess.q.task_done()
            _handle_seg_failure(sess, seg, exc)


def _run_segment(sess: _Session, seg: dict):
    start_pos = seg["cur"]
    req_end = seg["end"]
    t_start = time.monotonic()
    last_sample_t = t_start
    last_sample_bytes = seg["cur"]
    seg["last_rate"] = 0.0
    rate = 0.0
    bytes_this_conn = 0

    try:
        resp = _open_range(sess.url, start_pos, req_end, sess.timeout, sess.allowed_hosts)
    except Exception as exc:
        # 固定的 CDN 签名直链若连接失败（节点临时不可用），回退原始入口 URL 再试一次
        if sess.fallback_url and sess.fallback_url != sess.url:
            try:
                resp = _open_range(sess.fallback_url, start_pos, req_end, sess.timeout, sess.allowed_hosts)
            except Exception as exc2:
                raise net_dl.DownloadError(f"分段连接失败：{exc2}") from exc
        else:
            raise net_dl.DownloadError(f"分段连接失败：{exc}") from exc

    try:
        _validate_segment_response(resp, start_pos, req_end, sess.total)
        while True:
            if sess.cancel_requested():
                raise net_dl.DownloadCancelled("已取消下载")
            with sess.lock:
                if sess.stop_reason is not None or sess.range_rejected:
                    return
            if seg["cur"] > seg["end"]:
                return

            buf = resp.read(CHUNK_SIZE)
            if not buf:
                if seg["cur"] <= seg["end"]:
                    raise IOError(f"分段提前结束（{seg['cur'] - seg['base']}/{seg['end'] - seg['base'] + 1}）")
                return

            want = seg["end"] - seg["cur"] + 1
            if len(buf) > want:
                # 服务端返回超出请求范围的字节，立即判为不支持 Range
                raise _RangeRejected("分段返回字节超出请求区间")

            pos = seg["cur"]
            _write_at(sess, pos, buf)
            seg["cur"] += len(buf)
            bytes_this_conn += len(buf)

            now = time.monotonic()
            if now - last_sample_t >= 0.5:
                dt = max(0.001, now - last_sample_t)
                rate = (seg["cur"] - last_sample_bytes) / dt
                seg["last_rate"] = rate
                last_sample_t = now
                last_sample_bytes = seg["cur"]
                with sess.lock:
                    sess.active_rates[seg["id"]] = (rate, now)
                sess.report_progress(force=False)

            # 慢段检测（PCL AdaptiveRangeDownloader 同公式：需有其他明显更快的分段，避免全源限速时全体重启）
            now_elapsed = time.monotonic() - t_start
            remaining = seg["end"] - seg["cur"] + 1
            if (bytes_this_conn > 0 and now_elapsed >= SLOW_CHECK_SECONDS
                    and remaining >= SLOW_CHECK_MIN_REMAINING):
                own_rate = rate
                with sess.lock:
                    peers = [r for (r, ts) in sess.active_rates.values() if now - ts <= 2.0 and r > 0]
                    comp = list(sess.completed_rates)
                ref_list = peers or comp
                if ref_list:
                    sr = sorted(ref_list)
                    median = sr[len(sr) // 2] if len(sr) % 2 else 0.5 * (sr[len(sr) // 2 - 1] + sr[len(sr) // 2])
                    fastest = max(sr)
                    rel_slow = median >= CLEARLY_FAST_BPS and own_rate * 4 < median
                    abs_slow = own_rate < SLOW_SPEED_BPS and fastest >= CLEARLY_FAST_BPS
                    if rel_slow or abs_slow:
                        raise _SlowSegment(f"慢段 {own_rate / 1024:.0f}KB/s（对比 {median / 1024:.0f}KB/s）")
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _handle_seg_failure(sess: _Session, seg: dict, exc: Exception):
    if isinstance(exc, net_dl.DownloadCancelled):
        with sess.lock:
            if sess.stop_reason is None:
                sess.stop_reason = exc
        return
    if sess.cancel_requested():
        with sess.lock:
            if sess.stop_reason is None:
                sess.stop_reason = net_dl.DownloadCancelled("已取消下载")
        return
    if isinstance(exc, _RangeRejected):
        with sess.lock:
            sess.range_rejected = True
        return

    # 仅对网络/IO/慢段异常做有限重试恢复（其他未知异常也走有限重试，最终回退单流）
    with sess.lock:
        if sess.range_rejected or sess.stop_reason is not None:
            return
        seg["retries"] = seg.get("retries", 0) + 1
        if seg["retries"] > MAX_SEGMENT_RETRIES:
            sess.stop_reason = net_dl.DownloadError(f"分段重试耗尽：{exc}")
            return

        remaining = seg["end"] - seg["cur"] + 1
        if remaining <= 0:
            # 数据其实已写满（末尾报错），归还完成标记
            sess.q.put(seg)
            return

        do_split = (remaining >= SLOW_SPLIT_MIN_REMAINING and sess.segments_created < MAX_EXPANDED_SEGMENTS)
        if do_split:
            split_start = seg["cur"] + remaining // 2
            other = {
                "id": sess.next_seg_id, "base": split_start, "cur": split_start,
                "end": seg["end"], "retries": 0, "last_rate": 0.0,
            }
            sess.next_seg_id += 1
            seg["end"] = split_start - 1
            sess.pending_tasks += 1  # 多出一个分段任务
            sess.all_segments.append(other)

    # 抖动退避（0.25~1.0s）在锁外执行，避免阻塞其他 worker 的正常写盘
    time.sleep(random.uniform(0.25, 1.0))
    if sess.cancel_requested() or sess.stop_reason is not None or sess.range_rejected:
        return
    sess.q.put(seg)
    if do_split:
        sess.q.put(other)


def try_segmented(url: str, part_path, expected_size: int, max_bytes: int, timeout: float,
                  allowed_hosts, cancel_check=None, progress_cb=None) -> bool:
    """尝试对单个 URL 做分段下载到 `part_path`（预分配并精确写满全部字节）。

    - 成功返回 True（调用方继续做整文件 SHA1/SHA512 校验与原子提交）。
    - 不支持分段、被 Range 拒绝或分段失败返回 False（`.part` 可能被截断/预分配为任意字节数，
      调用方若回退单流顺序下载必须用 `"wb"` 从字节 0 覆盖写入）。
    - 外部取消抛 `net_dl.DownloadCancelled`。
    """
    if max_bytes and max_bytes < SMALL_FILE_THRESHOLD:
        return False

    total, seg_url = _probe_size_and_url(url, expected_size, max_bytes, timeout, allowed_hosts, cancel_check=cancel_check)
    if total is None:
        return False

    count = max(1, min(MAX_INITIAL_SEGMENTS, int(math.ceil(total / float(TARGET_SEGMENT_SIZE)))))
    if count < 2:
        # 只有 1 段时没有并发意义，直接走单流顺序下载
        return False

    part_path = str(part_path)
    sess = _Session(seg_url or url, part_path, total, timeout, allowed_hosts, cancel_check, progress_cb, fallback_url=url)
    sess.all_segments = []
    sess.next_seg_id = count + 1

    seg_size = int(math.ceil(total / float(count)))
    for i in range(count):
        s0 = i * seg_size
        if s0 >= total:
            break
        s1 = min(total - 1, s0 + seg_size - 1)
        sess.put_seg({"id": i, "base": s0, "cur": s0, "end": s1, "retries": 0, "last_rate": 0.0}, new_task=True)

    workers = max(1, min(count, MAX_WORKERS))
    try:
        with open(part_path, "wb") as fh:
            fh.truncate(total)
            fh.flush()
            sess.fh = fh
            ths = [threading.Thread(target=_worker_loop, args=(sess,), daemon=True, name=f"psl-rseg-{i}")
                   for i in range(workers)]
            for t in ths:
                t.start()
            # 等待全部任务完成或致命错误出现
            while True:
                with sess.lock:
                    done_all = (sess.pending_tasks == 0)
                    failed = (sess.stop_reason is not None or sess.range_rejected)
                if done_all or failed:
                    break
                if sess.cancel_requested():
                    with sess.lock:
                        sess.stop_reason = net_dl.DownloadCancelled("已取消下载")
                    break
                time.sleep(0.05)
            for t in ths:
                t.join(timeout=5.0)
            fh.flush()
            os.fsync(fh.fileno())

        if isinstance(sess.stop_reason, net_dl.DownloadCancelled) or sess.cancel_requested():
            raise net_dl.DownloadCancelled("已取消下载")
        if sess.range_rejected or sess.stop_reason is not None:
            return False
        with sess.lock:
            written = sum(s["cur"] - s["base"] for s in sess.all_segments)
            pending_left = sess.pending_tasks
        if written != total or pending_left != 0:
            return False
        sess.report_progress(force=True)
        return True
    except net_dl.DownloadCancelled:
        raise
    except Exception:
        return False
