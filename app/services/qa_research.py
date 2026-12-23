"""Local MCP tools for AutoDev answers, scoped to the current runner job."""

from __future__ import annotations

import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import sys
import threading
import time

from app.config import settings
from .codex_runner import CodexRunner
from .dm7_plugin import discover_dm7_plugin
from .project_qa_evidence import LOCAL_KINDS
from .qa_files import project_roots, read_file, search_files, search_terms, skill_roots, workspace_roots
from .qa_history import CodexHistory
from .process_env import sanitized_process_env


SOURCE_LIMIT = 24
CALL_LIMIT = 8
PRIVATE_KEY = re.compile(r"(?i)(?:password|passwd|pwd|private.?key|credential|jdbc.?url|access.?token|api.?key|secret)")


def prepare(directory: Path, job: dict) -> Path:
    sources = job["sources"]
    previous = [s for s in sources if s["kind"] in LOCAL_KINDS]
    context = directory / "research.json"
    context.write_text(json.dumps({"number": len(sources), "used": len(previous),
                                   "deadline": job.get("research_deadline"), "projects": job["projects"]}),
                       encoding="utf-8")
    if previous:
        with (directory / "research-sources.jsonl").open("w", encoding="utf-8") as stream:
            for source in previous:
                stream.write(json.dumps(source, ensure_ascii=False) + "\n")
    return context


def options(context: Path) -> tuple[str, ...]:
    code = f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parents[2])!r}); from app.services.qa_research import main; main()"
    return (
        "mcp_servers.autodev_research.command=" + json.dumps(sys.executable, ensure_ascii=False),
        "mcp_servers.autodev_research.args=" + json.dumps(["-X", "utf8", "-u", "-c", code, str(context)], ensure_ascii=False),
        "mcp_servers.autodev_research.startup_timeout_sec=12",
        "mcp_servers.autodev_research.tool_timeout_sec=85",
        'mcp_servers.autodev_research.default_tools_approval_mode="approve"',
    )


def recorded(directory: Path) -> list[dict]:
    path = directory / "research-sources.jsonl"
    try:
        with path.open(encoding="utf-8") as stream:
            lines = stream.readlines()
    except OSError:
        return []
    result = []
    for line in lines:
        try:
            source = json.loads(line)
        except ValueError:
            continue
        if isinstance(source, dict) and source.get("kind") in LOCAL_KINDS:
            result.append(source)
    return result[:SOURCE_LIMIT]


def _scrub(value):
    if isinstance(value, dict):
        clean = {key: "[已隐藏]" if PRIVATE_KEY.search(key) else _scrub(item) for key, item in value.items()}
        columns, rows = value.get("columns"), value.get("rows")
        if isinstance(columns, list) and isinstance(rows, list):
            names = [str(column.get("label") or column.get("name") or "") if isinstance(column, dict)
                     else str(column) for column in columns]
            restricted = {index for index, name in enumerate(names) if PRIVATE_KEY.search(name)}
            if restricted:
                clean["rows"] = [
                    ["[已隐藏]" if index in restricted else _scrub(cell) for index, cell in enumerate(row)]
                    if isinstance(row, list) else _scrub(row) for row in rows
                ]
        return clean
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


class Dm7Read:
    """Forward three read-only calls to the installed DM7 skill's stdio server."""

    def __init__(self) -> None:
        self.process = None
        self.responses: Queue = Queue()
        self.sequence = 0

    def _listen(self, stream):
        try:
            for line in stream:
                try:
                    self.responses.put(json.loads(line))
                except ValueError:
                    continue
        finally:
            self.responses.put(None)

    def _send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def _exchange(self, method: str, params: dict, timeout: int) -> dict:
        self.sequence += 1
        identifier = self.sequence
        self._send({"id": identifier, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                response = self.responses.get(timeout=max(0.1, deadline - time.monotonic()))
            except Empty:
                break
            if response is None:
                raise RuntimeError("DM7 数据库技能连接已结束。")
            if isinstance(response, dict) and response.get("id") == identifier:
                if "error" in response:
                    raise RuntimeError("DM7 数据库技能请求未完成。")
                return response["result"]
        raise RuntimeError("DM7 数据库技能响应超时。")

    def _start(self) -> None:
        capability = discover_dm7_plugin()
        if not capability.available:
            raise RuntimeError("本机执行器尚未找到可用的 DM7 数据库技能。")
        self.process = subprocess.Popen(
            capability.launch_command, env=sanitized_process_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        threading.Thread(target=self._listen, args=(self.process.stdout,), daemon=True).start()
        self._exchange("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                     "clientInfo": {"name": "autodev-research", "version": "1"}}, 22)
        self._send({"method": "notifications/initialized"})

    def close(self) -> None:
        if self.process:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.terminate()
            self.process.stdout.close()
            self.process = None

    def call(self, name: str, supplied: dict) -> str:
        if name not in {"dm7_list_connections", "dm7_describe_schema", "dm7_query"}:
            raise ValueError("请选择数据库查询或结构查看操作。")
        args = {key: value for key, value in supplied.items()
                if key in {"connectionId", "schemaPattern", "objectPattern"} and isinstance(value, str)}
        if name == "dm7_list_connections":
            args = {}
        elif name == "dm7_describe_schema":
            args["limit"] = 20
        else:
            sql = supplied.get("sql")
            if not isinstance(sql, str) or not 1 <= len(sql.strip()) <= 6000:
                raise ValueError("请提供一条有效的只读 SQL。")
            args.update(sql=sql, maxRows=80, maxBytes=28000, timeoutSeconds=20)
        if self.process is None:
            self._start()
        result = self._exchange("tools/call", {"name": name, "arguments": args}, 34)
        if result.get("isError"):
            message = " ".join(str(item.get("text", "")) for item in result.get("content", []))
            raise RuntimeError(CodexRunner._reply_text(message, 350) or "数据库查询未完成。")
        if "structuredContent" in result:
            return CodexRunner._reply_text(json.dumps(_scrub(result["structuredContent"]), ensure_ascii=False), 12_000)
        texts = []
        for item in result.get("content", []):
            if item.get("type") != "text":
                continue
            raw = item.get("text", "")
            try:
                raw = json.dumps(_scrub(json.loads(raw)), ensure_ascii=False)
            except ValueError:
                pass
            texts.append(raw)
        return CodexRunner._reply_text("\n".join(texts), 12_000)


def _tool(name, description, fields, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": fields, "required": list(required), "additionalProperties": False}}


STRING = {"type": "string"}
TOOLS = [
    _tool("search_local", "检索本机活动及归档 Codex 会话、工作区代码、文档或已安装技能。query 填用空格分隔的具体关键词。",
          {"query": STRING, "kind": {"type": "string", "enum": ["all", "codex", "files", "skills"]}}, ("query",)),
    _tool("read_local_file", "读取检索命中的本地代码或文档。使用返回的文件绝对路径，不含尾部行号注释。",
          {"path": STRING, "start": {"type": "integer", "minimum": 1}}, ("path",)),
    _tool("dm7_list_connections", "列出本机已配置的达梦只读查询连接摘要及默认连接。", {}),
    _tool("dm7_describe_schema", "查看达梦 schema、表、视图及字段，省略 connectionId 使用默认连接。",
          {"connectionId": STRING, "schemaPattern": STRING, "objectPattern": STRING}),
    _tool("dm7_query", "在已配置的达梦连接执行单条只读查询。省略 connectionId 使用默认连接。",
          {"connectionId": STRING, "sql": STRING}, ("sql",)),
]


class Research:
    def __init__(self, context: Path, *, home: Path | None = None, index: Path | None = None) -> None:
        self.directory = context.parent
        state = json.loads(context.read_text(encoding="utf-8"))
        self.number = state["number"]
        self.used = state.get("used", 0)
        self.deadline = state.get("deadline")
        self.closed = threading.Event()
        self.calls = 0
        self.seen = set()
        self.home = home or Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
        self.history = CodexHistory(self.home, index or settings.data_dir / "qa-local" / "codex-history.sqlite")
        self.database = Dm7Read()
        self.files = None
        self.projects = state.get("projects", [])
        self.skills = skill_roots(self.home)

    def _files(self):
        if self.files is None:
            self.files = workspace_roots(self.home, self.history.workspaces())
        return self.files

    def _record(self, candidates: list[dict]) -> list[dict]:
        if self.expired:
            return []
        result = []
        for source in candidates[:SOURCE_LIMIT - self.used]:
            self.number += 1
            self.used += 1
            result.append({
                "number": self.number, "kind": source["kind"], "title": source["title"][:240],
                "locator": source.get("locator", "")[:520], "body": source["body"][:12_000],
            })
        if result:
            with (self.directory / "research-sources.jsonl").open("a", encoding="utf-8") as stream:
                for source in result:
                    # Persist the cited excerpt on the account-owned cloud turn;
                    # the fuller tool result is available to the local thread.
                    stream.write(json.dumps({**source, "body": source["body"][:3200]}, ensure_ascii=False) + "\n")
        return result

    @property
    def expired(self):
        return self.closed.is_set() or (self.deadline is not None and time.monotonic() >= self.deadline)

    @property
    def exhausted(self):
        return self.used >= SOURCE_LIMIT or self.calls >= CALL_LIMIT or self.expired

    def call(self, name: str, args: dict):
        if self.exhausted:
            return {"info": "检索已结束，请立即用已有资料回答。"}
        self.calls += 1
        if not isinstance(args, dict):
            raise ValueError("工具参数需要是对象。")
        signature = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if signature in self.seen:
            return {"duplicate": True, "info": "本轮已执行相同查询，请复用先前的结果。"}
        self.seen.add(signature)
        if name == "search_local":
            terms = search_terms(str(args.get("query", ""))[:400])
            kind = args.get("kind", "all")
            if not terms or kind not in {"all", "codex", "files", "skills"}:
                raise ValueError("请输入具体关键词，并选择有效的资料类型。")
            sources, indexing = [], False
            if kind in {"all", "codex"}:
                sources.extend(self.history.search(terms, limit=2 if kind == "all" else 4, seconds=6))
                indexing = self.history.remaining
            if kind in {"all", "files"} and not self.expired:
                limit = 2 if kind == "all" else 4
                matches = search_files(terms, project_roots(self.projects), limit=limit)
                if not matches and not self.expired:
                    matches = search_files(terms, self._files(), limit=limit)
                sources.extend(matches)
            if kind in {"all", "skills"} and not self.expired:
                sources.extend(search_files(terms, self.skills, limit=1 if kind == "all" else 4, skill=True))
            return {
                "sources": self._record(sources),
                "info": "仍有历史记录在增量索引，可缩小关键词继续搜索。" if indexing else "",
            }
        if name == "read_local_file":
            source = read_file(str(args.get("path", "")), self._files(), self.skills,
                               start=max(1, int(args.get("start", 1))))
            return {"sources": self._record([source])}
        if name in {"dm7_list_connections", "dm7_describe_schema", "dm7_query"}:
            response = self.database.call(name, args)
            label = {"dm7_list_connections": "DM7 连接摘要", "dm7_describe_schema": "DM7 结构查询",
                     "dm7_query": "DM7 数据查询"}[name]
            connection = str(args.get("connectionId") or "默认连接")
            return {"sources": self._record([{
                "kind": "database", "title": label, "locator": CodexRunner._reply_text(connection, 130), "body": response,
            }])}
        raise ValueError("该操作不属于问答工具。")


def main() -> None:
    research = Research(Path(sys.argv[1]))
    try:
        for raw in sys.stdin:
            message = json.loads(raw)
            if "id" not in message:
                continue
            method = message.get("method")
            response = {"jsonrpc": "2.0", "id": message["id"]}
            if method == "initialize":
                response["result"] = {
                    "protocolVersion": message.get("params", {}).get("protocolVersion", "2024-11-05"),
                    "capabilities": {"tools": {}}, "serverInfo": {"name": "autodev-research", "version": "1"},
                }
            elif method == "tools/list":
                response["result"] = {"tools": TOOLS}
            elif method == "tools/call":
                params = message.get("params") or {}
                try:
                    result = research.call(params.get("name"), params.get("arguments") or {})
                    response["result"] = {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
                except (OSError, ValueError, RuntimeError, TypeError) as exc:
                    error = CodexRunner._reply_text(str(exc), 380) or "资料暂时无法读取。"
                    response["result"] = {"isError": True, "content": [{"type": "text", "text": error}]}
            else:
                response["error"] = {"code": -32601, "message": "Method not found"}
            print(json.dumps(response, ensure_ascii=False), flush=True)
    finally:
        research.database.close()
