"""Readable, bounded summaries; full build diagnostics stay on the runner."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from ..config import settings


class CommandFailure(RuntimeError):
    def __init__(self, message: str, output: str) -> None:
        super().__init__(message)
        self.output = output


def clean_log(value: str) -> str:
    value = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", str(value))
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value)
    return value.replace("\r\n", "\n").strip()


def bounded_log(value: str, limit: int = 2000) -> str:
    text = clean_log(value)
    if len(text) <= limit:
        return text
    marker = "\n…（省略中间日志）…\n"
    head = min(300, limit // 3)
    return text[:head] + marker + text[-(limit - head - len(marker)):]


_CREDENTIAL = re.compile(
    r'''(?ix)(\b(?:authorization|passw(?:or)?d|token|secret|(?:api[-_]?key)|sonar\.login|sonar\.token|
             [a-z_]+_(?:password|token|secret|pat))\b\s*["']?\s*[:=]\s*
             (?:Basic\s+|Bearer\s+)?)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;\]}]+)'''
)


def progress_text(value: str, limit: int = 440) -> str:
    text = clean_log(value)
    text = re.sub(r"(https?://)[^/\s@]+@", r"\1", text, flags=re.I)
    text = re.sub(r"(https?://[^\s?<>\"']+)\?[^\s<>\"']+", r"\1", text, flags=re.I)
    text = _CREDENTIAL.sub(r"\1[已隐藏]", text)
    for name in ("tfs_pat", "tfs_reviewer_pat", "tfs_tianfu_reviewer_pat", "tfs_chongqing_reviewer_pat", "runner_token",
                 "smtp_password", "aliyun_access_key_secret"):
        secret = getattr(settings, name, "")
        if isinstance(secret, str) and len(secret) >= 8:
            text = text.replace(secret, "[已隐藏]")
    return bounded_log(text, limit)


def _tail_lines(stream, *, finished: bool = False) -> list[str]:
    # Bound the portion used for the live preview even when a subprocess is noisy.
    end = stream.seek(0, os.SEEK_END)
    last = getattr(stream, "_autodev_offset", 0)
    if end <= last:
        return []
    start = max(last, end - 8192)
    stream.seek(start)
    data = stream.read(end - start)
    complete = len(data) if finished else data.rfind(b"\n") + 1
    stream._autodev_offset = start + complete
    return decode_output(data[:complete]).splitlines()


def capture_progress(
    command, *, env: dict[str, str], timeout: float, on_output, cwd: Path | None = None,
    shell: bool = False, cancel_check=None, stderr_only: bool = False,
) -> subprocess.CompletedProcess:
    """Forward complete lines while preserving a finished subprocess receipt."""
    with tempfile.TemporaryDirectory(prefix="autodev-command-") as directory:
        paths = [Path(directory) / name for name in ("stdout", "stderr")]
        with paths[0].open("wb") as stdout, paths[1].open("wb") as stderr, subprocess.Popen(
            command, cwd=cwd, shell=shell, env=env, stdout=stdout, stderr=stderr,
            start_new_session=os.name != "nt",
            creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0,
        ) as process, paths[0].open("rb") as out_view, paths[1].open("rb") as err_view:
            readers = [err_view] if stderr_only else [out_view, err_view]
            deadline = time.monotonic() + timeout
            try:
                while True:
                    if cancel_check:
                        cancel_check()
                    finished = process.poll() is not None
                    for reader in readers:
                        for line in _tail_lines(reader, finished=finished):
                            on_output(progress_text(line))
                    if finished:
                        break
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        pass
            except BaseException:
                if process.poll() is None:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
                    else:
                        os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        if os.name == "nt":
                            process.kill()
                        else:
                            os.killpg(process.pid, signal.SIGKILL)
                raise
        return subprocess.CompletedProcess(command, process.returncode, *(path.read_bytes() for path in paths))


def decode_output(value: bytes | str | None) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        return value
    # Java on Chinese Windows emits the ANSI code page; PowerShell emits UTF-8.
    # Decode each line independently so one stream can contain both encodings.
    fallback = "utf-8"
    if os.name == "nt":
        import ctypes
        fallback = f"cp{ctypes.windll.kernel32.GetACP()}"
    lines = []
    for line in value.splitlines(keepends=True):
        try:
            lines.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            lines.append(line.decode(fallback, errors="replace"))
    return "".join(lines)


def command_failure(code: int, stdout: bytes | str, stderr: bytes | str, request_id: str = "") -> CommandFailure:
    output = clean_log(decode_output(stdout) + "\n" + decode_output(stderr))
    key = re.sub(r"[^a-zA-Z0-9_-]", "_", request_id)[:80] or "unassigned"
    folder = settings.data_dir / "build-logs" / key
    log_path = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        log_path = folder / f"{uuid.uuid4().hex}.log"
        log_path.write_text(output, encoding="utf-8")
    except OSError:
        # Logging must never hide the actual build failure.
        pass
    tail = output[-1100:]
    message = f"本地构建命令失败（退出码 {code}）。\n{tail}"
    if log_path:
        message += f"\n完整构建日志：{log_path}"
    return CommandFailure(bounded_log(message, 1800), output)
