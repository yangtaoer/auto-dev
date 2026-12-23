"""Account-owned, resumable project Q&A with an isolated runner queue."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import hmac
import json
import re
import uuid

from app.config import settings
from app.db import json_value, transaction, utc_now
from app.project_catalog import matching_project_terms
from . import model_settings, project_qa_evidence as evidence, project_qa_material as material


ACTIVE = {"queued", "running", "stopping"}
LEASE_SECONDS = 150
REVIEW_PAGE_SIZE = 30
ASSET_COLUMNS = "id,conversation_id,generated_by,filename,mime,size_bytes,sha256,preview,preview_note"
IMAGE_INTENT = re.compile(
    r"(?:生成|画(?:出|一|个|张)|绘制|制作|设计(?:一|个|张)|出(?:一|个|张)|修改|重绘|优化|补上|调整)"
    r".{0,36}(?:流程图|设计图|设计稿|页面图|图片|示意图|架构图|图表|效果图|原型图|截图|这张图|上一张图)",
    re.I | re.S,
)
IMAGE_EDIT = re.compile(r"修改|继续改|调整|重绘|上一张图|这张图|原图|优化.*图|补上.*图")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _one(conn, query: str, params=()) -> dict | None:
    row = conn.execute(query, params).fetchone()
    return dict(row) if row is not None else None


def _catalog(conn) -> list[dict]:
    return [
        {**dict(row), "routing_title_keywords": json_value(row["routing_title_keywords"], [])}
        for row in conn.execute(
            "SELECT project_key,name,runner_id,routing_title_keywords FROM projects WHERE enabled=1 ORDER BY name",
        )
    ]


def _conversation(conn, identifier: str, actor: dict) -> dict:
    item = _one(conn, "SELECT * FROM project_qa_conversations WHERE id=? AND owner_id=?",
                (identifier, actor["id"]))
    if item is None:
        raise LookupError("对话不存在或当前账号无法访问。")
    return item


def _public_asset(asset: dict) -> dict:
    return {key: asset[key] for key in (
        "id", "filename", "mime", "size_bytes", "generated_by", "preview_note",
    )}


def _inputs(conn, turn_id: str, *, include_inherited: bool = True) -> list[dict]:
    columns = ",".join(f"a.{column}" for column in ASSET_COLUMNS.split(","))
    filter_inherited = "" if include_inherited else "AND i.inherited=0"
    return [dict(row) for row in conn.execute(
        f"""SELECT {columns},i.inherited FROM project_qa_inputs i JOIN project_qa_assets a ON a.id=i.asset_id
            WHERE i.turn_id=? {filter_inherited} ORDER BY i.position""", (turn_id,),
    )]


def _public_turn(conn, turn: dict, actor: dict) -> dict:
    sources, visible = _citations(conn, turn, actor)
    assets = [
        _public_asset(dict(row)) for row in conn.execute(
            f"SELECT {ASSET_COLUMNS} FROM project_qa_assets WHERE generated_by=?", (turn["id"],),
        )
    ]
    keys = json_value(turn["project_keys"], [])
    return {
        **{key: turn[key] for key in (
            "id", "question", "mode", "project_key", "status", "progress", "error_message",
            "attempt", "created_at", "updated_at",
        )},
        "project_keys": keys,
        "answer": turn["answer"] if visible else "这条回答使用了当前账号已无法访问的资料。",
        "inputs": [_public_asset(asset) for asset in _inputs(conn, turn["id"], include_inherited=False)],
        "assets": assets if visible else [],
        "sources": sources,
    }


def _citations(conn, turn: dict, actor: dict) -> tuple[list[dict], bool]:
    if turn["local_context"] and not evidence.may_use_local(actor):
        return [], False
    return evidence.visible_citations(conn, actor, turn["answer"], json_value(turn["sources"], []))


def _expire(conn, *, conversation_id: str = "", runner_id: str = "") -> None:
    field, identifier = ("conversation_id", conversation_id) if conversation_id else ("runner_id", runner_id)
    expired = (datetime.now(UTC) - timedelta(seconds=LEASE_SECONDS)).isoformat()
    conn.execute(
        f"""UPDATE project_qa_turns
            SET status=CASE status WHEN 'stopping' THEN 'stopped' ELSE 'failed' END,
                progress='',error_message=CASE status WHEN 'stopping' THEN ''
                    ELSE '执行器连接中断，可在原消息重试。' END,updated_at=?
            WHERE {field}=? AND status IN ('running','stopping') AND updated_at<?""",
        (utc_now(), identifier, expired),
    )


def list_conversations(actor: dict, search: str = "", offset: int = 0) -> dict:
    with transaction() as conn:
        groups = [dict(row) for row in conn.execute(
            "SELECT id,name FROM project_qa_groups WHERE owner_id=? ORDER BY created_at,id", (actor["id"],),
        )]
        conversations = [dict(row) for row in conn.execute(
            """SELECT c.id,c.title,c.group_id,c.project_key,c.created_at,c.updated_at,
                      COALESCE(p.name,'') project_name,t.id AS latest_turn_id,COALESCE(t.status,'') latest_status
               FROM project_qa_conversations c LEFT JOIN projects p ON p.project_key=c.project_key
               LEFT JOIN project_qa_turns t ON t.id=(SELECT last.id FROM project_qa_turns last
                 WHERE last.conversation_id=c.id ORDER BY last.created_at DESC,last.id DESC LIMIT 1)
               WHERE c.owner_id=? AND (instr(lower(c.title),lower(?))>0
                    OR instr(lower(COALESCE(p.name,'')),lower(?))>0)
               ORDER BY c.updated_at DESC,c.id DESC LIMIT 41 OFFSET ?""",
            (actor["id"], search.strip(), search.strip(), offset),
        )]
    return {"conversations": conversations[:40], "groups": groups, "has_more": len(conversations) > 40}


def _require_reviewer(actor: dict) -> None:
    if actor["role"] != "admin":
        raise PermissionError("问答审阅仅向管理员开放。")


def review_conversations(actor: dict, owner_id: int | None = None, search: str = "", offset: int = 0) -> dict:
    _require_reviewer(actor)
    with transaction() as conn:
        owners = [dict(row) for row in conn.execute(
            """SELECT u.id,u.display_name,u.username,COUNT(*) AS conversation_count
               FROM users u JOIN project_qa_conversations c ON c.owner_id=u.id
               WHERE u.id<>? AND EXISTS (SELECT 1 FROM project_qa_turns t WHERE t.conversation_id=c.id)
               GROUP BY u.id ORDER BY u.display_name COLLATE NOCASE,u.username,u.id""", (actor["id"],),
        )]
        items = [dict(row) for row in conn.execute(
            """SELECT c.id,c.title,c.created_at,t.updated_at,c.owner_id,u.display_name AS owner_name,
                      u.username AS owner_username,COALESCE(p.name,'') AS project_name,
                      t.status AS latest_status,substr(t.question,1,160) AS preview
               FROM project_qa_conversations c JOIN users u ON u.id=c.owner_id
               LEFT JOIN projects p ON p.project_key=c.project_key
               JOIN project_qa_turns t ON t.id=(SELECT last.id FROM project_qa_turns last
                   WHERE last.conversation_id=c.id ORDER BY last.created_at DESC,last.id DESC LIMIT 1)
               WHERE c.owner_id<>:viewer AND (:owner IS NULL OR c.owner_id=:owner)
                 AND (:search='' OR instr(lower(c.title),:search)>0 OR instr(lower(u.display_name),:search)>0
                      OR instr(lower(u.username),:search)>0 OR instr(lower(COALESCE(p.name,'')),:search)>0
                      OR EXISTS (SELECT 1 FROM project_qa_turns question WHERE question.conversation_id=c.id
                                 AND instr(lower(question.question),:search)>0))
               ORDER BY t.updated_at DESC,c.id DESC LIMIT :limit OFFSET :offset""",
            {"viewer": actor["id"], "owner": owner_id, "search": search.strip().lower(),
             "limit": REVIEW_PAGE_SIZE + 1, "offset": offset},
        )]
    return {"owners": owners, "conversations": items[:REVIEW_PAGE_SIZE], "has_more": len(items) > REVIEW_PAGE_SIZE}


def _review_conversation(conn, identifier: str, actor: dict) -> dict:
    _require_reviewer(actor)
    item = _one(conn, """SELECT c.id,c.title,c.created_at,c.owner_id,u.display_name AS owner_name,
                                u.username AS owner_username,COALESCE(p.name,'') AS project_name
                         FROM project_qa_conversations c JOIN users u ON u.id=c.owner_id
                         LEFT JOIN projects p ON p.project_key=c.project_key
                         WHERE c.id=? AND c.owner_id<>?
                           AND EXISTS (SELECT 1 FROM project_qa_turns t WHERE t.conversation_id=c.id)""",
                (identifier, actor["id"]))
    if not item:
        raise LookupError("找不到可审阅的会话。")
    return item


def review_detail(identifier: str, actor: dict) -> dict:
    with transaction() as conn:
        conversation = _review_conversation(conn, identifier, actor)
        turns = []
        for row in conn.execute(
            "SELECT * FROM project_qa_turns WHERE conversation_id=? ORDER BY created_at,id", (identifier,),
        ):
            turn = _public_turn(conn, dict(row), actor)
            turn.pop("sources")
            turns.append(turn)
        if not turns:
            raise LookupError("找不到可审阅的会话。")
        conversation["updated_at"] = turns[-1]["updated_at"]
    return {"conversation": conversation, "turns": turns}


def create_group(actor: dict, name: str) -> dict:
    name = " ".join(name.split())
    if not name:
        raise ValueError("请输入分组名称。")
    with transaction() as conn:
        conn.execute(
            """INSERT INTO project_qa_groups(id,owner_id,name,created_at) VALUES(?,?,?,?)
               ON CONFLICT(owner_id,name) DO NOTHING""",
            (str(uuid.uuid4()), actor["id"], name, utc_now()),
        )
        return _one(conn, "SELECT id,name FROM project_qa_groups WHERE owner_id=? AND name=?", (actor["id"], name))


def edit_conversation(identifier: str, actor: dict, title: str, group_id: str | None) -> dict:
    title = " ".join(title.split())
    if not title:
        raise ValueError("请输入会话标题。")
    with transaction() as conn:
        _conversation(conn, identifier, actor)
        if group_id and not conn.execute(
            "SELECT 1 FROM project_qa_groups WHERE id=? AND owner_id=?", (group_id, actor["id"]),
        ).fetchone():
            raise LookupError("找不到这个分组。")
        conn.execute(
            "UPDATE project_qa_conversations SET title=?,custom_title=1,group_id=? WHERE id=?",
            (title, group_id, identifier),
        )
        return _conversation(conn, identifier, actor)


def create_conversation(identifier: str, actor: dict, project_key: str) -> dict:
    now = utc_now()
    with transaction() as conn:
        present = _one(conn, "SELECT id FROM project_qa_conversations WHERE id=?", (identifier,))
        if not present:
            conn.execute(
                "INSERT INTO project_qa_conversations(id,owner_id,project_key,created_at,updated_at) VALUES(?,?,?,?,?)",
                (identifier, actor["id"], project_key, now, now),
            )
        return _conversation(conn, identifier, actor)


def conversation_detail(identifier: str, actor: dict) -> dict:
    with transaction() as conn:
        conversation = _conversation(conn, identifier, actor)
        _expire(conn, conversation_id=identifier)
        turns = [dict(row) for row in conn.execute(
            "SELECT * FROM project_qa_turns WHERE conversation_id=? ORDER BY created_at,id", (identifier,),
        )]
        drafts = [dict(row) for row in conn.execute(
            f"""SELECT {ASSET_COLUMNS} FROM project_qa_assets a WHERE conversation_id=?
                AND generated_by IS NULL AND NOT EXISTS (SELECT 1 FROM project_qa_inputs i WHERE i.asset_id=a.id)
                ORDER BY created_at,id""", (identifier,),
        )]
        return {
            "conversation": conversation,
            "turns": [_public_turn(conn, turn, actor) for turn in turns],
            "draft_assets": [_public_asset(asset) for asset in drafts],
        }


def _insert_asset(conn, identifier: str, conversation_id: str, raw: bytes, file: material.Material,
                  *, generated_by: str | None = None) -> dict:
    digest = sha256(raw).hexdigest()
    conn.execute(
        """INSERT INTO project_qa_assets(id,conversation_id,generated_by,filename,mime,size_bytes,sha256,
                    preview,preview_note,content,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (identifier, conversation_id, generated_by, file.filename, file.mime, len(raw), digest,
         file.preview, file.preview_note, raw, utc_now()),
    )
    return _one(conn, f"SELECT {ASSET_COLUMNS} FROM project_qa_assets WHERE id=?", (identifier,))


def upload(conversation_id: str, actor: dict, identifier: str, raw: bytes, filename: str) -> dict:
    # Verify ownership before spending time decoding an uploaded document.
    with transaction() as conn:
        _conversation(conn, conversation_id, actor)
    file = material.attachment(raw, filename)
    with transaction() as conn:
        _conversation(conn, conversation_id, actor)
        existing = _one(conn, f"SELECT {ASSET_COLUMNS} FROM project_qa_assets WHERE id=?", (identifier,))
        if existing:
            if (existing["conversation_id"], existing["sha256"], existing["filename"]) != (
                conversation_id, sha256(raw).hexdigest(), file.filename,
            ):
                raise RuntimeError("上传记录已被占用，请移除后重新添加。")
            return _public_asset(existing)
        count = conn.execute(
            """SELECT COUNT(*) FROM project_qa_assets a WHERE conversation_id=? AND generated_by IS NULL
               AND NOT EXISTS (SELECT 1 FROM project_qa_inputs WHERE asset_id=a.id)""", (conversation_id,),
        ).fetchone()[0]
        if count >= material.MAX_INPUTS:
            raise ValueError(f"每条消息最多添加 {material.MAX_INPUTS} 个附件。")
        item = _insert_asset(conn, identifier, conversation_id, raw, file)
        conn.execute("UPDATE project_qa_conversations SET updated_at=? WHERE id=?", (utc_now(), conversation_id))
        return _public_asset(item)


def remove_upload(conversation_id: str, actor: dict, identifier: str) -> None:
    with transaction() as conn:
        _conversation(conn, conversation_id, actor)
        # Replaying a completed removal is safe. Inputs already sent, including
        # previous generated versions, stay attached to their original turns.
        conn.execute(
            """DELETE FROM project_qa_assets WHERE id=? AND conversation_id=? AND generated_by IS NULL
               AND NOT EXISTS (SELECT 1 FROM project_qa_inputs WHERE asset_id=?)""",
            (identifier, conversation_id, identifier),
        )


def user_asset(conversation_id: str, actor: dict, identifier: str, *, content: bool = False,
               review: bool = False) -> dict:
    with transaction() as conn:
        sent_only = ""
        if review:
            _review_conversation(conn, conversation_id, actor)
            sent_only = """AND EXISTS (SELECT 1 FROM project_qa_turns t WHERE t.conversation_id=a.conversation_id
                             AND (t.id=a.generated_by OR EXISTS (
                               SELECT 1 FROM project_qa_inputs i WHERE i.turn_id=t.id AND i.asset_id=a.id AND i.inherited=0)))"""
        else:
            _conversation(conn, conversation_id, actor)
        columns = ASSET_COLUMNS + (",content" if content else "")
        asset = _one(conn, f"SELECT {columns} FROM project_qa_assets a WHERE id=? AND conversation_id=? {sent_only}",
                     (identifier, conversation_id))
        if not asset:
            raise LookupError("附件不存在。")
        if asset["generated_by"]:
            turn = _one(conn, "SELECT answer,sources,local_context FROM project_qa_turns WHERE id=?",
                        (asset["generated_by"],))
            if turn is not None and not _citations(conn, turn, actor)[1]:
                raise PermissionError("当前账号无法访问此图片使用的资料。")
        return asset


def _scope(catalog: list[dict], project_key: str, question: str) -> list[str]:
    """Rank the platform records by the question. A legacy project link is a hint."""
    by_key = {project["project_key"]: project for project in catalog}
    try:
        named = matching_project_terms(question, catalog, min_length=2)
    except RuntimeError:
        named = {}
    if named:
        return list(named)
    if project_key in by_key and re.search(r"这个项目|该项目|本项目|那个项目", question):
        return [project_key]
    return list(by_key)


def _mode(question: str, imagegen: bool) -> str:
    if imagegen:
        return "image"
    if re.search(r"怎么用|如何使用|如何调用|如何生成|能否介绍", question[:24]):
        return "answer"
    return "image" if IMAGE_INTENT.search(question) or re.search(
        r"(?:用|使用|调用)\s*Image\s*Gen.{0,28}(?:生成|绘制|设计|改|画|优化|补上|调整)", question, re.I,
    ) else "answer"


def _carried_inputs(conn, conversation_id: str, *, image_edit: bool) -> list[str]:
    prior = [dict(row) for row in conn.execute(
        """SELECT id FROM project_qa_turns WHERE conversation_id=? AND status='completed'
           ORDER BY created_at DESC,id DESC LIMIT 12""", (conversation_id,),
    )]
    carried = []
    if image_edit:
        generated = next((asset for turn in prior if (asset := _one(
            conn, "SELECT id FROM project_qa_assets WHERE generated_by=?", (turn["id"],),
        ))), None)
        if generated:
            carried.append(generated["id"])
    for turn in prior:
        files = [item["id"] for item in _inputs(conn, turn["id"]) if not item["generated_by"]]
        if files:
            carried.extend(files)
            break
    return list(dict.fromkeys(carried))[:material.MAX_INPUTS]


def queue(conversation_id: str, actor: dict, *, identifier: str, question: str,
          project_key: str, asset_ids: list[str], imagegen: bool) -> dict:
    question = question.strip()
    asset_ids = list(dict.fromkeys(asset_ids))
    if not question and not asset_ids:
        raise ValueError("输入问题或添加附件后再发送。")
    mode = _mode(question, imagegen) if question else "answer"
    execution = model_settings.current()
    now = utc_now()
    with transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conversation = _conversation(conn, conversation_id, actor)
        existing = _one(conn, "SELECT * FROM project_qa_turns WHERE id=?", (identifier,))
        if existing:
            original = [item["id"] for item in _inputs(conn, identifier, include_inherited=False)]
            if (existing["conversation_id"], existing["question"], existing["project_key"],
                existing["mode"], original) != (conversation_id, question, project_key, mode, asset_ids):
                raise RuntimeError("本次发送内容已变化，请作为新消息发送。")
            return _public_turn(conn, existing, actor)
        _expire(conn, conversation_id=conversation_id)
        if conn.execute("SELECT 1 FROM project_qa_turns WHERE conversation_id=? AND status IN "
                        "('queued','running','stopping')", (conversation_id,)).fetchone():
            raise RuntimeError("请等待当前回复完成，或先停止当前回复。")
        catalog = _catalog(conn)
        keys = _scope(catalog, project_key, question)
        runner_id = settings.runner_id
        assets = []
        for asset_id in asset_ids:
            asset = _one(conn, f"SELECT {ASSET_COLUMNS} FROM project_qa_assets WHERE id=? AND conversation_id=?",
                         (asset_id, conversation_id))
            if not asset:
                raise ValueError("有附件尚未上传完成或已被移除。")
            assets.append(asset)
        answer = "" if question else "已收到附件。你想了解什么，或希望根据材料生成什么？"
        inherited = [] if asset_ids or answer else _carried_inputs(
            conn, conversation_id, image_edit=mode == "image" and bool(IMAGE_EDIT.search(question)),
        )
        conn.execute(
            """INSERT INTO project_qa_turns(id,conversation_id,runner_id,project_key,project_keys,question,
                       mode,status,progress,answer,model_config,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (identifier, conversation_id, runner_id, project_key, _json(keys), question, mode,
             "completed" if answer else "queued", "" if answer else "等待执行器接收", answer,
             _json(execution), now, now),
        )
        conn.executemany("INSERT INTO project_qa_inputs(turn_id,asset_id,position,inherited) VALUES(?,?,?,?)", [
            (identifier, asset_id, position, int(position >= len(asset_ids)))
            for position, asset_id in enumerate(asset_ids + inherited)
        ])
        title = conversation["title"]
        if title == "新对话" and not conversation["custom_title"]:
            title = re.sub(r"\s+", " ", question)[:45] or assets[0]["filename"][:45]
        conn.execute(
            "UPDATE project_qa_conversations SET title=?,project_key=?,updated_at=? WHERE id=?",
            (title, project_key, now, conversation_id),
        )
        return _public_turn(conn, _one(conn, "SELECT * FROM project_qa_turns WHERE id=?", (identifier,)), actor)


def action(conversation_id: str, actor: dict, turn_id: str, operation: str, attempt: int) -> dict:
    with transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _conversation(conn, conversation_id, actor)
        _expire(conn, conversation_id=conversation_id)
        turn = _one(conn, "SELECT * FROM project_qa_turns WHERE id=? AND conversation_id=?", (turn_id, conversation_id))
        if not turn:
            raise LookupError("这条消息不存在。")
        if turn["attempt"] != attempt:
            return _public_turn(conn, turn, actor)
        now = utc_now()
        if operation == "stop" and turn["status"] in {"queued", "running"}:
            status = "stopped" if turn["status"] == "queued" else "stopping"
            conn.execute(
                "UPDATE project_qa_turns SET status=?,progress=?,updated_at=? WHERE id=?",
                (status, "正在停止" if status == "stopping" else "", now, turn_id),
            )
        elif operation == "retry" and turn["status"] in {"failed", "stopped"}:
            if conn.execute("SELECT 1 FROM project_qa_turns WHERE conversation_id=? AND status IN "
                            "('queued','running','stopping')", (conversation_id,)).fetchone():
                raise RuntimeError("请等待当前回复完成，或先停止当前回复。")
            conn.execute(
                """UPDATE project_qa_turns SET status='queued',progress='等待执行器接收',answer='',
                   error_message='',claim_token='',attempt=attempt+1,updated_at=? WHERE id=?""", (now, turn_id),
            )
        return _public_turn(conn, _one(conn, "SELECT * FROM project_qa_turns WHERE id=?", (turn_id,)), actor)


def _history(conn, turn: dict, actor: dict) -> list[dict]:
    recent = [dict(row) for row in conn.execute(
        """SELECT * FROM project_qa_turns WHERE conversation_id=? AND status='completed' AND created_at<?
           ORDER BY created_at DESC,id DESC LIMIT 8""", (turn["conversation_id"], turn["created_at"]),
    )]
    return [
        {"question": item["question"], "answer": item["answer"][:2200]}
        for item in reversed(recent)
        if _citations(conn, item, actor)[1]
    ]


def claim(runner_id: str) -> dict | None:
    with transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _expire(conn, runner_id=runner_id)
        turn = _one(conn, """SELECT * FROM project_qa_turns WHERE runner_id=? AND status='queued'
                            ORDER BY updated_at,id LIMIT 1""", (runner_id,))
        if not turn:
            return None
        actor = _one(conn, """SELECT u.id,u.role,u.qa_local_access FROM users u JOIN project_qa_conversations c ON c.owner_id=u.id
                              WHERE c.id=? AND u.active=1""", (turn["conversation_id"],))
        if not actor:
            conn.execute("UPDATE project_qa_turns SET status='stopped',progress='',updated_at=? WHERE id=?",
                         (utc_now(), turn["id"]))
            return None
        keys = json_value(turn["project_keys"], [])
        projects = [item for item in _catalog(conn) if item["project_key"] in keys]
        keys = [project["project_key"] for project in projects]
        assets = _inputs(conn, turn["id"])
        # A generated input may have referenced a record whose acceptance
        # assignment was removed since the image was created.
        for asset in assets:
            original = _one(conn, "SELECT answer,sources,local_context FROM project_qa_turns WHERE id=?",
                            (asset["generated_by"],))
            if original and not _citations(conn, original, actor)[1]:
                conn.execute("""UPDATE project_qa_turns SET status='failed',progress='',
                                error_message='引用图片所用的项目资料已不可访问。',updated_at=? WHERE id=?""",
                             (utc_now(), turn["id"]))
                return None
        sources = evidence.collect(conn, actor, keys, turn["question"], assets)
        local_access = evidence.may_use_local(actor)
        # Only reuse this turn's own excerpts. Recheck both the local grant and
        # visibility of the previous records *after* the retry has been queued.
        if (turn["attempt"] > 1 and turn["mode"] == "answer" and local_access
                and turn["local_context"] and _citations(conn, turn, actor)[1]):
            prior = [s for s in json_value(turn["sources"], []) if s["kind"] in evidence.LOCAL_KINDS]
            for source in prior[-8:]:
                sources.append({**source, "number": len(sources) + 1})
        token = uuid.uuid4().hex
        conn.execute("""UPDATE project_qa_turns SET status='running',progress='正在识别问题范围',claim_token=?,
                        project_keys=?,sources=?,local_context=?,updated_at=? WHERE id=?""",
                     (token, _json(keys), _json(sources), int(local_access), utc_now(), turn["id"]))
        return {
            "id": turn["id"], "claim_token": token, "mode": turn["mode"], "question": turn["question"],
            "attempt": turn["attempt"],
            "sources": sources, "projects": [project["name"] for project in projects],
            "history": _history(conn, turn, actor), "local_knowledge": local_access,
            "model_config": json_value(turn["model_config"], {}),
            "images": [_public_asset(asset) for asset in assets if asset["mime"].startswith("image/")],
        }


def _claimed(conn, turn_id: str, runner_id: str, token: str) -> dict:
    turn = _one(conn, "SELECT * FROM project_qa_turns WHERE id=?", (turn_id,))
    if not turn:
        raise LookupError("对话任务不存在。")
    if turn["runner_id"] != runner_id or not token or not hmac.compare_digest(turn["claim_token"], token):
        raise PermissionError("对话任务的执行令牌无效。")
    return turn


def runner_asset(turn_id: str, runner_id: str, token: str, identifier: str) -> dict:
    with transaction() as conn:
        turn = _claimed(conn, turn_id, runner_id, token)
        asset = _one(conn, """SELECT a.mime,a.content FROM project_qa_assets a
                              JOIN project_qa_inputs i ON i.asset_id=a.id
                              WHERE i.turn_id=? AND a.id=? AND a.conversation_id=?""",
                     (turn_id, identifier, turn["conversation_id"]))
        if turn["status"] != "running" or not asset:
            raise LookupError("此任务的附件不可读取。")
        return asset


def runner_update(turn_id: str, runner_id: str, token: str, *, status: str = "running",
                  progress: str = "", answer: str | None = None, error: str = "", image: bytes | None = None,
                  local_sources: list[dict] | None = None) -> dict:
    with transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        turn = _claimed(conn, turn_id, runner_id, token)
        prior = turn["status"]
        if prior not in {"running", "stopping"}:
            return {"status": prior}
        if turn["local_context"]:
            owner = _one(conn, """SELECT u.role,u.qa_local_access,u.active FROM users u
                                  JOIN project_qa_conversations c ON c.owner_id=u.id WHERE c.id=?""",
                         (turn["conversation_id"],))
            if not owner or not owner["active"] or not evidence.may_use_local(owner):
                conn.execute("UPDATE project_qa_turns SET status='stopped',progress='',updated_at=? WHERE id=?",
                             (utc_now(), turn_id))
                return {"status": "stopped"}
        if prior == "stopping":
            if status == "running":
                return {"status": "stopping"}
            status, image, error = "stopped", None, ""
        if status == "completed" and not (answer or "").strip():
            raise ValueError("回复内容为空。")
        sources = json_value(turn["sources"], [])
        if local_sources:
            if not turn["local_context"]:
                raise PermissionError("本轮没有本机资料访问权限。")
            base = [source for source in sources if source["kind"] not in evidence.LOCAL_KINDS]
            if len(local_sources) > 24 or any(
                source["kind"] not in evidence.LOCAL_KINDS or source["number"] != len(base) + index
                for index, source in enumerate(local_sources, 1)
            ):
                raise ValueError("本机资料引用序号无效。")
            sources = base + local_sources
        if image is not None and (status != "completed" or turn["mode"] != "image"):
            raise ValueError("该任务不能保存生成图片。")
        if status == "completed" and turn["mode"] == "image":
            if image is None:
                raise ValueError("缺少实际生成的图片。")
            file = material.generated(image)
            _insert_asset(conn, str(uuid.uuid4()), turn["conversation_id"], image, file, generated_by=turn_id)
        now = utc_now()
        conn.execute(
            """UPDATE project_qa_turns SET status=?,progress=?,answer=?,error_message=?,sources=?,updated_at=? WHERE id=?""",
            (status, progress if status == "running" else "",
             answer if answer is not None else turn["answer"], error if status == "failed" else "", _json(sources), now, turn_id),
        )
        if status not in ACTIVE:
            conn.execute("UPDATE project_qa_conversations SET updated_at=? WHERE id=?",
                         (now, turn["conversation_id"]))
        return {"status": status}
