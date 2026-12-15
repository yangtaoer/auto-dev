"""Keep development progress and model stream recovery independent."""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections import deque

import httpx

from .task_cancellation import TaskCancelled

logger = logging.getLogger("autodev.development")
RETRY_DELAYS = (5, 15, 30)


class CloudUnavailable(RuntimeError):
    """The runner exhausted its short HTTP retries on a transient error."""


class TurnDisconnected(RuntimeError):
    """Only a transport failure while opening/reading a model turn."""


def transient_connection(error: dict | Exception) -> bool:
    """Classify the original SDK payload, never a localized task summary."""
    if isinstance(error, (TaskCancelled, CloudUnavailable)):
        return False
    text = (json.dumps(error, ensure_ascii=False, default=str) if isinstance(error, dict) else str(error)).lower()
    if any(marker in text for marker in (
        "certificate verify failed", "certificate_verify_failed", "sslcertverificationerror",
        "unauthorized", "authentication", "forbidden", "invalid_api_key", "permission denied",
        "usagelimitexceeded", "usage_limit", "usage limit", "insufficient_quota",
        "credit_balance_exhausted", "spend_limit", "contextwindowexceeded",
        "requires a newer version", "cancelled", "canceled",
    )):
        return False
    status = re.search(r'(?:httpstatuscode|http_status_code|status|http)["\s:=]+([45]\d\d)\b', text.replace('\\"', '"'))
    if status:
        return int(status[1]) in {408, 502, 503, 504}
    if isinstance(error, (TimeoutError, ConnectionError, httpx.TimeoutException,
                          httpx.NetworkError, httpx.RemoteProtocolError)):
        return True
    # The cloud image has no Codex SDK installed. Keep this module usable there.
    return type(error).__name__ == "TransportClosedError" or any(marker in text for marker in (
        "httpconnectionfailed", "responsestreamdisconnected", "streamdisconnected",
        "stream disconnected", "stream closed before", "connection reset", "connection aborted",
        "connection refused", "connection failed", "connection closed", "broken pipe",
        "timed out", "timeout", "temporary failure in name resolution", "unexpected eof",
        "连接超时", "握手超时", "连接被重置", "响应流中断",
    ))


def retry_cloud(operation, *, wait=time.sleep):
    """Only for reads, checkpoints and events with stable delivery IDs."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            return operation()
        except CloudUnavailable:
            if attempt == len(RETRY_DELAYS):
                raise
            delay = RETRY_DELAYS[attempt]
            logger.warning("云端通信暂时中断，%s 秒后重试（%s/%s）", delay, attempt + 1, len(RETRY_DELAYS))
            if wait(delay):
                raise RuntimeError("执行器已停止，保留当前工作区") from None


class DevelopmentProgress:
    """Buffer unsent notifications in order without restarting an active turn."""

    def __init__(self, store, request_id, stop):
        self.store = store
        self.request_id = request_id
        self.stop = stop
        self.pending = deque(maxlen=128)
        self.next_attempt = 0.0
        self.failures = 0
        self.dropped = 0

    def __call__(self, kind: str, message: str, *, metadata=None):
        if len(self.pending) == self.pending.maxlen:
            self.dropped += 1
        self.pending.append((kind, message, metadata, uuid.uuid4().hex))
        if time.monotonic() < self.next_attempt:
            return
        try:
            self._flush()
        except CloudUnavailable:
            # Let the SDK keep reading events and recording tool receipts while offline.
            delay = RETRY_DELAYS[min(self.failures, len(RETRY_DELAYS) - 1)]
            self.next_attempt = time.monotonic() + delay
            self.failures += 1
            logger.warning("云端进度上报中断，保留当前会话并延迟补传 request_id=%s", self.request_id)

    def _flush(self):
        while self.pending:
            kind, message, metadata, event_id = self.pending[0]
            self.store.add_event(self.request_id, kind, message, metadata=metadata, event_id=event_id)
            self.pending.popleft()
        if self.failures:
            note = "云端连接已恢复，已补传暂存进度，原会话继续执行"
            if self.dropped:
                note += f"（较早的 {self.dropped} 条进度未保留）"
            self.failures = self.dropped = 0
            self.next_attempt = 0
            self.store.add_event(self.request_id, "devcore.progress_recovered", note)

    def finish(self):
        if self.pending and not self.stop.is_set():
            try:
                retry_cloud(self._flush, wait=self.stop.wait)
            except CloudUnavailable:
                # A progress event is not an execution checkpoint. The actual
                # result still has to be acknowledged before submission.
                logger.warning("进度补传仍未完成 request_id=%s count=%s", self.request_id, len(self.pending))
