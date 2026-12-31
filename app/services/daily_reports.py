"""Personal reports, explicit authorizations and one execution per owner/day."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from ..db import utc_now
from . import daily_calendar as calendar
from .daily_template import (
    Config,
    Document,
    Template,
    default_template,
    key,
    render_report,
)
from .intake import dump, one, public_text

LOCKED = {"writing", "uncertain", "created", "closed", "close_failed"}
EXTERNAL = {"lookup", "plan", "review", "submit", "auto", "verify", "close"}
WRITE = {"auto", "submit", "close"}


def connections(c, owner, preferred=""):
    # project_key remains a stable FK for old drafts and runner jobs. It does
    # not determine the TFS area, title or team of a new work item.
    return [
        dict(r)
        for r in c.execute(
            """SELECT p.name,p.project_key,p.simulation_mode,
                sc.key_id IS NOT NULL AS personal
            FROM projects p LEFT JOIN story_credentials sc
                ON sc.runner_id=p.runner_id AND sc.owner_id=?
            WHERE p.enabled=1
            ORDER BY p.simulation_mode,personal DESC,(p.project_key=?) DESC,p.id""",
            (owner, preferred),
        )
    ]


def route(c, owner, project_key=""):
    if project_key:
        return project_key
    preferred = profile(c, owner)["config"].get("project_key", "")
    available = connections(c, owner, preferred)
    if not available:
        raise ValueError("没有可用的填报执行器，请联系管理员")
    return available[0]["project_key"]


def project(c, project_key):
    p = one(
        c,
        "SELECT project_key,name,runner_id,simulation_mode FROM projects WHERE enabled=1 AND project_key=?",
        (project_key,),
    )
    if not p:
        raise ValueError("填报执行器不可用，请检查个人 TFS 连接")
    return p


def primary_email(c, owner):
    return (
        one(
            c,
            """SELECT coalesce((SELECT email FROM user_emails WHERE user_id=u.id
        ORDER BY is_primary DESC,id LIMIT 1),u.email) email FROM users u WHERE id=? AND active=1""",
            (owner,),
        )
        .get("email", "")
        .strip()
    )


def profile(c, owner):
    row = one(c, "SELECT * FROM daily_profiles WHERE owner_id=?", (owner,))
    return {
        "revision": row.get("revision", 0),
        "config": json.loads(row.get("config", "{}")),
        "templates": json.loads(row.get("templates", "{}")),
        "enabled": bool(row.get("enabled")),
        "approval": json.loads(row.get("approval", "{}")),
    }


def write_profile(c, owner, revision, config, templates, approval=None):
    if profile(c, owner)["revision"] != revision:
        raise RuntimeError("个人设置已变更，请刷新后重试")
    now = utc_now()
    c.execute(
        """INSERT INTO daily_profiles(owner_id,revision,config,templates,enabled,approval,updated_at)
      VALUES (?,?,?,?,?,?,?) ON CONFLICT(owner_id) DO UPDATE SET revision=excluded.revision,
      config=excluded.config,templates=excluded.templates,enabled=excluded.enabled,
      approval=excluded.approval,updated_at=excluded.updated_at""",
        (
            owner,
            revision + 1,
            dump(config),
            dump(templates),
            int(bool(approval)),
            dump(approval or {}),
            now,
        ),
    )
    audit(
        c,
        owner,
        "enabled" if approval else "settings",
        str(owner),
        {"revision": revision + 1},
    )
    return profile(c, owner)


def audit(c, owner, action, target, detail):
    c.execute(
        """INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at)
       VALUES (?,?,'daily',?,?,?)""",
        (owner, "daily." + action, target, dump(detail), utc_now()),
    )


def get_entry(c, owner, identifier):
    d = one(
        c, "SELECT * FROM daily_entries WHERE owner_id=? AND id=?", (owner, identifier)
    )
    if not d:
        raise LookupError("找不到本人的日报")
    for field in ("options", "document", "review"):
        d[field] = json.loads(d[field])
    d["job"] = (
        one(
            c,
            """SELECT id,status,kind FROM daily_jobs WHERE entry_id=?
       AND status IN ('queued','running') ORDER BY rowid DESC LIMIT 1""",
            (identifier,),
        )
        or None
    )
    d["mail"] = one(
        c,
        "SELECT status FROM daily_emails WHERE entry_id=? ORDER BY rowid DESC LIMIT 1",
        (identifier,),
    ).get("status", "")
    return d


def on_day(c, owner, day, project_key=""):
    found = one(
        c,
        """SELECT id FROM daily_entries WHERE owner_id=? AND day=? AND (?='' OR project_key=?)
           ORDER BY (item_id IS NOT NULL OR state IN ('writing','uncertain')) DESC,updated_at DESC LIMIT 1""",
        (owner, day, project_key, project_key),
    )
    return get_entry(c, owner, found["id"]) if found else None


def save_entry(c, owner, day, project_key, revision, options, raw, doc):
    if date.fromisoformat(day) > calendar.today():
        raise ValueError("不能提前填写未来日期")
    before = on_day(c, owner, day, project_key)
    project_key = (before or {}).get("project_key") or route(c, owner, project_key)
    project(c, project_key)
    now = utc_now()
    if revision != (before or {}).get("revision", 0):
        raise RuntimeError("其他页面已更新这份日报，请刷新查看")
    if before:
        if before["job"] or before["state"] in LOCKED:
            raise RuntimeError("本次填报正在处理或已提交，请先核对记录")
        identifier = before["id"]
        c.execute(
            """UPDATE daily_entries SET options=?,raw=?,document=?,review='{}',state='draft',
            revision=revision+1,message='',origin='manual',updated_at=? WHERE id=?""",
            (dump(options), raw, dump(doc), now, identifier),
        )
    else:
        identifier = str(uuid4())
        c.execute(
            """INSERT INTO daily_entries(id,owner_id,day,project_key,options,raw,document,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                identifier,
                owner,
                day,
                project_key,
                dump(options),
                raw,
                dump(doc),
                now,
                now,
            ),
        )
    return get_entry(c, owner, identifier)


def history(c, owner, month):
    items = [
        dict(r)
        for r in c.execute(
            """SELECT d.id,d.day,d.state,d.origin,d.message,d.item_id,d.item_url,d.project_key,
        p.name project,json_extract(d.options,'$.role') role,json_extract(d.options,'$.kind') kind,
        coalesce(nullif(json_extract(document,'$.title'),''),substr(d.raw,1,80)) title,
        (SELECT status FROM daily_emails e WHERE e.entry_id=d.id ORDER BY rowid DESC LIMIT 1) mail
        FROM daily_entries d JOIN projects p USING(project_key)
        WHERE d.owner_id=? AND substr(day,1,7)=? ORDER BY d.day DESC,d.updated_at DESC""",
            (owner, month),
        )
    ]
    for row in c.execute(
        """SELECT day,reason FROM daily_schedule WHERE owner_id=? AND substr(day,1,7)=?
             AND entry_id IS NULL AND NOT EXISTS (SELECT 1 FROM daily_entries d WHERE d.owner_id=? AND d.day=daily_schedule.day)""",
        (owner, month, owner),
    ):
        items.append(
            {
                "day": row["day"],
                "title": row["reason"],
                "state": "skipped",
                "origin": "auto",
            }
        )
    return sorted(items, key=lambda v: v["day"], reverse=True)


def credentials(c, owner, rid):
    credential = one(
        c,
        "SELECT envelope,key_id,revision FROM story_credentials WHERE owner_id=? AND runner_id=?",
        (owner, rid),
    )
    if not credential:
        raise ValueError("请先在个人 TFS 令牌中配置本人的 PAT")
    return credential


def template_for(settings, options, required=False):
    kind = options["kind"]
    saved = settings["templates"].get(key(options["role"], kind))
    if saved:
        return Template.model_validate(saved).validate_for(kind)
    if required:
        raise ValueError(
            "请先设置并确认当前身份和工作项类型的日报模板，包括格式和每栏数据来源"
        )
    return default_template(options["role"], kind)


def project_label(prefs, p, parent):
    if prefs["config"].get("parent") is None:
        return p["name"]
    approved = prefs["approval"].get("parent", {})
    if parent and approved.get("id") == parent and approved.get("title"):
        return approved["title"]
    return f"用户情景 #{parent}" if parent else "父级用户情景"


def material(c, owner, entry, p, template, *, automatic=False):
    o = entry["options"]
    prefs = profile(c, owner)
    context = {
        "day": entry["day"],
        "role": o["role"],
        "kind": o["kind"],
        "project": project_label(prefs, p, o["parent"]),
        "name": one(c, "SELECT display_name FROM users WHERE id=?", (owner,))[
            "display_name"
        ],
    }
    sources = {s.source for s in template.sections}
    if "input" in sources:
        context["input"] = public_text(entry["raw"])
    # An approved schedule can fill empty input sections from today's work.
    # Keep manual requests and templates with explicit fallbacks scoped as before.
    needs_records = (
        automatic
        and not context.get("input")
        and any(s.source == "input" and not s.text for s in template.sections)
    )
    if "records" in sources or needs_records:
        start = (
            datetime.fromisoformat(entry["day"])
            .replace(tzinfo=calendar.CN)
            .astimezone(UTC)
        )
        # Do not mix records from an arbitrary system used to reach the runner.
        scope, params = "p.project_key=?", (p["project_key"],)
        if prefs["config"].get("parent") is not None:
            scope = """r.work_item_id=? AND p.tfs_collection_url=(
                SELECT tfs_collection_url FROM projects WHERE project_key=?)"""
            params = (o["parent"], p["project_key"])
        records = c.execute(
            f"""SELECT r.work_item_id,r.title,r.status,r.result_summary FROM visible_delivery_requests r
            JOIN projects p ON p.id=r.project_id WHERE r.requester_id=? AND {scope}
            AND ((r.created_at>=? AND r.created_at<?) OR (r.completed_at>=? AND r.completed_at<?))
            ORDER BY r.updated_at DESC LIMIT 30""",
            (
                owner,
                *params,
                start.isoformat(),
                (start + timedelta(days=1)).isoformat(),
                start.isoformat(),
                (start + timedelta(days=1)).isoformat(),
            ),
        )
        context["records"] = "\n".join(
            public_text(f"#{r[0]} {r[1]} {r[2]} {r[3] or ''}", 400) for r in records
        )
    return {"template": template.model_dump(), "context": context}


def check_options(options):
    if not options["parent"]:
        raise ValueError("请先填写父级用户情景编号")
    if options["kind"] == "任务" and not options["activity"]:
        raise ValueError("请选择任务活动")


def queue(c, owner, kind, project_key, payload, entry=None):
    project_key = route(c, owner, project_key)
    p = project(c, project_key)
    if kind in EXTERNAL:
        if p["simulation_mode"]:
            raise ValueError("演示项目不支持 TFS 操作")
        cred = credentials(c, owner, p["runner_id"])
        payload["credential_revision"] = cred["revision"]
    if entry:
        if entry["job"]:
            raise RuntimeError("日报正在处理中，请勿重复提交")
        payload["revision"] = entry["revision"]
    identifier, now = str(uuid4()), utc_now()
    c.execute(
        """INSERT INTO daily_jobs(id,owner_id,runner_id,project_key,entry_id,kind,payload,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            identifier,
            owner,
            p["runner_id"],
            project_key,
            entry["id"] if entry else None,
            kind,
            dump(payload),
            now,
            now,
        ),
    )
    return {"id": identifier, "runner": p["runner_id"]}


def plan(c, owner, revision):
    prefs = profile(c, owner)
    if prefs["enabled"]:
        raise RuntimeError("已开启自动填报，无需重复启用")
    if prefs["revision"] != revision or not prefs["config"]:
        raise RuntimeError("请先保存个人设置")
    config = Config.model_validate(prefs["config"])
    opts = config.options().model_dump()
    template = template_for(prefs, opts, True)
    check_options(opts)
    email = primary_email(c, owner)
    if not email or "@" not in email or any(ch in email for ch in "\r\n,;"):
        raise ValueError("请先配置个人通知邮箱")
    p = project(c, config.project_key)
    sample = {
        "options": opts,
        "day": calendar.today().isoformat(),
        "raw": "",
        "id": str(uuid4()),
    }
    context = material(c, owner, sample, p, template)["context"]
    sample["document"] = render_report(template, context, preview=True)
    return queue(
        c,
        owner,
        "plan",
        config.project_key,
        {"profile_revision": revision, "sample": sample, "email": email},
    )


def enable(c, owner, plan_id, revision):
    prefs = profile(c, owner)
    job = one(
        c,
        "SELECT * FROM daily_jobs WHERE id=? AND owner_id=? AND kind='plan' AND status='completed'",
        (plan_id, owner),
    )
    if (
        not job
        or job["created_at"] < (datetime.now(UTC) - timedelta(minutes=30)).isoformat()
    ):
        raise RuntimeError("请重新预览自动填报设置")
    payload = json.loads(job["payload"])
    cred = credentials(c, owner, job["runner_id"])
    if (
        revision != prefs["revision"]
        or revision != payload["profile_revision"]
        or cred["revision"] != payload["credential_revision"]
        or primary_email(c, owner) != payload["email"]
    ):
        raise RuntimeError("设置、邮箱或凭据已变更，请重新预览")
    p = project(c, job["project_key"])
    if p["runner_id"] != job["runner_id"] or p["simulation_mode"]:
        raise RuntimeError("项目执行器已更改，请重新预览")
    review = json.loads(job["result"])["review"]
    approval = {
        "identity": review["identity"],
        "parent": review["parent"],
        "runner": job["runner_id"],
        "email": payload["email"],
        "credential_revision": cred["revision"],
        "approved_at": utc_now(),
    }
    return write_profile(
        c, owner, revision, prefs["config"], prefs["templates"], approval
    )


def entry_job(c, owner, identifier, kind, revision, confirmed, use_template):
    entry = get_entry(c, owner, identifier)
    if entry["revision"] != revision or entry["job"]:
        raise RuntimeError("日报正在处理或已更新，请刷新")
    opts = entry["options"]
    payload = {}
    if kind == "verify":
        if entry["state"] != "uncertain":
            raise RuntimeError("当前没有待核对的提交")
    elif kind == "close":
        if (
            not confirmed
            or entry["state"] != "close_failed"
            or not entry["item_id"]
            or not opts["close_task"]
        ):
            raise RuntimeError("当前没有可重试关闭的任务")
    elif entry["state"] in LOCKED:
        raise RuntimeError("已提交或等待核对，不能重复创建")
    elif kind == "organize":
        template = (
            template_for(profile(c, owner), opts, True)
            if use_template
            else default_template(opts["role"], opts["kind"])
        )
        payload = material(c, owner, entry, project(c, entry["project_key"]), template)
    elif kind in ("review", "submit"):
        check_options(opts)
        Document.model_validate(entry["document"]).checked(opts["kind"])
        if kind == "submit" and (
            not confirmed or not entry["review"] or entry["state"] != "reviewed"
        ):
            raise RuntimeError("请先核对并确认创建")
    else:
        raise ValueError("无效操作")
    return queue(c, owner, kind, entry["project_key"], payload, entry)
