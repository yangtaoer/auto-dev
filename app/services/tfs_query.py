"""Bounded recovery for read-only TFS pipeline requests (also used by the CLI)."""

from __future__ import annotations

from http.client import IncompleteRead
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit


RETRY_DELAYS = (3, 8, 15, 30, 60, 60, 60, 60)
RETRYABLE_STATUS = {401, 408, 429, 500, 502, 503, 504}


class TfsQueryInterrupted(RuntimeError):
    """A read could not be confirmed. It says nothing about build success."""

    def __init__(self, project, build_id, operation, status, retries):
        self.project = project
        self.build_id = build_id
        self.operation = operation
        self.status = status
        self.retries = retries
        target = f"Build #{build_id} " if build_id else ""
        reason = f"HTTP {status}" if status else "网络连接异常"
        advice = (
            "请检查执行器 TFS 凭据和权限"
            if status in (401, 403)
            else "请检查 TFS 服务和网络"
        )
        attempts = f"，已重试 {retries} 次" if retries else ""
        hint = "，先核对原构建，避免重复发版" if build_id else ""
        super().__init__(
            f"TFS {target}{operation}查询中断（{reason}{attempts}）。{advice}{hint}。"
        )


def read_with_retry(project, url, read, deadline=None):
    """Repeat only the supplied GET, never a workflow, enqueue or deploy action."""
    path = urlsplit(url).path
    match = re.search(r"/_apis/build/builds/(\d+)(?:/|$)", path, re.I)
    build_id = int(match[1]) if match else None
    if build_id:
        suffix = path[match.end() :].strip("/").lower()
        operation = (
            "产物" if suffix == "artifacts" else "校验记录" if suffix else "状态"
        )
    else:
        operation = "流水线信息"
    # Allow an existing build a longer recovery window than preflight reads.
    delays = RETRY_DELAYS if build_id else RETRY_DELAYS[:3]
    target = f"Build #{build_id} " if build_id else ""
    retries = 0
    status = None
    while True:
        remaining = deadline - time.monotonic() if deadline is not None else None
        if remaining is not None and remaining <= 0:
            if not retries:
                raise TimeoutError(f"TFS {target}{operation}查询超时")
            break
        try:
            data = read(min(30, remaining) if remaining is not None else 30)
        except HTTPError as error:
            status = error.code
            if status not in RETRYABLE_STATUS and status != 403:
                raise
            error.close()
            if status == 403:
                break
            retry_after = (error.headers or {}).get("Retry-After", "")
        except (URLError, TimeoutError, ConnectionError, IncompleteRead):
            status = None
            retry_after = ""
        else:
            if retries:
                print(
                    f"TFS 查询恢复 · {target}{operation}已取得，继续原流程",
                    file=sys.stderr,
                    flush=True,
                )
            return data
        if retries == len(delays):
            break
        delay = delays[retries]
        if retry_after.isdecimal():
            delay = max(delay, int(retry_after))
        if delay > 300 or (
            deadline is not None and time.monotonic() + delay >= deadline
        ):
            break
        retries += 1
        reason = f"HTTP {status}" if status else "网络连接异常"
        print(
            f"TFS 查询重试 · {target}{operation}读取遇到 {reason}，{delay} 秒后重试（{retries}/{len(delays)}）",
            file=sys.stderr,
            flush=True,
        )
        time.sleep(delay)
    raise TfsQueryInterrupted(project, build_id, operation, status, retries) from None
