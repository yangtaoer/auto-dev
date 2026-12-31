"""Administrator-only, cursor-paged activity timelines."""

from datetime import date, datetime, time, timedelta, UTC
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from . import access, audit, db
from .main import admin_user, current_user

router = APIRouter()
Admin = Annotated[dict, Depends(admin_user)]
RESULT = {"ok": "成功", "denied": "被拒绝", "failed": "失败", "recorded": "已记录"}
LEGACY = {
    "user.permissions": "调整账号权限",
    "role.menus": "调整角色菜单",
    "user.create": "创建账号",
    "user.update": "更新账号",
    "project.create": "新增项目",
    "project.update": "修改项目",
    "daily.auto_paused": "暂停自动填报",
    "daily.schedule_skipped": "跳过今日自动填报",
    "daily.scheduled": "调度自动填报",
    "model.settings_updated": "调整研发模型",
    "voice.settings_updated": "修改音色",
    "request.retry": "重试任务",
    "request.supplement": "补充任务信息",
    "request.continue": "继续执行",
    "request.cancel": "取消任务",
    "request.rollback": "回退任务",
    "project.runner_sync": "同步项目信息",
}
MODULES = {
    "user": "账号管理",
    "role": "角色菜单",
    "delivery_request": "研发任务",
    "project": "自主项目",
    "daily": "每日填报",
    "story": "需求助手",
    "platform": "研发设置",
    "runner": "执行器",
}
JOINS = """ FROM audit_logs a LEFT JOIN audit_evidence e ON e.event_id=a.id
          LEFT JOIN users u ON u.id=a.actor_id """
COLUMNS = """SELECT a.id,a.created_at,a.actor_id,a.action,a.target_type,a.target_id,
           CASE WHEN a.action IN ('user.permissions','role.menus','daily.auto_paused') THEN a.detail ELSE '{}' END AS detail,
           u.display_name,e.facts,e.object_type,e.object_id,e.result,e.category,e.focus,
           CASE WHEN e.event_id IS NULL AND a.target_type='user' THEN
             (SELECT display_name FROM users t WHERE t.id=a.target_id) END AS target_user,
           (SELECT reviewed_at FROM audit_reviews r WHERE r.event_id=a.id AND r.reviewer_id=?) AS seen """
FOCUS = "(e.focus<>'' OR (e.event_id IS NULL AND a.action IN ('user.permissions','role.menus','user.update','model.settings_updated','voice.settings_updated')))"


def project(r):
    # Never return legacy detail blobs, request bodies or a raw account record.
    facts = db.json_value(r["facts"], {})
    stamp = datetime.fromisoformat(r["created_at"]).astimezone(audit.LOCAL)
    obj = r["object_type"] or r["target_type"]
    target = (
        r["object_id"] if r["object_id"] is not None else audit.safe_id(r["target_id"])
    )
    action = r["action"]
    result = r["result"] or "recorded"
    section = MODULES.get(obj, "系统操作")
    event = dict(
        id=r["id"],
        created_at=r["created_at"],
        at=stamp.strftime("%Y-%m-%d %H:%M:%S"),
        time=stamp.strftime("%H:%M:%S"),
        actor_id=r["actor_id"],
        actor=r["display_name"] or "系统",
        role="",
        action=action,
        title=LEGACY.get(action, section + " · " + action),
        module=section,
        subject=r["target_user"] or section + (" · " + target if target else ""),
        target_type=obj,
        target_id=target,
        category=r["category"] or "history",
        result=result,
        result_text=RESULT[result],
        focus=r["focus"] or "",
        reviewed=bool(r["seen"]),
        effect="",
        summary="",
        reason="",
        client="未记录",
        ip="",
        method="",
        route="",
        code=None,
        duration=None,
        changes=[],
    )
    event.update(facts)
    if event.get("code") == 202:
        event["result_text"] = "已受理"
    if not facts:
        if action.startswith("daily."):
            event.update(
                module="每日填报", client="系统" if not r["actor_id"] else "未记录"
            )
        detail = db.json_value(r["detail"], {})
        if not isinstance(detail, dict):
            detail = {}
        if action in {"user.permissions", "role.menus"}:
            event["focus"] = "权限变更"
            if all(
                isinstance(detail.get(k), list)
                and all(isinstance(i, str) for i in detail[k])
                for k in ("previous", "disabled")
            ):
                event["changes"] = audit.permission_changes(
                    detail["previous"], detail["disabled"]
                )
        if action in {
            "user.update",
            "model.settings_updated",
            "voice.settings_updated",
        }:
            event["focus"] = "管理变更"
        if action == "daily.auto_paused":
            event.update(
                module="每日填报",
                client="系统",
                effect="收回每日填报权限时同步暂停",
                category="write",
                changes=[
                    {"label": "自动填报计划", "before": "已启用", "after": "已暂停"}
                ],
            )
    return event


def ensure(user):
    access.require(user, "audit")


@router.get("/api/admin/audit")
def audit_list(
    user: Admin,
    day: date | None = None,
    actor_id: int | None = Query(None, ge=0, le=2**63 - 1),
    target_type: str = Query("", max_length=50),
    target_id: str = Query("", max_length=96),
    q: str = Query("", max_length=80),
    before: int | None = Query(None, gt=0, le=2**63 - 1),
    limit: int = Query(60, ge=1, le=120),
    hour: int | None = Query(None, ge=0, le=23),
    mode: Literal["all", "focus"] = "all",
    kind: Literal[
        "",
        "read",
        "write",
        "access",
        "auth",
        "download",
        "failed",
        "denied",
        "sync",
        "history",
    ] = "",
    client: Literal["", "网页端", "桌面端", "移动端", "执行器", "系统"] = "",
    include_sync: bool = False,
    unread: bool = False,
):
    ensure(user)
    day = day or datetime.now(audit.LOCAL).date()
    if not 1970 <= day.year <= 9998:
        raise HTTPException(422, "日期超出审计范围")
    start = datetime.combine(day, time.min, tzinfo=audit.LOCAL).astimezone(UTC)
    end = start + timedelta(days=1)
    where = ["a.created_at>=? AND a.created_at<?"]
    args = [start.isoformat(), end.isoformat()]

    def add(condition, *values):
        where.append(condition)
        args.extend(values)

    if actor_id is not None:
        if actor_id == 0:
            add("a.actor_id IS NULL")
        else:
            add("a.actor_id=?", actor_id)
    if bool(target_type) != bool(target_id):
        raise HTTPException(422, "请同时选择对象类型和编号")
    if target_id:
        add(
            "coalesce(e.object_type,a.target_type)=? AND coalesce(e.object_id,a.target_id)=?",
            target_type,
            target_id,
        )
    if mode == "focus":
        add(FOCUS)
    if unread:
        add(
            "NOT EXISTS(SELECT 1 FROM audit_reviews r WHERE r.event_id=a.id AND r.reviewer_id=?)",
            user["id"],
        )
    if kind:
        add("coalesce(e.category,'history')=?", kind)
    elif not include_sync and not target_id and not q.strip():
        add("coalesce(e.category,'')!='sync'")
    if client:
        add(
            "coalesce(json_extract(e.facts,'$.client'),CASE WHEN a.actor_id IS NULL THEN '系统' END)=?",
            client,
        )
    if q.strip():
        needle = q.strip().lower()
        add(
            """(instr(lower(e.keywords),?) OR instr(lower(u.display_name),?) OR instr(lower(u.username),?)
              OR instr(lower(a.action),?) OR CAST(a.id AS TEXT)=?
              OR (e.event_id IS NULL AND instr(lower(a.target_id),?)))""",
            needle,
            needle,
            needle,
            needle,
            needle.lstrip("#"),
            needle,
        )
    from contextlib import closing

    with closing(db.connect()) as c:
        c.execute("BEGIN")

        def rows(sql, prefix=(), suffix=""):
            return c.execute(
                sql + JOINS + " WHERE " + " AND ".join(where) + suffix, (*prefix, *args)
            ).fetchall()

        histogram = [0] * 24
        quarters = [0] * 96
        for r in rows(
            """SELECT CAST(strftime('%H',a.created_at,'+8 hours') AS INT)*4
                    + CAST(strftime('%M',a.created_at) AS INT)/15 AS slot, count(*) AS n""",
            suffix=" GROUP BY slot",
        ):
            if r["slot"] is not None:
                histogram[r["slot"] // 4] += r["n"]
                quarters[r["slot"]] = r["n"]
        if hour is not None:
            add(
                "a.created_at>=? AND a.created_at<?",
                (start + timedelta(hours=hour)).isoformat(),
                (start + timedelta(hours=hour + 1)).isoformat(),
            )
        if before:
            edge = c.execute(
                "SELECT created_at FROM audit_logs WHERE id=?", (before,)
            ).fetchone()
            if not edge:
                raise HTTPException(422, "分页位置无效")
            add("(a.created_at,a.id)<(?,?)", edge["created_at"], before)
        found = rows(
            COLUMNS,
            (user["id"],),
            f" ORDER BY a.created_at DESC,a.id DESC LIMIT {limit + 1}",
        )
        people = [
            dict(x)
            for x in c.execute(
                """SELECT u.id,u.display_name AS name,u.role,u.active,count(a.id) AS n
            FROM users u LEFT JOIN audit_logs a ON a.actor_id=u.id AND a.created_at>=? AND a.created_at<?
            AND NOT EXISTS(SELECT 1 FROM audit_evidence b WHERE b.event_id=a.id AND b.category='sync')
            GROUP BY u.id ORDER BY n DESC,u.active DESC,u.id""",
                (start.isoformat(), end.isoformat()),
            )
        ]
    audit.note(
        summary=f"{day} · {'重点操作' if mode == 'focus' else '操作轨迹'}"
        + (" · 已限定人员" if actor_id is not None else "")
        + (" · 已检索" if q else "")
    )
    return dict(
        day=day.isoformat(),
        items=[project(r) for r in found[:limit]],
        people=people,
        total=sum(histogram) if hour is None else histogram[hour],
        histogram=histogram,
        quarters=quarters,
        next=found[limit - 1]["id"] if len(found) > limit else None,
    )


@router.get("/api/admin/audit/{event_id}")
def audit_item(event_id: int, user: Admin):
    ensure(user)
    if not 0 < event_id < 2**63:
        raise HTTPException(404, "未找到记录")
    record = db.row(COLUMNS + JOINS + " WHERE a.id=?", (user["id"], event_id))
    if not record:
        raise HTTPException(404, "未找到记录")
    return {"item": project(record)}


class Review(BaseModel, extra="forbid"):
    ids: list[Annotated[int, Field(gt=0, le=2**63 - 1)]] = Field(
        min_length=1, max_length=120
    )


@router.post("/api/admin/audit/review")
def review(body: Review, user: Admin):
    ensure(user)
    ids = sorted(set(body.ids))
    with db.transaction() as c:
        c.execute("BEGIN IMMEDIATE")
        params = ",".join("?" for _ in ids)
        if c.execute(
            f"SELECT count(*) FROM audit_logs WHERE id IN ({params})", ids
        ).fetchone()[0] != len(ids):
            raise HTTPException(404, "记录不存在")
        now = db.utc_now()
        c.executemany(
            "INSERT OR IGNORE INTO audit_reviews(event_id,reviewer_id,reviewed_at) VALUES(?,?,?)",
            [(i, user["id"], now) for i in ids],
        )
    audit.note(
        subject=f"{len(ids)} 条记录",
        summary="记录编号 " + ", ".join(map(str, ids)),
        object=("audit", str(ids[0])),
    )
    return {"ids": ids}


class WorkspaceEvent(BaseModel, extra="forbid"):
    view: str = Field(max_length=36)
    target: int | None = Field(None, ge=1, le=2**63 - 1)
    operation: Literal["open", "search", "expand", "preview", "filter"] = "open"


@router.post("/api/me/workspace-event")
def workspace_event(body: WorkspaceEvent, user: Annotated[dict, Depends(current_user)]):
    # A purely client-side interaction is always identified as such.
    if body.view not in access.MENUS:
        raise HTTPException(422, "无效的菜单")
    access.require(user, body.view)
    verb = {
        "open": "打开",
        "search": "搜索",
        "expand": "展开",
        "preview": "预览",
        "filter": "筛选",
    }[body.operation]
    audit.note(view=body.view, title=verb + access.MENUS[body.view], summary="界面操作")
    if body.target and body.view in {"users", "projects"}:
        kind = "user" if body.view == "users" else "project"
        audit.note(
            object=(kind, str(body.target)),
            title="查看账号详情" if kind == "user" else "查看项目详情",
        )
    return {"ok": True}
