"""Read-only projections for the administrator's requirement history."""

from contextlib import closing
import json

from ..db import connect
from .intake import public_text


PAGE_SIZE = 30
# An empty shell is created before the first upload or turn. Do not count it
# as usage, but keep manual edits and attempts that produced no assistant reply.
_VISIBLE = """
    d.owner_id <> :viewer AND (
        d.messages <> '[]' OR d.document <> '{}' OR d.created_item IS NOT NULL
        OR EXISTS (SELECT 1 FROM story_jobs j WHERE j.draft_id=d.id)
    )
"""
_SUMMARY = """
    d.id,d.owner_id,u.display_name AS owner_name,u.username AS owner_username,
    p.name AS project_name,d.title,d.created_at,d.created_item,d.imported_id,
    max(d.updated_at,coalesce(j.updated_at,d.updated_at)) AS updated_at,
    CASE WHEN d.created_item IS NOT NULL THEN 'created'
         WHEN j.status IN ('queued','running') THEN j.status
         WHEN d.locked THEN 'locked'
         WHEN j.status='failed' THEN 'failed'
         WHEN d.pending<>'[]' THEN 'pending'
         ELSE 'draft' END AS latest_status
"""
_FROM = """
    FROM story_drafts d JOIN users u ON u.id=d.owner_id
    JOIN projects p ON p.project_key=d.project_key
    LEFT JOIN story_jobs j ON j.rowid=(
        SELECT last.rowid FROM story_jobs last WHERE last.draft_id=d.id
        ORDER BY last.rowid DESC LIMIT 1
    )
"""


def conversations(viewer, owner_id, search, offset):
    params = dict(
        viewer=viewer,
        owner=owner_id,
        search=search.strip().lower(),
        limit=PAGE_SIZE + 1,
        offset=offset,
    )
    with closing(connect()) as conn:
        owners = [
            dict(row)
            for row in conn.execute(
                f"""
            SELECT u.id,u.display_name,u.username,count(*) AS conversation_count
            FROM users u JOIN story_drafts d ON d.owner_id=u.id
            WHERE {_VISIBLE} GROUP BY u.id ORDER BY u.display_name,u.username,u.id
        """,
                params,
            )
        ]
        rows = conn.execute(
            f"""
            SELECT {_SUMMARY},json_extract(d.messages,'$[0].text') AS preview
            {_FROM}
            WHERE {_VISIBLE} AND (:owner IS NULL OR d.owner_id=:owner)
              AND (:search='' OR instr(lower(u.display_name),:search)>0
                OR instr(lower(u.username),:search)>0 OR instr(lower(p.name),:search)>0
                OR instr(lower(d.title),:search)>0 OR instr('#'||d.created_item,:search)>0
                OR instr('#'||d.imported_id,:search)>0
                OR EXISTS (SELECT 1 FROM json_each(d.messages) m
                          WHERE instr(lower(json_extract(m.value,'$.text')),:search)>0
                             OR instr(lower(json_extract(m.value,'$.answers')),:search)>0
                             OR instr(lower(json_extract(m.value,'$.question.text')),:search)>0))
            ORDER BY updated_at DESC,d.id DESC LIMIT :limit OFFSET :offset
        """,
            params,
        ).fetchall()
    items = [
        dict(
            row,
            title=public_text(row["title"]),
            preview=public_text(row["preview"])[:160],
        )
        for row in rows[:PAGE_SIZE]
    ]
    return {"owners": owners, "conversations": items, "has_more": len(rows) > PAGE_SIZE}


def _message(message):
    # Never forward a stored message wholesale. Only expose the fields that
    # were shown in the conversation, including single and batched answers.
    result = {"role": message["role"], "text": public_text(message.get("text"))}
    if message["role"] == "user":
        result["files"] = [public_text(name) for name in message.get("files", [])]
        result["answer_to"] = public_text(message.get("answer_to"))
        result["answers"] = [
            {key: public_text(pair.get(key)) for key in ("question", "answer")}
            for pair in message.get("answers", [])
        ]
    elif message.get("question"):
        result["question"] = public_text(message["question"].get("text"))
    return result


def detail(viewer, identifier):
    with closing(connect()) as conn:
        conn.execute("BEGIN")
        row = conn.execute(
            f"""
            SELECT {_SUMMARY},d.messages,d.document,d.pending
            {_FROM} WHERE {_VISIBLE} AND d.id=:id
        """,
            {"viewer": viewer, "id": identifier},
        ).fetchone()
        if not row:
            raise LookupError("找不到可审阅的需求。")
        activity = [
            dict(job)
            for job in conn.execute(
                """SELECT kind,status,created_at FROM story_jobs
               WHERE draft_id=? ORDER BY rowid DESC""",
                (identifier,),
            )
        ]
    item = dict(row)
    item["title"] = public_text(item["title"])
    messages = [_message(m) for m in json.loads(item.pop("messages"))]
    pending = [public_text(q) for q in json.loads(item.pop("pending"))]
    doc = json.loads(item.pop("document"))
    return {
        "conversation": item,
        "messages": messages,
        "document": {
            **{k: public_text(doc.get(k)) for k in ("title", "background", "scope")},
            "checks": [public_text(check) for check in doc.get("checks", [])],
        },
        "pending": pending,
        "activity": activity,
    }
