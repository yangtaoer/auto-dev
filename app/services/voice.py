"""Qwen Audio 3.1. Only fixed public prompts may enter the shared cache."""
from __future__ import annotations

import base64
import hashlib
import json
import struct
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

import httpx

from ..config import env_secret, settings
from ..db import json_value, row, transaction, utc_now

MODEL = "qwen-audio-3.1-tts-flash"
ASR_MODEL = "qwen-audio-3.1-asr-flash"
ENDPOINT = "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer"
ASR_ENDPOINT = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
DEFAULT = "yuxiaoyun_v3.1"
VOICES = {
    "yuxiaoyun_v3.1": ("于小云", "明快亲切 · 女声"),
    "longanhuan_v3.1": ("龙安欢", "自然平和 · 女声"),
    "longanlingxin_v3.1": ("龙安灵心", "轻柔细腻 · 女声"),
    "xunanchuan_v3.1": ("许南川", "温暖从容 · 男声"),
    "longcheng_v3.1": ("龙橙", "沉稳磁性 · 男声"),
    "anmingyuan_v3.1": ("安明远", "清亮自然 · 男声"),
}
GREETINGS = (
    "转个圈，换个思路！", "猜猜我能转几圈？", "叶子要被我转飞啦！",
    "跟我一起摇摆吧！", "左一步，右一步～", "今天的节奏刚刚好！",
    "起飞，看看远处！", "跳一下，松松肩。", "我能碰到小飞船吗？",
    "嗨，今天也见面啦！", "等你来打招呼呢。", "击个掌，搭档！",
    "让我也瞧一瞧。", "你发现什么新点子啦？", "咦，是谁在叫我？",
)
PROMPTS = {
    "preview": "你好，我是小橙子。任务有进展时，我会提醒你。",
    **{f"greet-{i}": text for i, text in enumerate(GREETINGS)},
    "delivered": "任务已交付，请查收。",
    "waiting_merge": "有任务正在等待合并。",
    "waiting_input": "有任务需要补充信息。",
    "waiting_approval": "有任务需要确认。",
    "waiting_retry": "有任务需要处理。",
    "waiting_stage_recovery": "有任务需要处理。",
    "waiting_analysis_sync": "有任务需要处理。",
    "failed": "任务执行失败，请查看详情。",
    "rejected": "有任务已被驳回。",
    "batch": "有多项任务状态更新，请查看工作台。",
}

_LIMIT = 1_048_576
# Single uvicorn worker. Coalesce concurrent requests for a given fixed prompt.
_locks = {(v, text): threading.Lock() for v in VOICES for text in set(PROMPTS.values())}
_capacity = threading.BoundedSemaphore(3)
_retry_at: dict[tuple[str, str], float] = {}


class Unavailable(Exception):
    """Only messages intended for the end user may leave the service."""


def _key() -> str:
    try:
        return env_secret("DASHSCOPE_API_KEY").strip()
    except RuntimeError:
        return ""


def current() -> str:
    saved = row("SELECT value FROM platform_settings WHERE key='voice'")
    value = json_value(saved["value"], {}) if saved else {}
    name = value.get("voice") if isinstance(value, dict) else None
    return name if isinstance(name, str) and name in VOICES else DEFAULT


def describe(*, admin: bool = False) -> dict:
    name = current()
    result = {"model": MODEL, "asr_model": ASR_MODEL, "voice": name, "label": VOICES[name][0], "configured": bool(_key())}
    if admin:
        result["voices"] = [
            {"id": v, "label": label, "style": style} for v, (label, style) in VOICES.items()
        ]
    return result


def save(name: str, actor_id: int) -> None:
    # Validate a real sample before changing the platform default.
    audio("preview", name)
    value = json.dumps({"voice": name, "model": MODEL})
    now = utc_now()
    with transaction() as db:
        db.execute(
            """INSERT INTO platform_settings(key,value,updated_at) VALUES ('voice',?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
            (value, now),
        )
        db.execute(
            """INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at)
               VALUES (?,'voice.settings_updated','platform','voice',?,?)""",
            (actor_id, value, now),
        )


def _wav(data: bytes) -> bytes:
    # DashScope streams a WAV with placeholder RIFF and data lengths.
    if not 44 < len(data) <= _LIMIT or len(data) % 2 or data[:4] != b"RIFF":
        raise ValueError("bad length")
    if data[8:40] != b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 24000, 48000, 2, 16) + b"data":
        raise ValueError("unexpected audio format")
    return b"RIFF" + struct.pack("<I", len(data) - 8) + data[8:40] + struct.pack("<I", len(data) - 44) + data[44:]


def _synthesize(key: str, name: str, text: str) -> bytes:
    deadline = time.monotonic() + 16
    with httpx.stream(
        "POST", ENDPOINT, timeout=httpx.Timeout(9, connect=4), follow_redirects=False, trust_env=False,
        headers={"Authorization": f"Bearer {key}", "X-DashScope-SSE": "enable"},
        json={"model": MODEL, "input": {"voice": name, "text": text, "format": "wav", "sample_rate": 24000}},
    ) as response:
        if response.status_code in {401, 403}:
            raise Unavailable("千问语音鉴权失败，请管理员核对百炼密钥和模型权限。")
        if response.status_code == 429:
            raise Unavailable("千问语音请求过多，请稍后重试。")
        response.raise_for_status()
        chunks = bytearray()
        for line in response.iter_lines():
            if time.monotonic() > deadline or len(line) > 2 * _LIMIT:
                break
            if not line.startswith("data:"):
                continue
            event = json.loads(line[5:])
            if not isinstance(event, dict) or event.get("code"):
                break
            output = event["output"]
            part = (output.get("audio") or {}).get("data")
            if part:
                chunks.extend(base64.b64decode(part, validate=True))
            if len(chunks) > _LIMIT:
                break
            if output.get("finish_reason") == "stop":
                return _wav(bytes(chunks))
    raise ValueError("incomplete audio")


def audio(cue: str, name: str) -> bytes:
    if name not in VOICES or cue not in PROMPTS:
        raise ValueError("无效的音色或提示语")
    key = _key()
    if not key:
        raise Unavailable("语音服务尚未配置，请联系管理员。")
    text = PROMPTS[cue]
    pair = (name, text)
    digest = hashlib.sha256(f"{MODEL}\n{name}\n{text}".encode()).hexdigest()
    path = settings.data_dir / "voice" / f"{digest}.wav"
    with _locks[pair]:
        try:
            raw = path.read_bytes()
            if _wav(raw) == raw:
                return raw
        except (OSError, ValueError):
            pass
        if time.monotonic() < _retry_at.get(pair, 0) or not _capacity.acquire(blocking=False):
            raise Unavailable("语音服务繁忙，请稍后重试。")
        try:
            data = _synthesize(key, name, text)
        except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError, Unavailable) as exc:
            _retry_at[pair] = time.monotonic() + 10
            if isinstance(exc, Unavailable):
                raise
            raise Unavailable("千问语音暂时不可用，请稍后再试。") from None
        finally:
            _capacity.release()
        # A cache write failure must not discard a successful synthesis.
        try:
            path.parent.mkdir(exist_ok=True, parents=True)
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                sample = Path(tmp) / "sample.wav"
                sample.write_bytes(data)
                sample.replace(path)
        except OSError:
            pass
        return data


MAX_INPUT = 44 + 120 * 16000 * 2
_usage: dict[tuple[int, str], deque] = {}
_usage_lock = threading.Lock()


def _authorize(account: int, operation: str) -> str:
    key = _key()
    if not key:
        raise Unavailable("语音服务尚未配置，请联系管理员。")
    with _usage_lock:
        times = _usage.setdefault((account, operation), deque())
        now = time.monotonic()
        while times and times[0] < now - 60:
            times.popleft()
        if len(times) >= (12 if operation == "input" else 36):
            raise Unavailable("语音请求过于频繁，请稍后重试。")
        times.append(now)
    return key


def read_aloud(account: int, text: str) -> bytes:
    """Explicit playback of a short reply segment. Never store the text or audio."""
    key = _authorize(account, "read")
    if not _capacity.acquire(blocking=False):
        raise Unavailable("语音服务繁忙，请稍后重试。")
    try:
        return _synthesize(key, current(), text)
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
        raise Unavailable("朗读暂时不可用，请稍后重试。") from None
    finally:
        _capacity.release()


def transcribe(account: int, data: bytes) -> str:
    """Accept only the canonical PCM file produced by the two clients, never URLs."""
    n = len(data)
    if (not 16044 <= n <= MAX_INPUT or n % 2 or data[:4] != b"RIFF"
            or data[4:8] != struct.pack("<I", n - 8)
            or data[8:40] != b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16) + b"data"
            or data[40:44] != struct.pack("<I", n - 44)):
        raise ValueError("请录制 0.5 至 120 秒的单声道语音。")
    key = _authorize(account, "input")
    if not _capacity.acquire(blocking=False):
        raise Unavailable("语音服务繁忙，请稍后重试。")
    try:
        audio_data = "data:audio/wav;base64," + base64.b64encode(data).decode("ascii")
        response = httpx.post(
            ASR_ENDPOINT, timeout=httpx.Timeout(75, connect=5), follow_redirects=False, trust_env=False,
            headers={"Authorization": f"Bearer {key}", "X-DashScope-SSE": "disable"},
            json={
                "model": ASR_MODEL,
                "input": {"messages": [{"role": "user", "content": [
                    {"type": "input_audio", "input_audio": {"data": audio_data}},
                ]}]},
                "parameters": {"format": "wav", "sample_rate": "16000"},
            },
        )
        if response.status_code in {401, 403}:
            raise Unavailable("语音识别鉴权失败，请管理员核对百炼密钥和模型权限。")
        response.raise_for_status()
        output = response.json()["output"]
        text = output.get("text") or (output.get("sentence") or {}).get("text")
        if not isinstance(text, str) or not text.strip():
            raise Unavailable("没有识别到语音，请靠近麦克风后再试。")
        return text.strip()
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
        raise Unavailable("千问语音识别暂时不可用，请稍后重试。") from None
    finally:
        _capacity.release()
