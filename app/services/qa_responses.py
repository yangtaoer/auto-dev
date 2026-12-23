"""Project Q&A over the runner's OpenAI Responses connection."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait
import json
import os
import sqlite3
import time

from . import intake_brain, intake_openai, qa_research
from .codex_runner import CodexRunner
from .task_cancellation import TaskCancelled


TOOLS = [
    {"type": "function", "function": {
        "name": tool["name"], "description": tool["description"],
        "parameters": tool["inputSchema"], "strict": False,
    }}
    for tool in qa_research.TOOLS
]
FINAL = (
    "检索阶段已经结束。现在直接回答原问题，先给出结论和最有用的建议。"
    "证据不足时说明能确定的部分和还缺什么，不要把可能性写成已发生的事实。"
)


def connection():
    # Sharing the existing OpenAI connection never opts a conversation into
    # another provider configured for story drafting.
    if (os.getenv("AUTODEV_QA_USE_API", "true").strip().lower() in {"0", "false", "off", "no"}
            or os.getenv("AUTODEV_INTAKE_PROVIDER", "").lower() != "openai"):
        return None
    try:
        provider, url, model, key = intake_brain.configuration()
    except (OSError, ValueError, intake_brain.IntakeError):
        return None
    return (url, model, key) if provider == "openai" and key else None


class EndResearch(Exception):
    """Switch to synthesis without discarding the preceding tool outputs."""


def _lookup(pool, research, fn, cancelled):
    """A slow file scan or read-only database call must not consume the answer window."""
    try:
        args = json.loads(fn["arguments"])
        pending = pool.submit(research.call, fn["name"], args)
        while not pending.done():
            if cancelled():
                raise TaskCancelled("回复已停止。")
            left = research.deadline - time.monotonic()
            if left <= 0:
                return {"info": "检索时间已到，请用已有资料作答。"}
            wait([pending], timeout=min(0.5, left))
        return pending.result()
    except TaskCancelled:
        raise
    except (OSError, TypeError, ValueError, RuntimeError, OverflowError, sqlite3.Error):
        return {"info": "该查询未能完成，请根据已有资料回答，或换一个更具体的查询。"}


def answer(config, job, cwd, images, *, instructions, prompt, progress, cancelled):
    content = [{"type": "text", "text": prompt}, *(intake_brain.image_part(p.read_bytes()) for p in images)]
    messages = [{"role": "system", "content": instructions}, {"role": "user", "content": content}]
    research = None
    tool_deadline = job["research_deadline"]
    if job.get("local_knowledge"):
        research = qa_research.Research(qa_research.prepare(cwd, job))
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qa-lookup")

    def check():
        if cancelled():
            raise TaskCancelled("回复已停止。")
        if tools and not writing and time.monotonic() >= tool_deadline:
            raise EndResearch

    def stream(text):
        nonlocal writing
        writing = True
        progress("正在回答", CodexRunner._reply_text(text, 32_000))

    try:
        finish = not research
        for index in range(qa_research.CALL_LIMIT + 1):
            writing = False
            tools = None if (finish or index == qa_research.CALL_LIMIT or research.exhausted) else TOOLS
            if not tools and research:
                messages.append({"role": "system", "content": FINAL})
                progress("正在整理结论")
            remaining = (tool_deadline if tools else job["deadline"]) - time.monotonic()
            try:
                check()
                result = intake_openai.respond(
                    *config, messages, tools, progress, on_text=stream, check=check,
                    timeout=max(1, min(45 if tools else 75, remaining)),
                )
                check()
            except EndResearch:
                finish = True
                continue
            if not result.get("tool_calls"):
                reply = CodexRunner._reply_text(result["content"], 32_000)
                if not reply:
                    raise intake_brain.IntakeError("回答为空")
                return reply

            # The transport permits one call per response and checks the name
            # against the offered tools. Never execute arbitrary plugin names.
            call = result["tool_calls"][0]
            fn = call["function"]
            name = fn["name"]
            label = "正在查询本机数据库" if name.startswith("dm7_") else "正在检索本机资料"
            progress(label, queries=index + 1)
            if cancelled():
                raise TaskCancelled("回复已停止。")
            data = _lookup(pool, research, fn, cancelled)
            if data.get("duplicate"):
                finish = True
            messages.extend([result, {
                "role": "tool", "tool_call_id": call["id"],
                "content": json.dumps(data, ensure_ascii=False),
            }])
            if data.get("sources"):
                progress("正在分析资料", checkpoint=True)
        raise intake_brain.IntakeError("未收到完整回答")
    finally:
        if research:
            # Close on the same serial worker, after any in-flight read exits.
            research.closed.set()
            pool.submit(research.database.close)
            pool.shutdown(wait=False)
