"""Build answer context from records the requesting account can already read."""

from __future__ import annotations

import html
import re
from urllib.parse import quote, urlsplit

from app.db import json_value
from app.domain import status_label, visible_delivery_artifacts


CITATION = re.compile(r"\[(\d{1,2})\]")
LOCAL_KINDS = {"codex", "file", "skill", "database"}
WORK_ITEM = re.compile(r"(?:#\s*|TFS\s*)?(?<!\d)(\d{4,9})(?!\d)", re.I)


def may_use_local(actor: dict) -> bool:
    return actor["role"] == "admin" or bool(actor.get("qa_local_access"))


def _visible(actor: dict) -> tuple[str, tuple]:
    if actor["role"] == "admin":
        return "1=1", ()
    return "(r.requester_id=? OR r.acceptance_owner_id=?)", (actor["id"], actor["id"])


def _text(value, limit: int) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", str(value or ""))).strip()[:limit]


def _tfs_url(record: dict) -> str:
    base = record["tfs_collection_url"].rstrip("/")
    try:
        url = urlsplit(base)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
            return ""
    except ValueError:
        return ""
    project = quote(record["tfs_project"], safe="")
    return f"{base}/{project}/_workitems/edit/{record['work_item_id']}"


def _records(conn, actor: dict, keys: list[str], question: str) -> list[dict]:
    if not keys:
        return []
    permitted, params = _visible(actor)
    key_slots = ",".join("?" for _ in keys)
    numbers = list(dict.fromkeys(map(int, WORK_ITEM.findall(question))))[:12]
    priority = "r.work_item_id IN (" + ",".join("?" for _ in numbers) + ") DESC," if numbers else ""
    records = [dict(row) for row in conn.execute(
        f"""SELECT r.id,r.work_item_id,r.title,r.requirement_summary,r.result_summary,r.delivery_mode,r.delivery_options,
                   r.status,r.task_type,r.updated_at,r.completed_at,p.name project_name,p.tfs_collection_url,p.tfs_project
            FROM visible_delivery_requests r JOIN projects p ON p.id=r.project_id
            WHERE p.enabled=1 AND p.project_key IN ({key_slots}) AND {permitted}
            ORDER BY {priority} r.updated_at DESC, r.id LIMIT 240""",
        (*keys, *params, *numbers),
    )]
    normalized = re.sub(r"[\W_]+", "", question.casefold())
    fragments = {normalized[i:i + 3] for i in range(min(220, max(0, len(normalized) - 2)))}

    def relevance(item):
        title = re.sub(r"[\W_]+", "", item["title"].casefold())
        body = (title + item["requirement_summary"][:2400]).casefold()
        return (item["work_item_id"] in numbers, bool(title and title in normalized),
                sum(1 for part in fragments if part in body))

    # Preserve recent order for equal relevance. Keep room for a second project
    # even when the first owns most of the recent work items.
    records.sort(key=relevance, reverse=True)
    if len(keys) <= 1:
        return records[:10]
    first_by_project = {}
    for record in records:
        first_by_project.setdefault(record["project_name"], record)
    selected = list(first_by_project.values())[:10]
    selected_ids = {record["id"] for record in selected}
    selected.extend(record for record in records if record["id"] not in selected_ids)
    return selected[:10]


def collect(conn, actor: dict, keys: list[str], question: str, assets: list[dict]) -> list[dict]:
    sources = []
    for asset in assets:
        sources.append({
            "kind": "attachment", "title": asset["filename"], "asset_id": asset["id"],
            "body": asset["preview"][:16_000] or asset["preview_note"] or "图片随本轮一起提供。",
        })
    for record in _records(conn, actor, keys, question):
        title = f"TFS #{record['work_item_id']} · {_text(record['title'], 160) or '需求'}"
        reference = {"project_name": record["project_name"], "request_id": record["id"]}
        if record["requirement_summary"]:
            sources.append({
                **reference, "kind": "requirement", "title": title,
                "href": _tfs_url(record) or f"/?request={record['id']}",
                "body": _text(record["requirement_summary"], 2600),
            })
        artifacts = visible_delivery_artifacts(record["delivery_mode"], [dict(item) for item in conn.execute(
            "SELECT kind,name FROM delivery_artifacts WHERE request_id=? ORDER BY id", (record["id"],),
        )], json_value(record["delivery_options"], None))
        status = status_label(record["task_type"], record["status"])
        timestamp = record["completed_at"] or record["updated_at"]
        body = f"状态：{status}\n记录时间：{timestamp}"
        if record["result_summary"]:
            body += "\n" + _text(record["result_summary"], 2300)
        if artifacts:
            body += "\n交付物：" + "、".join(item["name"][:100] for item in artifacts[:10])
        sources.append({
            **reference, "kind": "delivery", "title": title, "href": f"/?request={record['id']}", "body": body,
        })
    return [{"number": index, **source} for index, source in enumerate(sources, 1)]


def visible_citations(conn, actor: dict, answer: str, sources: list[dict]) -> tuple[list[dict], bool]:
    cited = {int(number) for number in CITATION.findall(answer)}
    permitted, params = _visible(actor)
    result = []
    for source in sources:
        if source["number"] not in cited:
            continue
        request_id = source.get("request_id")
        if request_id and not conn.execute(
            f"SELECT 1 FROM visible_delivery_requests r WHERE r.id=? AND {permitted}", (request_id, *params),
        ).fetchone():
            return [], False
        result.append({
            **{key: value for key, value in source.items() if key not in {"request_id", "body"}},
            "excerpt": source["body"][:1800],
        })
    return result, True
