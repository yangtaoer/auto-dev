"""Stateless OpenAI Responses transport for intake and project Q&A."""

from __future__ import annotations

from functools import lru_cache
import json
import os
import re
import time
from urllib.parse import urlsplit

import httpx

from .intake import public_text
from .intake_brain import IntakeError


@lru_cache(maxsize=2)
def client(proxy: str):
    if proxy:
        parsed = urlsplit(proxy)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise IntakeError("OpenAI 代理须为本机回环地址")
    return httpx.Client(
        proxy=proxy or None,
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(90, connect=12),
    )


def request_body(model, messages, tools, deep):
    inputs = []
    instructions = []
    for msg in messages:
        if msg["role"] == "system":
            instructions.append(msg["content"])
        elif msg["role"] == "assistant":
            # Replay the complete set of response items, including any encrypted
            # reasoning required for stateless continuation. Never log or persist it.
            inputs.extend(msg["_response_items"])
        elif msg["role"] == "tool":
            inputs.append(
                {
                    "type": "function_call_output",
                    "call_id": msg["tool_call_id"],
                    "output": msg["content"],
                }
            )
        elif msg["role"] == "user":
            content = msg["content"]
            if isinstance(content, list):
                content = [
                    {"type": "input_text", "text": part["text"]}
                    if part["type"] == "text"
                    else {"type": "input_image", "image_url": part["image_url"]["url"]}
                    for part in content
                ]
            inputs.append({"role": "user", "content": content})
    body = {
        "model": model,
        "stream": True,
        "store": False,
        "instructions": "\n".join(instructions),
        "input": inputs,
        "max_output_tokens": 5500 if deep else 3600,
        "reasoning": {
            "effort": "high" if deep else os.getenv("AUTODEV_INTAKE_EFFORT", "low")
        },
    }
    if tools:
        body["tools"] = [{"type": "function", **t["function"]} for t in tools]
        body["parallel_tool_calls"] = False
    return body


def respond(url, model, key, messages, tools, progress, deep=False, *,
            on_text=None, check=None, timeout=None):
    body = request_body(model, messages, tools, deep)
    if on_text is not None:
        # Q&A returns Markdown. Keep tool continuations in memory only.
        body["max_output_tokens"] = 6000
        if tools:
            body["include"] = ["reasoning.encrypted_content"]
    text = ""
    last_sent = 0.0
    output = None
    commentary = set()
    try:
        session = client(os.getenv("AUTODEV_INTAKE_OPENAI_PROXY", "").strip())
        options = {"timeout": httpx.Timeout(timeout, connect=min(12, timeout))} if timeout else {}
        with session.stream(
            "POST", url, json=body, headers={"Authorization": "Bearer " + key}, **options
        ) as res:
            if res.status_code != 200:
                raise IntakeError(
                    {
                        401: "OpenAI 密钥无效，请检查执行器设置",
                        403: "OpenAI 拒绝访问，请检查模型和项目权限",
                        404: "当前项目无法访问所选 OpenAI 模型",
                        429: "OpenAI 额度或频率受限，请稍后重试",
                    }.get(
                        res.status_code,
                        f"OpenAI 请求未成功（HTTP {res.status_code}），请核对设置",
                    )
                )
            for line in res.iter_lines():
                if check:
                    check()
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    break
                packet = json.loads(raw)
                kind = packet.get("type")
                if kind == "response.output_item.added" and packet["item"].get("phase") == "commentary":
                    commentary.add(packet["item"]["id"])
                elif kind == "response.output_text.delta" and packet.get("item_id") not in commentary:
                    text += packet.get("delta", "")
                    if len(text) > 60000:
                        raise IntakeError("需求篇幅过长，请按业务模块拆分")
                    if time.monotonic() - last_sent > (0.45 if on_text is not None else 0.16):
                        if on_text is not None:
                            on_text(text)
                            last_sent = time.monotonic()
                            continue
                        match = re.search(r'"reply"\s*:\s*"([^"\\]{2,220})', text)
                        if match:
                            progress("正在整理需求与验收", public_text(match[1], 220))
                            last_sent = time.monotonic()
                elif kind == "response.completed":
                    response = packet["response"]
                    if response.get("status") == "completed":
                        output = response["output"]
                    break
                elif kind in {
                    "error",
                    "response.failed",
                    "response.incomplete",
                    "response.refusal.done",
                }:
                    raise IntakeError("OpenAI 未完成回答，请检查输入或稍后重试")
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise IntakeError("OpenAI 连接或响应异常，已保留原草稿，请稍后重试") from exc
    if not output:
        raise IntakeError("未收到完整的 OpenAI 回答，请稍后重试")
    calls = [item for item in output if item["type"] == "function_call"]
    if calls:
        permitted = {t["function"]["name"] for t in tools or []}
        if (
            len(calls) != 1
            or calls[0].get("name") not in permitted
            or not calls[0].get("call_id")
        ):
            raise IntakeError("模型请求的补查超出本轮范围，请缩小需求范围")
        call = calls[0]
        return {
            "role": "assistant",
            "content": "",
            "_response_items": output,
            "tool_calls": [
                {
                    "id": call["call_id"],
                    "type": "function",
                    "function": {"name": call["name"], "arguments": call["arguments"]},
                }
            ],
        }
    answer = "".join(
        p["text"]
        for item in output
        if item["type"] == "message" and item.get("phase") != "commentary"
        for p in item.get("content", [])
        if p.get("type") == "output_text"
    )
    if not answer or len(answer) > 60000:
        raise IntakeError("未收到有效的需求草稿，请检查输入后重试")
    return {"role": "assistant", "content": answer}
