"""Authenticated skill previews are private until their owner publishes them."""

from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from .config import settings
from .access import allowed
from .db import transaction, utc_now
from .intake_api import Actor, Runner, wake_runner
from .services import shared_skills as skills
from .services.intake import one, public_text

router = APIRouter()


class Link(BaseModel, extra="forbid"):
    url: str = Field(min_length=1, max_length=900)


class Publish(BaseModel, extra="forbid"):
    name: str = Field(min_length=1, max_length=96)
    description: str = Field(min_length=1, max_length=700)
    usage: str = Field(min_length=1, max_length=2400)


class Finished(BaseModel, extra="forbid"):
    lease: str = Field(min_length=1, max_length=80)
    result: dict


def validated(value):
    try:
        return skills.canonical(value)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


def expire(c):
    now = datetime.now(UTC)
    c.execute(
        """UPDATE shared_skills SET state='failed',lease='',warning='解析超时，请重试'
                WHERE (state='queued' AND updated_at<?) OR (state='reading' AND updated_at<?)""",
        (
            (now - timedelta(seconds=90)).isoformat(),
            (now - timedelta(minutes=5)).isoformat(),
        ),
    )
    c.execute(
        "DELETE FROM shared_skills WHERE state!='shared' AND updated_at<?",
        ((now - timedelta(days=7)).isoformat(),),
    )


@router.get("/api/shared-skills")
def library(actor: Actor):
    with transaction() as c:
        expire(c)
        records = c.execute(
            """SELECT s.id,s.state,s.name,s.description,s.usage,s.updated_at,s.engine,s.source,
                           s.url,s.owner_id,s.warning,s.candidates,u.display_name author
            FROM shared_skills s JOIN users u ON s.owner_id=u.id
            WHERE s.owner_id=? OR s.state='shared' ORDER BY s.state='shared',s.updated_at DESC""",
            (actor["id"],),
        )
        items = []
        for row in records:
            item = dict(row)
            owner = item.pop("owner_id") == actor["id"]
            if item["state"]!="shared" and not allowed(actor,"skill-share"):
                continue
            item["mine"] = owner
            item["can_remove"] = owner or allowed(actor,"skill-moderate")
            item["candidates"] = json.loads(item["candidates"])
            items.append(item)
    return {"items": items}


@router.post("/api/shared-skills", status_code=202)
def request_skill(link: Link, actor: Actor, tasks: BackgroundTasks):
    url = validated(link.url)
    owner = actor["id"]
    key = str(uuid4())
    with transaction() as c:
        c.execute("BEGIN IMMEDIATE")
        expire(c)
        prior = one(
            c,
            "SELECT id,state FROM shared_skills WHERE (url=? OR source=?) AND (state='shared' OR (owner_id=? AND state!='failed')) LIMIT 1",
            (url, url, owner),
        )
        if prior:
            if prior["state"] == "shared":
                raise HTTPException(409, "该技能已经分享，可以直接在技能库中查看。")
            return prior
        if (
            c.execute(
                "SELECT count(*) FROM shared_skills WHERE owner_id=? AND state IN ('queued','reading')",
                (owner,),
            ).fetchone()[0]
            >= 3
        ):
            raise HTTPException(429, "最多同时解析三个链接，请稍后重试。")
        if (
            c.execute(
                "SELECT count(*) FROM shared_skills WHERE owner_id=? AND created_at>?",
                (owner, (datetime.now(UTC) - timedelta(minutes=1)).isoformat()),
            ).fetchone()[0]
            >= 10
        ):
            raise HTTPException(429, "提交太频繁，请稍后重试。")
        now = utc_now()
        runner = settings.runner_id
        ready = one(
            c,
            "SELECT version FROM runners WHERE runner_id=? AND last_seen_at>?",
            (runner, (datetime.now(UTC) - timedelta(seconds=85)).isoformat()),
        )
        # Use the existing model-capable worker when available. Standalone sites
        # can still generate a preview from the public document without a model.
        online = bool(ready and ready["version"] == settings.runner_version)
        lease = "" if online else secrets.token_hex(20)
        state = "queued" if online else "reading"
        c.execute(
            """INSERT INTO shared_skills(id,owner_id,url,runner,state,lease,created_at,updated_at)
                  VALUES(?,?,?,?,?,?,?,?)""",
            (key, owner, url, runner if online else "", state, lease, now, now),
        )
    if online:
        wake_runner(runner)
    else:
        tasks.add_task(generate_local, key, url, lease)
    return {"id": key, "state": state}


def generate_local(key, url, lease):
    finish(key, "", lease, skills.result(url))


@router.post("/api/runner/shared-skills/claim")
def claim(runner: Runner):
    with transaction() as c:
        c.execute("BEGIN IMMEDIATE")
        job = one(
            c,
            "SELECT id,url FROM shared_skills WHERE state='queued' AND runner=? ORDER BY created_at LIMIT 1",
            (runner,),
        )
        if not job:
            return {"job": None}
        job["lease"] = secrets.token_hex(20)
        c.execute(
            "UPDATE shared_skills SET state='reading',lease=?,updated_at=? WHERE id=?",
            (job["lease"], utc_now(), job["id"]),
        )
        return {"job": job}


def finish(key, runner, lease, result):
    with transaction() as c:
        c.execute("BEGIN IMMEDIATE")
        job = one(
            c,
            "SELECT url,lease FROM shared_skills WHERE id=? AND runner=? AND state='reading'",
            (key, runner),
        )
        if not job or not secrets.compare_digest(lease, job["lease"]):
            return {"accepted": False}
        repo = skills.parse(job["url"]).repo

        def file_link(raw):
            url = validated(raw)
            source = skills.parse(url)
            if source.repo != repo or not source.file:
                raise HTTPException(422, "技能来源与仓库不符")
            return url

        warning = public_text(result.get("warning"), 240)
        candidates = []
        name = description = usage = source = engine = ""
        if warning:
            status = "failed"
        elif result.get("candidates"):
            status = "choose"
            for item in result["candidates"][:200]:
                url = file_link(item["url"])
                candidates.append({"url": url, "name": skills.parse(url).path})
        else:
            source = file_link(result.get("source", ""))
            name = public_text(result.get("name"), 96)
            description = public_text(result.get("description"), 700)
            usage = public_text(result.get("usage"), 2400)
            if not all((name, description, usage)):
                raise HTTPException(422, "解析摘要不完整")
            engine = "AI 整理" if result.get("engine") == "AI 整理" else "文档提炼"
            status = "preview"
        c.execute(
            """UPDATE shared_skills SET state=?,name=?,description=?,usage=?,source=?,engine=?,candidates=?,
                    warning=?,lease='',updated_at=? WHERE id=?""",
            (
                status,
                name,
                description,
                usage,
                source,
                engine,
                json.dumps(candidates, ensure_ascii=False),
                warning,
                utc_now(),
                key,
            ),
        )
    return {"accepted": True}


@router.post("/api/runner/shared-skills/{identifier}")
def complete(identifier: UUID, payload: Finished, runner: Runner):
    return finish(str(identifier), runner, payload.lease, payload.result)


@router.put("/api/shared-skills/{identifier}")
def publish(identifier: UUID, body: Publish, actor: Actor):
    data = [
        public_text(value, limit)
        for value, limit in [
            (body.name, 96),
            (body.description, 700),
            (body.usage, 2400),
        ]
    ]
    if not all(data):
        raise HTTPException(422, "请填写名称、技能描述和使用方法")
    with transaction() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute(
                """UPDATE shared_skills SET name=?,description=?,usage=?,state='shared',updated_at=?
                        WHERE id=? AND owner_id=? AND state IN ('preview','shared') AND source!=''""",
                (*data, utc_now(), str(identifier), actor["id"]),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "这个来源已在技能库中，不能重复发布。") from None
        if not row.rowcount:
            raise HTTPException(404, "找不到可编辑的技能。")
    return {"id": str(identifier), "state": "shared"}


@router.delete("/api/shared-skills/{identifier}")
def remove(identifier: UUID, actor: Actor):
    with transaction() as c:
        if not c.execute(
            "DELETE FROM shared_skills WHERE id=? AND (owner_id=? OR (state='shared' AND ?='admin'))",
            (str(identifier), actor["id"], "admin" if allowed(actor,"skill-moderate") else "pm"),
        ).rowcount:
            raise HTTPException(404, "找不到可移除的技能。")
    return {"removed": True}
