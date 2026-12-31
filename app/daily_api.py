"""Owner-scoped TFS daily reports and authenticated local runner endpoints."""

import json
from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from .db import transaction
from .intake_api import Actor, Runner, wake_runner
from .main import learning_call
from .services import daily_calendar, daily_queue
from .services import daily_reports as reports
from .services.daily_template import (
    ROLES,
    Config,
    Document,
    Input,
    Kind,
    Options,
    Role,
    Template,
    default_template,
    key,
)
from .services.delivery import Mailer
from .services.intake import one, public_text

router = APIRouter()


class Revision(Input):
    revision: int = Field(ge=0)


class SaveProfile(Revision):
    config: Config


class Format(Input):
    role: Role
    kind: Kind
    template: Template


class SaveTemplate(Format, Revision):
    confirmed: Literal[True]


class Parse(Input):
    project_key: str = ""
    role: Role
    kind: Kind
    messages: list[str] = Field(min_length=1, max_length=12)
    template: Template | None = None


class Lookup(Input):
    project_key: str = ""
    kind: Kind
    search: str = Field(default="", max_length=120)


class Entry(Revision):
    project_key: str = ""
    day: date
    options: Options
    raw: str = Field(default="", max_length=12000)
    document: Document = Field(default_factory=Document)


class EntryAction(Revision):
    confirmed: bool = False
    use_template: bool = False


class Activate(Revision):
    plan_id: UUID
    confirmed: Literal[True]


class Result(Input):
    event: Literal["running", "writing", "completed", "failed"]
    token: str = Field(min_length=1, max_length=90)
    result: dict = Field(default_factory=dict)
    message: str = Field(default="", max_length=500)


def queued(job):
    wake_runner(job["runner"])
    return {"id": job["id"]}


@router.get("/api/daily")
def dashboard(actor: Actor, day: date | None = None, project_key: str = ""):
    owner = actor["id"]
    today = daily_calendar.today()
    with transaction() as c:
        prefs = reports.profile(c, owner)
        projects = reports.connections(c, owner, prefs["config"].get("project_key", ""))
        ran = one(
            c,
            "SELECT reason FROM daily_schedule WHERE owner_id=? AND day=?",
            (owner, today.isoformat()),
        )
        entry = reports.on_day(c, owner, (day or today).isoformat(), project_key)
        today_entry = (
            entry
            if not project_key and (day or today) == today
            else reports.on_day(c, owner, today.isoformat())
        )
        already_reported = (today_entry or {}).get("state") in reports.LOCKED
        return {
            **prefs,
            "projects": projects,
            "connection": {"personal": bool(projects[0]["personal"])}
            if projects
            else None,
            "email": reports.primary_email(c, owner),
            "mail_ready": Mailer().configured(),
            "today": today.isoformat(),
            "entry": entry,
            "schedule": daily_calendar.upcoming(
                prefs["config"], bool(ran) or already_reported
            )
            if prefs["config"]
            else None,
            "run": ran,
            "defaults": {
                key(role, kind): default_template(role, kind).model_dump()
                for role in ROLES
                for kind in ("任务", "用户情景")
            },
        }


@router.get("/api/daily/history")
def history(actor: Actor, month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")):
    with transaction() as c:
        return {"records": reports.history(c, actor["id"], month)}


@router.post("/api/daily/calendar")
def calendar(config: Config, actor: Actor):
    return daily_calendar.upcoming(config.model_dump())


@router.put("/api/daily/profile")
def save_profile(data: SaveProfile, actor: Actor):
    with transaction() as c:
        owner = actor["id"]
        prefs = reports.profile(c, owner)
        route = learning_call(reports.route, c, owner, data.config.project_key)
        learning_call(reports.project, c, route)
        config = data.config.model_dump(exclude_none=True)
        config["project_key"] = route
        if not data.config.project_key and not data.config.parents:
            config.setdefault("parent", 0)
        if config == prefs["config"] and data.revision == prefs["revision"]:
            return prefs
        return learning_call(
            reports.write_profile, c, owner, data.revision, config, prefs["templates"]
        )


@router.put("/api/daily/template")
def save_template(data: SaveTemplate, actor: Actor):
    with transaction() as c:
        owner = actor["id"]
        prefs = reports.profile(c, owner)
        if not prefs["config"]:
            raise HTTPException(409, "请先设置工作身份")
        template = learning_call(data.template.validate_for, data.kind)
        prefs["templates"][key(data.role, data.kind)] = template.model_dump()
        return learning_call(
            reports.write_profile,
            c,
            owner,
            data.revision,
            prefs["config"],
            prefs["templates"],
        )


@router.post("/api/daily/template-preview")
def preview(data: Format, actor: Actor):
    from .services.daily_template import render_report

    with transaction() as c:
        prefs = reports.profile(c, actor["id"])
        p = learning_call(reports.project, c, prefs["config"].get("project_key"))
        project = reports.project_label(prefs, p, prefs["config"].get("parent"))
    return learning_call(
        render_report,
        data.template,
        {
            "name": actor["display_name"],
            "project": project,
            "day": daily_calendar.today().isoformat(),
            "role": data.role,
            "kind": data.kind,
        },
        preview=True,
    )


@router.post("/api/daily/parse", status_code=202)
def parse(data: Parse, actor: Actor):
    if not all(0 < len(m) <= 4000 for m in data.messages):
        raise HTTPException(422, "每次描述限 4000 字")
    payload = {
        "role": data.role,
        "kind": data.kind,
        "messages": [public_text(m, 4000) for m in data.messages],
        "template": data.template.model_dump() if data.template else None,
    }
    with transaction() as c:
        job = learning_call(
            reports.queue, c, actor["id"], "parse", data.project_key, payload
        )
    return queued(job)


@router.post("/api/daily/lookup", status_code=202)
def lookup(data: Lookup, actor: Actor):
    with transaction() as c:
        job = learning_call(
            reports.queue,
            c,
            actor["id"],
            "lookup",
            data.project_key,
            {"kind": data.kind, "search": data.search},
        )
    return queued(job)


@router.post("/api/daily/plan", status_code=202)
def plan(data: Revision, actor: Actor):
    with transaction() as c:
        job = learning_call(reports.plan, c, actor["id"], data.revision)
    return queued(job)


@router.post("/api/daily/enable")
def enable(data: Activate, actor: Actor):
    if not Mailer().configured():
        raise HTTPException(409, "系统邮件服务未配置，请联系管理员")
    with transaction() as c:
        return learning_call(
            reports.enable, c, actor["id"], str(data.plan_id), data.revision
        )


@router.post("/api/daily/pause")
def pause(data: Revision, actor: Actor):
    with transaction() as c:
        prefs = reports.profile(c, actor["id"])
        return learning_call(
            reports.write_profile,
            c,
            actor["id"],
            data.revision,
            prefs["config"],
            prefs["templates"],
        )


@router.put("/api/daily/entry")
def save(data: Entry, actor: Actor):
    with transaction() as c:
        config = reports.profile(c, actor["id"])["config"]
        if not config:
            raise HTTPException(409, "请先选择工作身份")
        options = data.options.model_dump()
        for field in ("parent", "hours", "activity"):
            if field not in data.options.model_fields_set and field in config:
                options[field] = config[field]
        return learning_call(
            reports.save_entry,
            c,
            actor["id"],
            data.day.isoformat(),
            data.project_key,
            data.revision,
            options,
            data.raw,
            data.document.model_dump(),
        )


@router.get("/api/daily/entries/{identifier}")
def entry(identifier: UUID, actor: Actor):
    with transaction() as c:
        return learning_call(reports.get_entry, c, actor["id"], str(identifier))


@router.post("/api/daily/entries/{identifier}/{action}", status_code=202)
def act(
    identifier: UUID,
    action: Literal["organize", "review", "submit", "verify", "close"],
    data: EntryAction,
    actor: Actor,
):
    with transaction() as c:
        job = learning_call(
            reports.entry_job,
            c,
            actor["id"],
            str(identifier),
            action,
            data.revision,
            data.confirmed,
            data.use_template,
        )
    return queued(job)


@router.get("/api/daily/jobs/{identifier}")
def job(identifier: UUID, actor: Actor):
    with transaction() as c:
        item = one(
            c,
            """SELECT id,status,message,result,entry_id FROM daily_jobs
                         WHERE id=? AND owner_id=?""",
            (str(identifier), actor["id"]),
        )
        if not item:
            raise HTTPException(404, "任务不存在")
        item["result"] = json.loads(item["result"])
        return item


@router.post("/api/runner/daily/claim")
def claim(name: Runner):
    return {"job": daily_queue.claim(name)}


@router.patch("/api/runner/daily/{identifier}")
def update(identifier: UUID, data: Result, name: Runner):
    return learning_call(
        daily_queue.update,
        name,
        str(identifier),
        data.token,
        data.event,
        data.result,
        data.message,
    )
