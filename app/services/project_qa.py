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
    sources, visible = evidence.visible_citations(conn, actor, turn["answer"], json_value(turn["sources"], []))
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
        "answer": turn["answer"] if visible else "这条回答引用了当前账号已无法访问的项目资料。",
        "inputs": [_public_asset(asset) for asset in _inputs(conn, turn["id"], include_inherited=False)],
        "assets": assets if visible else [],
        "sources": sources,
    }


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
        conversations = [dict(row) for row in conn.execute(
            """SELECT c.id,c.title,c.project_key,c.updated_at,COALESCE(p.name,'') project_name,
                      COALESCE((SELECT t.status FROM project_qa_turns t WHERE t.conversation_id=c.id
                                ORDER BY t.created_at DESC,t.id DESC LIMIT 1),'') latest_status
               FROM project_qa_conversations c LEFT JOIN projects p ON p.project_key=c.project_key
               WHERE c.owner_id=? AND (instr(lower(c.title),lower(?))>0
                    OR instr(lower(COALESCE(p.name,'')),lower(?))>0)
               ORDER BY c.updated_at DESC,c.id DESC LIMIT 41 OFFSET ?""",
            (actor["id"], search.strip(), search.strip(), offset),
        )]
    return {"conversations": conversations[:40], "has_more": len(conversations) > 40}


def create_conversation(identifier: str, actor: dict, project_key: str) -> dict:
    now = utc_now()
    with transaction() as conn:
        present = _one(conn, "SELECT id FROM project_qa_conversations WHERE id=?", (identifier,))
        if not present:
            if project_key and not any(project["project_key"] == project_key for project in _catalog(conn)):
                raise ValueError("请选择当前可访问的项目。")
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


def user_asset(conversation_id: str, actor: dict, identifier: str, *, content: bool = False) -> dict:
    with transaction() as conn:
        _conversation(conn, conversation_id, actor)
        columns = ASSET_COLUMNS + (",content" if content else "")
        asset = _one(conn, f"SELECT {columns} FROM project_qa_assets WHERE id=? AND conversation_id=?",
                     (identifier, conversation_id))
        if not asset:
            raise LookupError("附件不存在。")
        if asset["generated_by"]:
            turn = _one(conn, "SELECT answer,sources FROM project_qa_turns WHERE id=?", (asset["generated_by"],))
            if turn is not None and not evidence.visible_citations(
                conn, actor, turn["answer"], json_value(turn["sources"], []),
            )[1]:
                raise PermissionError("当前账号无法访问此图片使用的项目资料。")
        return asset


def _scope(conn, catalog: list[dict], conversation_id: str, project_key: str, question: str):
    by_key = {project["project_key"]: project for project in catalog}
    if project_key:
        if project_key not in by_key:
            raise ValueError("请选择当前可访问的项目。")
        return [project_key], ""
    try:
        named = matching_project_terms(question, catalog, min_length=2)
    except RuntimeError:
        return [], "这个项目名称或别名指向多个项目。请选择顶部的项目，或用完整项目名再问一次。"
    if named:
        return list(named), ""
    if re.search(r"全部项目|所有项目|跨项目|各项目|各个项目", question):
        return list(by_key), ""
    previous = _one(conn, """SELECT project_keys FROM project_qa_turns
                            WHERE conversation_id=? AND status='completed' AND project_keys<>'[]'
                            ORDER BY created_at DESC,id DESC LIMIT 1""", (conversation_id,))
    previous_keys = json_value(previous["project_keys"], []) if previous else []
    active_keys = [key for key in previous_keys if key in by_key]
    if len(active_keys or by_key) > 1 and re.search(r"这个项目|该项目|本项目|那个项目", question):
        return [], "你指的是哪个项目？可以通过顶部的项目范围选择，也可以在问题里写出完整项目名。"
    return active_keys or list(by_key), ""


def _mode(question: str, imagegen: bool) -> str:
    if imagegen:
        return "image"
    if re.search(r"怎么用|如何使用|如何调用|如何生成|能否介绍", question[:24]):
        return "answer"
    return "image" if IMAGE_INTENT.search(question) or re.search(
        r"(?:用|使用|调用)\s*Image\s*Gen.{0,28}(?:生成|绘制|设计|改|画|优化|补上|调整)", question, re.I,
    ) else "answer"


def _carried_inputs(conn, conversation_id: str, keys: list[str], *, image_edit: bool) -> list[str]:
    prior = [dict(row) for row in conn.execute(
        """SELECT id,project_keys FROM project_qa_turns WHERE conversation_id=? AND status='completed'
           ORDER BY created_at DESC,id DESC LIMIT 12""", (conversation_id,),
    ) if set(json_value(row["project_keys"], [])) == set(keys)]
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
        keys, clarification = _scope(conn, catalog, conversation_id, project_key, question)
        projects = [project for project in catalog if project["project_key"] in keys]
        runners = {project["runner_id"] for project in projects}
        runner_id = next(iter(runners)) if len(runners) == 1 else settings.runner_id
        assets = []
        for asset_id in asset_ids:
            asset = _one(conn, f"SELECT {ASSET_COLUMNS} FROM project_qa_assets WHERE id=? AND conversation_id=?",
                         (asset_id, conversation_id))
            if not asset:
                raise ValueError("有附件尚未上传完成或已被移除。")
            assets.append(asset)
        answer = clarification if question else "已收到附件。你想了解什么，或希望根据材料生成什么？"
        inherited = [] if asset_ids or answer else _carried_inputs(
            conn, conversation_id, keys, image_edit=mode == "image" and bool(IMAGE_EDIT.search(question)),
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
        if title == "新对话":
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
                """UPDATE project_qa_turns SET status='queued',progress='等待执行器接收',answer='',sources='[]',
                   error_message='',claim_token='',attempt=attempt+1,updated_at=? WHERE id=?""", (now, turn_id),
            )
        return _public_turn(conn, _one(conn, "SELECT * FROM project_qa_turns WHERE id=?", (turn_id,)), actor)


def _history(conn, turn: dict, actor: dict, keys: list[str]) -> list[dict]:
    recent = [dict(row) for row in conn.execute(
        """SELECT * FROM project_qa_turns WHERE conversation_id=? AND status='completed' AND created_at<?
           ORDER BY created_at DESC,id DESC LIMIT 8""", (turn["conversation_id"], turn["created_at"]),
    )]
    return [
        {"question": item["question"], "answer": item["answer"][:2200]}
        for item in reversed(recent)
        if set(json_value(item["project_keys"], [])) <= set(keys)
        and evidence.visible_citations(conn, actor, item["answer"], json_value(item["sources"], []))[1]
    ]


def claim(runner_id: str) -> dict | None:
    with transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _expire(conn, runner_id=runner_id)
        turn = _one(conn, """SELECT * FROM project_qa_turns WHERE runner_id=? AND status='queued'
                            ORDER BY updated_at,id LIMIT 1""", (runner_id,))
        if not turn:
            return None
        actor = _one(conn, """SELECT u.id,u.role FROM users u JOIN project_qa_conversations c ON c.owner_id=u.id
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
            original = _one(conn, "SELECT answer,sources FROM project_qa_turns WHERE id=?", (asset["generated_by"],))
            if original and not evidence.visible_citations(
                conn, actor, original["answer"], json_value(original["sources"], []),
            )[1]:
                conn.execute("""UPDATE project_qa_turns SET status='failed',progress='',
                                error_message='引用图片所用的项目资料已不可访问。',updated_at=? WHERE id=?""",
                             (utc_now(), turn["id"]))
                return None
        sources = evidence.collect(conn, actor, keys, turn["question"], assets)
        token = uuid.uuid4().hex
        conn.execute("""UPDATE project_qa_turns SET status='running',progress='正在整理项目资料',claim_token=?,
                        project_keys=?,sources=?,updated_at=? WHERE id=?""",
                     (token, _json(keys), _json(sources), utc_now(), turn["id"]))
        return {
            "id": turn["id"], "claim_token": token, "mode": turn["mode"], "question": turn["question"],
            "sources": sources, "projects": [project["name"] for project in projects],
            "history": _history(conn, turn, actor, keys),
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
                  progress: str = "", answer: str | None = None, error: str = "", image: bytes | None = None) -> dict:
    with transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        turn = _claimed(conn, turn_id, runner_id, token)
        prior = turn["status"]
        if prior not in {"running", "stopping"}:
            return {"status": prior}
        if prior == "stopping":
            if status == "running":
                return {"status": "stopping"}
            status, image, error = "stopped", None, ""
        if status == "completed" and not (answer or "").strip():
            raise ValueError("回复内容为空。")
        if image is not None and (status != "completed" or turn["mode"] != "image"):
            raise ValueError("该任务不能保存生成图片。")
        if status == "completed" and turn["mode"] == "image":
            if image is None:
                raise ValueError("缺少实际生成的图片。")
            file = material.generated(image)
            _insert_asset(conn, str(uuid.uuid4()), turn["conversation_id"], image, file, generated_by=turn_id)
        now = utc_now()
        conn.execute(
            """UPDATE project_qa_turns SET status=?,progress=?,answer=?,error_message=?,updated_at=? WHERE id=?""",
            (status, progress if status == "running" else "",
             answer if answer is not None else turn["answer"], error if status == "failed" else "", now, turn_id),
        )
        if status not in ACTIVE:
            conn.execute("UPDATE project_qa_conversations SET updated_at=? WHERE id=?",
                         (now, turn["conversation_id"]))
        return {"status": status}
