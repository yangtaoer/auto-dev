"""Request attribution for HTTP and voice, sharing the existing business audit trail.

Only route templates, allowlisted identifiers and explicitly projected fields are
persisted. Never serialize request/response bodies, raw URLs, headers or exceptions.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import time
from contextvars import ContextVar
from datetime import timezone, timedelta

import anyio
from starlette.requests import HTTPConnection

LOCAL = timezone(timedelta(hours=8))
LOG = logging.getLogger(__name__)
_current: ContextVar[dict | None] = ContextVar("audit_capture", default=None)


def note(**fields):
    ctx = _current.get()
    if ctx is not None:
        ctx.update(fields)


def identify(user):
    note(actor=user["id"], actor_name=user["display_name"], role=user["role"])


def observe(conn):
    """Observe domain records on this connection only, without diffing global IDs."""
    ctx = _current.get()
    if ctx is None or not ctx["observe"]:
        return None
    ids = []
    conn.create_function("remember_audit", 1, ids.append)
    conn.execute("""CREATE TEMP TRIGGER remember_business_audit AFTER INSERT ON main.audit_logs
                    BEGIN SELECT remember_audit(NEW.id); END""")
    return ids


def committed(ids):
    if ids:
        _current.get()["ids"].extend(ids)


def changes(before, after, labels):
    def show(value):
        if isinstance(value, bool) or type(value) is int and value in {0, 1}:
            return "开启" if value else "关闭"
        return {"admin": "管理员", "pm": "项目经理"}.get(
            str(value), str(value or "未设置")[:72]
        )

    return [
        {"label": label, "before": show(before.get(key)), "after": show(after[key])}
        for key, label in labels.items()
        if key in after and before.get(key) != after[key]
    ]


def paused(c, owner, actor, role=""):
    """The pause occurs in the same transaction as the permission change."""
    from .db import utc_now

    c.execute(
        """INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at)
        VALUES(NULL,'daily.auto_paused','user',?,?,?)""",
        (str(owner), json.dumps({"by": actor, "role": role}), utc_now()),
    )


def permission_changes(old, new):
    from .access import FEATURES

    old, new = set(old), set(new)
    return [
        {
            "label": FEATURES[k][0],
            "before": "禁止使用" if k in old else "允许使用",
            "after": "禁止使用" if k in new else "允许使用",
        }
        for k in sorted((old ^ new) & FEATURES.keys())
    ]


# Names come from registered endpoints, never client input.
ACTIONS = {
    "home": "打开工作台",
    "mobile_page": "打开移动工作台",
    "login": "登录系统",
    "desktop_login": "登录系统",
    "mobile_login": "登录系统",
    "logout": "退出登录",
    "me": "查看个人信息",
    "mobile_session": "校验移动会话",
    "desktop_pulse": "同步桌面状态",
    "dashboard": "查看任务总览",
    "mobile_tasks": "查看任务列表",
    "get_appearance": "查看主题外观",
    "save_appearance": "修改主题外观",
    "theme_catalog": "浏览主题",
    "delivery_records": "查看交付记录",
    "admin_analytics": "查看统计看板",
    "list_projects": "查看项目列表",
    "mobile_projects": "查看项目列表",
    "create_project": "新增项目",
    "update_project": "修改项目",
    "read_role_menus": "查看角色菜单",
    "write_role_menus": "调整角色菜单",
    "read_permissions": "查看账号权限",
    "write_permissions": "调整账号权限",
    "list_users": "查看账号列表",
    "create_user": "创建账号",
    "update_user": "修改账号",
    "notification_recipients": "查看通知人员",
    "mobile_submission_options": "查看任务选项",
    "submit_request": "发起任务",
    "mobile_submit": "发起任务",
    "get_request_intake": "查看识别进度",
    "get_request": "查看任务详情",
    "mobile_task": "查看任务详情",
    "get_followups": "查看任务追问",
    "submit_followup": "提交追问",
    "get_request_acceptance": "查看验收",
    "preview_request_acceptance": "预览验收",
    "submit_request_acceptance": "提交验收反馈",
    "repair_request_acceptance": "发起修复",
    "assign_request_acceptance": "调整验收人",
    "list_project_experiences": "浏览项目经验",
    "get_project_experience": "查看经验详情",
    "update_project_experience": "变更经验状态",
    "start_devcore_watch": "打开实时输出",
    "stop_devcore_watch": "关闭实时输出",
    "poll_devcore_watch": "读取实时输出",
    "retry_request": "重试任务",
    "retry_analysis_sync": "重试报告同步",
    "recover_request_stage": "恢复任务阶段",
    "restart_request": "重新开始任务",
    "rollback_request": "回退需求",
    "supplement_request": "补充信息",
    "continue_waiting_approval_request": "继续执行",
    "cancel_request": "取消任务",
    "simulate_merge": "模拟合并",
    "download_artifact": "下载交付物",
    "request_diagram": "生成业务逻辑图",
    "voice_info": "读取语音配置",
    "voice_settings": "查看音色",
    "save_voice": "修改音色",
    "play_voice": "播放语音",
    "read_response": "朗读回复",
    "live_dictation": "实时听写",
    "transcribe_voice": "语音转写",
    "get_model_settings": "查看模型设置",
    "set_model_settings": "修改模型设置",
    "read_pat": "查看个人凭据状态",
    "save_pat": "设置个人凭据",
    "review_conversations": "查看审阅列表",
    "review_conversation": "审阅需求会话",
    "review_detail": "审阅问答",
    "conversations": "查看会话列表",
    "create_group": "新建会话组",
    "page": "打开系统问答",
    "send": "发送提问",
    "action": "处理问答结果",
    "upload": "上传附件",
    "remove": "删除附件",
    "start": "新建需求草稿",
    "submit": "提交需求任务",
    "stop": "停止生成",
    "stream": "查看生成进度",
    "index": "查看需求列表",
    "identify": "识别项目",
    "identify_material": "识别需求材料",
    "queue": "发起系统发版",
    "queue_batch": "批量发版",
    "library": "浏览共享技能",
    "request_skill": "生成技能",
    "publish": "发布技能",
    "designs": "查看创意工坊",
    "design": "查看作品",
    "conversation": "查看创作过程",
    "reference": "上传参考图",
    "design_round": "发起创作",
    "design_action": "操作作品",
    "retry_job": "重试生成",
    "usage": "查看主题使用情况",
    "preview": "预览主题",
    "preference": "修改提醒偏好",
    "history": "查看填报历史",
    "calendar": "生成工作日历",
    "save_profile": "修改填报配置",
    "save_template": "保存填报模板",
    "parse": "解析填报内容",
    "lookup": "查找工作项",
    "plan": "生成填报计划",
    "enable": "启用自动填报",
    "pause": "暂停自动填报",
    "save": "保存日报",
    "entry": "查看日报",
    "act": "处理日报",
    "job": "查看处理进度",
    "audit_list": "浏览审计日志",
    "audit_item": "查看审计证据",
    "review": "标记审计已阅",
    "workspace_event": "切换工作区",
}
AREAS = {
    "users": ("账号管理", "user"),
    "roles": ("角色菜单", "role"),
    "projects": ("自主项目", "project"),
    "system-releases": ("系统发版", "release"),
    "requests": ("研发任务", "delivery_request"),
    "tasks": ("研发任务", "delivery_request"),
    "intakes": ("任务识别", "intake"),
    "delivery-records": ("交付记录", "delivery"),
    "artifacts": ("交付物", "artifact"),
    "daily": ("每日填报", "daily"),
    "stories": ("需求助手", "story"),
    "requirements": ("需求助手", "story"),
    "project-qa": ("系统问答", "conversation"),
    "workshop": ("创意工坊", "design"),
    "shared-skills": ("技能共享", "skill"),
    "project-experiences": ("项目经验", "experience"),
    "admin": ("平台管理", "platform"),
    "analytics": ("统计看板", "analytics"),
    "audit": ("审计日志", "audit"),
    "voice": ("语音", "voice"),
    "model-settings": ("研发设置", "platform"),
    "voice-settings": ("研发设置", "platform"),
    "me": ("个人设置", "account"),
    "ui": ("主题外观", "theme"),
    "dashboard": ("任务总览", "dashboard"),
    "auth": ("登录与会话", "user"),
    "login": ("登录与会话", "user"),
}
NAMES = {
    "system-releases": {"workspace": "查看发版记录", "detail": "查看发版详情"},
    "workshop": {"create": "新建作品", "asset": "查看作品资源"},
    "stories": {"detail": "查看需求草稿", "edit": "编辑需求草稿"},
    "project-qa": {"create": "创建会话", "edit": "编辑会话", "detail": "查看会话"},
    "daily": {"dashboard": "查看每日填报", "preview": "预览填报模板"},
    "shared-skills": {"remove": "移除共享技能"},
    "requirements": {"workspace": "打开需求助手"},
}
CLIENTS = ("网页端", "移动端", "桌面端", "执行器")
LOGIN = {"login", "mobile_login", "desktop_login"}


def safe_id(raw):
    value = str(raw or "")
    if re.fullmatch(
        r"(?:\d{1,20}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|[0-9a-fA-F]{32}|admin|pm)",
        value,
    ):
        return value
    return ""


def describe(ctx, scope, code, business):
    from .access import FEATURES, MENUS

    http = HTTPConnection(scope)
    name = getattr(scope.get("endpoint"), "__name__", "")
    route = getattr(scope.get("route"), "path", "") or ""
    method = scope.get("method", "WS")
    params = scope.get("path_params", {})
    parts = [
        p
        for p in route.split("/")
        if p not in {"", "api", "mobile", "desktop", "admin", "runner"}
    ]
    area = parts[0] if parts else ""
    section, obj = AREAS.get(area, ("工作台", "workspace"))
    default = {
        "GET": "查看",
        "PATCH": "修改",
        "PUT": "更新",
        "POST": "提交",
        "DELETE": "删除",
    }.get(method, "访问")
    title = NAMES.get(area, {}).get(name, ACTIONS.get(name, default + section))
    oid = next(
        (
            safe_id(v)
            for k, v in params.items()
            if k not in {"kind", "action"} and safe_id(v)
        ),
        "",
    )
    if business:
        obj = business["target_type"]
        oid = safe_id(business["target_id"]) or oid
    actor = ctx.get("actor")
    action = name or "unmatched"
    category = "read" if method in {"GET", "HEAD"} else "write"
    subject = ctx.get("subject", "")
    if name in LOGIN or name == "logout":
        category, obj, oid, action = (
            "auth",
            "user",
            str(ctx.get("login_target") or actor or ""),
            "auth." + ("logout" if name == "logout" else "login"),
        )
    elif name in {"home", "mobile_page", "workspace_event"}:
        view = ctx.get("view") or http.query_params.get("view", "")
        if view in MENUS:
            title, section, obj, oid = "打开" + MENUS[view], MENUS[view], "menu", view
            subject = "" if ctx.get("object") else section
            area = view
        if name == "workspace_event":
            category = "read"
            title = ctx.get("title", title)
    elif name == "download_artifact":
        if http.query_params.get("preview", "").lower() in {"true", "1", "on", "yes"}:
            title = "预览交付物"
        else:
            category = "download"
    elif name == "save_pat" and method == "DELETE":
        title = "删除个人凭据"
    elif name in {"delivery_records", "list_project_experiences", "audit_list"} and any(
        http.query_params.get(k) for k in ("keyword", "q", "search")
    ):
        title = "搜索" + section
    elif name == "act":
        title = {
            "submit": "提交日报",
            "organize": "整理日报",
            "review": "审核日报",
            "verify": "核实日报",
            "close": "关闭日报",
        }.get(params.get("action"), title)
    elif name == "mobile_task" and params.get("kind") == "intake":
        obj = "intake"
    if ctx.get("work_item"):
        subject = "需求 #" + str(ctx["work_item"])
    if ctx.get("object"):
        obj, oid = ctx["object"]
    if oid and obj == "delivery_request" and not ctx.get("work_item"):
        from .db import row

        task = row("SELECT work_item_id FROM delivery_requests WHERE id=?", (oid,))
        if task:
            subject = "需求 #" + str(task["work_item_id"])
    if obj == "platform" and area in {"model-settings", "voice-settings"} and not oid:
        oid = "codex" if area == "model-settings" else "voice"
    # Blocked daily access and the system action use the affected account as their object.
    feature = ctx.get("denied_feature")
    if feature in FEATURES:
        section = FEATURES[feature][0]
        if actor:
            obj, oid = "user", str(actor)
    if area == "me" and not oid and actor:
        obj, oid = "user", str(actor)
    if obj == "daily" and not oid:
        oid = str(actor or "")
    if obj == "user" and oid and not safe_id(oid):
        oid = ""
    if not subject and obj == "user" and oid.isdigit():
        from .db import row

        target = row("SELECT display_name FROM users WHERE id=?", (oid,))
        if target:
            subject = target["display_name"]
    if not subject and obj == "project" and oid.isdigit():
        from .db import row

        project = row("SELECT name FROM projects WHERE id=?", (oid,))
        if project:
            subject = project["name"]
    if name in LOGIN and not actor:
        subject = subject if oid else "未验证账号"
    if not subject:
        subject = {"admin": "管理员", "pm": "项目经理"}.get(
            oid, section + (" · " + oid if oid else "")
        )
    if (
        route.startswith("/api/runner/")
        or area == "audit"
        or name
        in {
            "desktop_update",
            "mobile_update",
            "desktop_pulse",
            "mobile_session",
            "poll_devcore_watch",
            "me",
            "theme_catalog",
            "get_appearance",
        }
        or (
            name in {"dashboard", "mobile_tasks", "delivery_records"}
            and (
                http.query_params.get("compact")
                or http.query_params.get("statistics_only")
            )
            and not http.query_params.get("keyword")
        )
    ):
        category = "sync" if name != "review" else "write"
    if (
        area in {"users", "roles", "model-settings", "voice-settings"}
        and method != "GET"
        and name != "workspace_event"
    ):
        category = "access"
    result = (
        "denied"
        if code == 403 or feature
        else "failed"
        if code >= 400 or code == 0
        else "ok"
    )
    focus = ""
    if result != "ok":
        focus = (
            "登录失败"
            if name in LOGIN
            else "访问被拒"
            if result == "denied"
            else "操作失败"
        )
    elif category == "access":
        focus = (
            "权限变更"
            if name in {"write_permissions", "write_role_menus"}
            else "管理变更"
        )
    elif (
        name in {"queue_batch", "rollback_request", "cancel_request", "queue"}
        or method == "DELETE"
    ):
        focus = title
    ua = http.headers.get("user-agent", "")
    client = (
        "执行器"
        if route.startswith("/api/runner/")
        else "桌面端"
        if "/desktop/" in route or "AutoDev-Workspace/" in ua
        else "移动端"
        if "/mobile/" in route
        or re.search("Android|iPhone|iPad|AutoDevNative/", ua)
        or http.headers.get("referer", "").split("?", 1)[0].endswith("/mobile/")
        else "网页端"
    )
    try:
        ip = str(ipaddress.ip_address(http.client.host)) if http.client else ""
    except ValueError:
        ip = ""
    reason = ""
    if result != "ok":
        reason = (
            "未开放「" + section + "」"
            if feature
            else {
                400: "请求不符合要求",
                401: "账号验证失败" if name in LOGIN else "登录状态无效",
                403: "无权执行此操作",
                404: "未找到对象",
                409: "当前状态不允许操作",
                422: "参数校验失败",
                429: "操作过于频繁",
            }.get(code, "操作未完成")
        )
    if result == "ok" and ctx.get("title"):
        title = ctx["title"]
    if feature or code == 403:
        category = "denied"
    elif result == "failed":
        category = "failed"
    facts = dict(
        actor=ctx.get("actor_name")
        or (
            "未验证用户"
            if name in LOGIN or not actor and code in (401, 403)
            else client
            if client == "执行器"
            else "未登录"
        ),
        role=ctx.get("role", ""),
        module=section,
        title=title,
        subject=subject,
        method=method,
        route=route,
        code=code,
        client=client,
        ip=ip,
        duration=round((time.monotonic() - ctx["started"]) * 1000),
        reason=reason,
        changes=ctx.get("changes", []) if result == "ok" else [],
        effect=ctx.get("effect", "") if result == "ok" else "",
        summary=ctx.get("summary", ""),
    )
    return action, obj, str(oid), category, result, focus, facts


def persist(ctx, scope, code):
    from .db import transaction, utc_now

    ctx["observe"] = False
    with transaction() as c:
        records = []
        for eid in ctx["ids"]:
            record = c.execute(
                "SELECT * FROM audit_logs WHERE id=? AND actor_id IS ?",
                (eid, ctx.get("actor")),
            ).fetchone()
            if record:
                records.append(record)
        for event in records or [None]:
            action, obj, oid, kind, result, focus, facts = describe(
                ctx, scope, code, event
            )
            if event:
                eid = event["id"]
            else:
                eid = c.execute(
                    """INSERT INTO audit_logs(actor_id,action,target_type,target_id,created_at)
                         VALUES(?,?,?,?,?)""",
                    (ctx.get("actor"), action, obj, oid, utc_now()),
                ).lastrowid
            keywords = " ".join(
                [
                    facts[k]
                    for k in (
                        "actor",
                        "title",
                        "module",
                        "subject",
                        "client",
                        "ip",
                        "effect",
                        "reason",
                        "summary",
                    )
                ]
                + [obj, oid, focus]
                + [v["label"] for v in facts["changes"]]
            )
            c.execute(
                """INSERT INTO audit_evidence(event_id,object_type,object_id,category,result,focus,keywords,facts)
                         VALUES(?,?,?,?,?,?,?,?)""",
                (
                    eid,
                    obj,
                    oid,
                    kind,
                    result,
                    focus,
                    keywords,
                    json.dumps(facts, ensure_ascii=False, separators=(",", ":")),
                ),
            )


class AuditMiddleware:
    """Track matched business requests, including dependency rejections and WebSockets."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        method = scope.get("method", "WS")
        if (
            scope["type"] not in {"http", "websocket"}
            or method == "OPTIONS"
            or not (
                path.startswith("/api/")
                or path in {"/", "/requirements", "/project-qa", "/mobile/"}
            )
            or (
                path in {"/api/desktop/update", "/api/mobile/update"}
                and not HTTPConnection(scope).cookies.get("autodev_session")
            )
            or (
                path.startswith("/api/runner/")
                and (
                    method == "GET"
                    or path.endswith(
                        ("/heartbeat", "/claim", "/events", "/poll", "/model-config")
                    )
                )
            )
        ):
            return await self.app(scope, receive, send)
        ctx = {
            "ids": [],
            "started": time.monotonic(),
            "observe": method not in {"GET", "HEAD", "WS"},
        }
        token = _current.set(ctx)
        saved = False

        async def finish(code):
            nonlocal saved
            if saved:
                return
            saved = True
            try:
                from .db import get_session_user

                with anyio.CancelScope(shield=True):
                    if (
                        not ctx.get("actor")
                        and getattr(scope.get("endpoint"), "__name__", "") not in LOGIN
                    ):
                        cookie = HTTPConnection(scope).cookies.get("autodev_session")
                        if cookie:
                            await anyio.to_thread.run_sync(get_session_user, cookie)
                    if not ctx.get("actor") and (
                        not scope.get("endpoint")
                        or path
                        in {
                            "/",
                            "/mobile/",
                            "/requirements",
                            "/project-qa",
                            "/api/ui/themes",
                        }
                    ):
                        return
                    await anyio.to_thread.run_sync(persist, ctx, scope, code)
            except Exception:
                LOG.exception(
                    "Could not append audit evidence for %s",
                    getattr(scope.get("route"), "path", "unmatched"),
                )

        async def track(message):
            if message["type"] in {
                "http.response.start",
                "websocket.http.response.start",
            }:
                if path.startswith("/api/admin/audit"):
                    message["headers"] = [
                        (k, v)
                        for k, v in message.get("headers", [])
                        if k.lower() != b"cache-control"
                    ] + [(b"cache-control", b"private, no-store")]
                await finish(message["status"])
            elif message["type"] in {"websocket.accept", "websocket.close"}:
                await finish(101 if message["type"] == "websocket.accept" else 403)
            await send(message)

        try:
            await self.app(scope, receive, track)
        except BaseException:
            await finish(500)
            raise
        finally:
            _current.reset(token)
