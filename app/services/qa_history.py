"""Search readable user and assistant messages in local Codex rollouts."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from .codex_runner import CodexRunner


MAX_LINE = 2 * 1024 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS rollouts (
    path TEXT PRIMARY KEY, thread_id TEXT NOT NULL, title TEXT NOT NULL, cwd TEXT NOT NULL,
    offset INTEGER NOT NULL, line INTEGER NOT NULL, stamp TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS messages USING fts5(
    body, path UNINDEXED, line UNINDEXED, tokenize='trigram'
);
"""


def _object(line: bytes) -> dict:
    try:
        item = json.loads(line)
        return item if isinstance(item, dict) else {}
    except (UnicodeError, ValueError):
        return {}


def _messages(line: bytes) -> str:
    # Rollouts contain large tool results and reasoning records. The index
    # uses messages a person could read in that conversation.
    if b'"response_item"' not in line[:120] and b'"event_msg"' not in line[:120]:
        return ""
    if b'"message"' not in line[:380] and b'"agent_message"' not in line[:380] and b'"user_message"' not in line[:380]:
        return ""
    item = _object(line)
    payload = item.get("payload")
    if not isinstance(payload, dict):
        return ""
    if item.get("type") == "response_item" and payload.get("type") == "message":
        if payload.get("role") not in {"user", "assistant"}:
            return ""
        content = payload.get("content")
        if not isinstance(content, list):
            return ""
        return "\n".join(block["text"] for block in content if isinstance(block, dict)
                         and block.get("type") in {"input_text", "output_text"} and isinstance(block.get("text"), str))
    if item.get("type") == "event_msg" and payload.get("type") in {"user_message", "agent_message"}:
        message = payload.get("message")
        return message if isinstance(message, str) else ""
    return ""


def _chunks(text: str):
    for start in range(0, len(text), 1500):
        yield text[start:start + 1760]


def _rollouts(home: Path) -> list[Path]:
    return [path for folder in ("sessions", "archived_sessions")
            for path in (home / folder).rglob("*.jsonl") if path.is_file() and not path.is_symlink()]


def _read_titles(home: Path) -> dict[str, str]:
    titles: dict[str, str] = {}
    try:
        with (home / "session_index.jsonl").open("rb") as stream:
            for line in stream:
                row = _object(line)
                if isinstance(row.get("id"), str) and isinstance(row.get("thread_name"), str):
                    titles[row["id"]] = row["thread_name"][:180]
    except OSError:
        pass
    return titles


def _metadata(path: Path) -> tuple[str, str]:
    meta = _session_meta(path)
    return str(meta.get("id") or ""), str(meta.get("cwd") or "")


def _session_meta(path: Path) -> dict:
    try:
        with path.open("rb") as file:
            first = _object(file.readline(MAX_LINE))
    except OSError:
        return {}
    if first.get("type") != "session_meta" or not isinstance(first.get("payload"), dict):
        return {}
    return first["payload"]


class CodexHistory:
    def __init__(self, home: Path, index: Path) -> None:
        self.home = home
        self.index = index
        self.remaining = False

    def _connect(self):
        self.index.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.index, timeout=8)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        return conn

    def _scan(self, conn, path: Path, titles: dict[str, str], deadline: float) -> None:
        stat = path.stat()
        key = str(path)
        previous = conn.execute("SELECT * FROM rollouts WHERE path=?", (key,)).fetchone()
        uid, cwd = (previous["thread_id"], previous["cwd"]) if previous else _metadata(path)
        title = CodexRunner._reply_text(titles.get(uid, path.stem), 180)
        offset = previous["offset"] if previous else 0
        line_number = previous["line"] if previous else 0
        stamp = str(stat.st_ino)
        if stat.st_size < offset or (previous and previous["stamp"] != stamp):
            conn.execute("DELETE FROM messages WHERE path=?", (key,))
            offset = line_number = 0
            uid, cwd = _metadata(path)
            title = CodexRunner._reply_text(titles.get(uid, path.stem), 180)
        if stat.st_size > offset:
            with path.open("rb") as file:
                file.seek(offset)
                last_text = ""
                while file.tell() < stat.st_size and time.monotonic() < deadline:
                    line = file.readline(MAX_LINE + 1)
                    if not line:
                        break
                    if len(line) > MAX_LINE:
                        while line and not line.endswith(b"\n"):
                            line = file.readline(MAX_LINE + 1)
                    elif not line.endswith(b"\n"):
                        break  # An active thread may still be writing this row.
                    else:
                        text = _messages(line).strip()
                        if text and text != last_text:
                            last_text = text
                            cleaned = CodexRunner._reply_text(text, 48_000)
                            conn.executemany("INSERT INTO messages(body,path,line) VALUES(?,?,?)",
                                             ((chunk, key, line_number + 1) for chunk in _chunks(cleaned)))
                    offset = file.tell()
                    line_number += 1
        self.remaining |= stat.st_size > offset
        conn.execute(
            """INSERT INTO rollouts VALUES(?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
               thread_id=excluded.thread_id,title=excluded.title,cwd=excluded.cwd,
               offset=excluded.offset,line=excluded.line,stamp=excluded.stamp""",
            (key, uid, title, cwd, offset, line_number, stamp),
        )

    def workspaces(self) -> list[Path]:
        paths = []
        for meta in map(_session_meta, _rollouts(self.home)):
            roots = meta.get("runtime_workspace_roots") or []
            if not isinstance(roots, list):
                roots = []
            paths.extend(Path(root) for root in [meta.get("cwd"), *roots] if isinstance(root, str) and root)
        return list(dict.fromkeys(paths))

    def search(self, terms: list[str], *, limit: int, seconds: float = 20) -> list[dict]:
        paths = _rollouts(self.home)
        titles = _read_titles(self.home)
        deadline = time.monotonic() + seconds
        self.remaining = False
        # Include archive history and retain file offsets if a refresh spans
        # several searches. Match named threads first on a cold index.
        def named(path):
            title = titles.get(_metadata(path)[0], "").casefold()
            return any(term in title for term in terms)

        paths.sort(key=named, reverse=True)
        with closing(self._connect()) as conn:
            known = {str(path) for path in paths}
            for row in conn.execute("SELECT path FROM rollouts").fetchall():
                if row["path"] not in known:
                    conn.execute("DELETE FROM messages WHERE path=?", (row["path"],))
                    conn.execute("DELETE FROM rollouts WHERE path=?", (row["path"],))
            conn.commit()
            for path in paths:
                if time.monotonic() >= deadline:
                    self.remaining = True
                    break
                try:
                    with conn:
                        self._scan(conn, path, titles, deadline)
                except OSError:
                    continue

            query = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms if len(term) >= 3)
            rows = []
            if query:
                rows = conn.execute(
                    """SELECT r.title,r.thread_id,m.line,m.body FROM messages m JOIN rollouts r ON r.path=m.path
                       WHERE messages MATCH ? ORDER BY bm25(messages) LIMIT 120""", (query,),
                ).fetchall()
            for term in terms[:8]:
                rows.extend(conn.execute(
                    """SELECT r.title,r.thread_id,m.line,m.body FROM rollouts r JOIN messages m ON m.path=r.path
                       WHERE instr(lower(r.title),?)>0 OR (?=1 AND instr(lower(m.body),?)>0)
                       ORDER BY m.line DESC LIMIT 20""", (term, int(len(term) < 3), term),
                ))
            hits = sorted(rows, key=lambda row: (
                sum(term in row["title"].casefold() for term in terms),
                sum(term in row["body"].casefold() for term in terms),
            ), reverse=True)
            unique: dict[tuple, dict] = {}
            for row in hits:
                key = row["thread_id"] or row["title"], row["line"]
                unique.setdefault(key, {
                    "kind": "codex", "title": row["title"],
                    "locator": f"会话记录第 {row['line']} 行", "body": row["body"],
                })
            return list(unique.values())[:limit]
