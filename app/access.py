"""Role menus and personal restrictions can only remove existing rights.

All clients share the same policy. Old accounts inherit their former role without
backfilling customer data. Every request resolves the latest user row.
"""

from __future__ import annotations

import json
from fastapi import HTTPException

from . import audit
from pydantic import BaseModel, Field

FEATURES = {
    "dashboard": ("任务总览", "研发交付"),
    "requests": ("交付记录", "研发交付"),
    "submit": ("发起任务与重试", "研发交付"),
    "system-releases": ("系统发版", "研发交付"),
    "requirements": ("需求助手", "研发交付"),
    "daily": ("每日填报", "研发交付"),
    "project-qa": ("系统问答", "研发交付"),
    "projects": ("自主项目与支持项目", "研发交付"),
    "experiences": ("项目经验", "运营与管理"),
    "analytics": ("统计看板", "运营与管理"),
    "users": ("账号与权限管理", "运营与管理"),
    "audit": ("审计日志", "运营与管理"),
    "models": ("研发设置", "运营与管理"),
    "story-review": ("需求审阅", "运营与管理"),
    "qa-review": ("问答审阅", "运营与管理"),
    "workshop": ("创意工坊", "壁纸与工坊"),
    "wallpaper": ("预览与应用壁纸", "壁纸与工坊"),
    "design": ("创作、上传与制作", "壁纸与工坊"),
    "publish": ("上线个人壁纸", "壁纸与工坊"),
    "share": ("公开壁纸", "壁纸与工坊"),
    "recommend": ("发送推荐邮件", "壁纸与工坊"),
    "skills": ("浏览共享技能", "技能共享"),
    "skill-share": ("生成和分享技能", "技能共享"),
    "skill-moderate": ("移除他人分享的技能", "技能共享"),
}
ADMIN = {
    "users",
    "audit",
    "analytics",
    "experiences",
    "models",
    "story-review",
    "qa-review",
    "skill-moderate",
}
PARENT = {
    "story-review": "requirements",
    "qa-review": "project-qa",
    "design": "workshop",
    "publish": "workshop",
    "share": "workshop",
    "recommend": "workshop",
    "skill-share": "skills",
    "skill-moderate": "skills",
}
WORK_ACTIONS = {
    "approve_design": "design",
    "production": "design",
    "design": "design",
    "publish": "publish",
    "share": "share",
    "recommend": "recommend",
}
MOBILE = {
    "intake": "requirements",
    "release": "system-releases",
    "qa": "project-qa",
    "task": "tasks",
}
PREFIX = {
    "/api/daily": "daily",
    "/api/stories/review": "story-review",
    "/api/stories": "requirements",
    "/api/project-qa/review": "qa-review",
    "/api/project-qa": "project-qa",
    "/api/admin/analytics": "analytics",
    "/api/admin/audit": "audit",
    "/api/admin/project-experiences": "experiences",
    "/api/admin/model-settings": "models",
    "/api/admin/voice-settings": "models",
    "/api/users": "users",
    "/api/admin/roles": "users",
    "/api/projects": "projects",
    "/api/mobile/projects": "projects",
    "/api/system-releases": "system-releases",
    "/api/delivery-records": "requests",
    "/api/dashboard": "dashboard",
    "/api/notification-recipients": "submit",
    "/api/mobile/submission-options": "submit",
    "/api/requests": "tasks",
    "/api/intakes": "tasks",
    "/api/artifacts": "tasks",
    "/api/mobile/tasks": "dashboard",
    "/api/shared-skills": "skills",
    "/api/workshop/usage/preview": "wallpaper",
    "/api/workshop": "workshop",
}


class Change(BaseModel, extra="forbid"):
    disabled: list[str] = Field(max_length=len(FEATURES))
    revision: int = Field(ge=0)


def denied(user):
    value = user.get("disabled_features") or "[]"
    try:
        keys = json.loads(value)
        if isinstance(keys, list) and all(isinstance(k, str) for k in keys):
            return set(keys) & FEATURES.keys()
    except (ValueError, TypeError):
        pass
    return set(FEATURES)


# Only navigation roots are role-configurable. Existing account permissions
# still govern the operations below each root. Account management itself is
# retained for administrators so they can always restore a hidden menu.
ROLE_NAMES = {"admin": "管理员", "pm": "项目经理"}
MENUS = {
    "dashboard": "任务总览",
    "requests": "交付记录",
    "system-releases": "系统发版",
    "requirements": "需求助手",
    "daily": "每日填报",
    "project-qa": "系统问答",
    "projects": "自主项目",
    "experiences": "项目经验",
    "analytics": "统计看板",
    "users": "账号管理",
    "audit": "审计日志",
    "models": "研发设置",
    "workshop": "创意工坊",
    "skills": "技能共享",
    "submit": "发起任务",
    "wallpaper": "主题外观",
}


def menu_keys(role):
    if role not in ROLE_NAMES:
        raise HTTPException(404, "未找到该角色。")
    return [k for k in MENUS if role == "admin" or k not in ADMIN]


def role_hidden(user):
    # Sessions and listings already include this column. Raw user records
    # (for example the login response) must resolve the same policy.
    if "role_hidden" in user:
        data = user["role_hidden"]
    else:
        from .db import row

        policy = row("SELECT disabled FROM role_menus WHERE role=?", (user["role"],))
        data = policy["disabled"] if policy else None
    return denied({"disabled_features": data}) & (MENUS.keys() - {"users"})


def role_blocks(user):
    hidden = role_hidden(user)
    return hidden | {child for child, parent in PARENT.items() if parent in hidden}


def can_manage_roles(actor):
    # Role restrictions apply to this admin's own work, but don't remove
    # the ability to restore the role. Delegated account managers cannot
    # edit a whole role or lift their individual restrictions.
    return actor["role"] == "admin" and not denied(actor)


def _policy(c, role):
    keys = menu_keys(role)
    saved = c.execute(
        "SELECT revision,disabled FROM role_menus WHERE role=?", (role,)
    ).fetchone()
    hidden = role_hidden({"role_hidden": saved["disabled"] if saved else None})
    count = c.execute("SELECT count(*) FROM users WHERE role=?", (role,)).fetchone()[0]
    items = []
    for key in keys:
        label = "支持项目" if key == "projects" and role == "pm" else MENUS[key]
        group = "常用入口" if key in {"submit", "wallpaper"} else FEATURES[key][1]
        items.append(
            dict(
                key=key,
                label=label,
                group=group,
                enabled=key not in hidden,
                locked=key == "users",
            )
        )
    return dict(
        role=role,
        name=ROLE_NAMES[role],
        count=count,
        revision=saved["revision"] if saved else 0,
        items=items,
    )


def _manager(c, actor_id):
    row = c.execute(
        "SELECT * FROM users WHERE id=? AND active=1", (actor_id,)
    ).fetchone()
    if not row or not can_manage_roles(dict(row)):
        raise HTTPException(403, "请由权限完整的管理员设置角色菜单。")


def role_policy(actor, role, change=None):
    from .db import transaction, utc_now

    with transaction() as c:
        c.execute("BEGIN IMMEDIATE" if change is not None else "BEGIN")
        _manager(c, actor["id"])
        policy = _policy(c, role)
        if change is None:
            return policy
        if change.revision != policy["revision"]:
            raise HTTPException(409, "角色菜单已变更，请重新打开后再保存。")
        choices = {item["key"] for item in policy["items"] if not item["locked"]}
        after = set(change.disabled)
        if after - choices or len(after) != len(change.disabled):
            raise HTTPException(422, "包含不可隐藏的菜单或该角色不支持的选项。")
        before = {item["key"] for item in policy["items"] if not item["enabled"]}
        if after == before:
            return policy
        now = utc_now()
        c.execute(
            """INSERT INTO role_menus(role,disabled,revision,updated_at) VALUES(?,?,1,?)
               ON CONFLICT(role) DO UPDATE SET disabled=excluded.disabled,
                   revision=role_menus.revision+1,updated_at=excluded.updated_at""",
            (role, json.dumps(sorted(after)), now),
        )
        # Invalidate already open clients and stale per-user editors without
        # rewriting a single personal permission bit.
        c.execute(
            "UPDATE users SET permission_revision=permission_revision+1 WHERE role=?",
            (role,),
        )
        audit.note(changes=audit.permission_changes(before, after), summary=f"涉及 {policy['count']} 个账号")
        if "daily" in after - before:
            affected = c.execute("SELECT owner_id FROM daily_profiles WHERE enabled=1 AND owner_id IN (SELECT id FROM users WHERE role=?)", (role,)).fetchall()
            for account in affected:
                audit.paused(c, account["owner_id"], actor["id"], role)
            if affected:
                audit.note(effect=f"同步暂停 {len(affected)} 个自动填报计划")
            c.execute(
                """UPDATE daily_profiles SET enabled=0,approval='{}',revision=revision+1
                         WHERE owner_id IN (SELECT id FROM users WHERE role=?)""",
                (role,),
            )
        c.execute(
            """INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at)
               VALUES(?,?,?,?,?,?)""",
            (
                actor["id"],
                "role.menus",
                "role",
                role,
                json.dumps(
                    {
                        "previous": sorted(before),
                        "disabled": sorted(after),
                        "accounts": policy["count"],
                        "revision": policy["revision"] + 1,
                    }
                ),
                now,
            ),
        )
        return _policy(c, role)


def capabilities(user):
    if isinstance(user.get("permissions"), dict):
        return user["permissions"]
    excluded = denied(user) | role_hidden(user)
    admin = user.get("role") == "admin"
    return {
        key: key not in excluded
        and (admin or key not in ADMIN)
        and PARENT.get(key) not in excluded
        for key in FEATURES
    }


def allowed(user, key):
    if not user:
        return False
    flags = capabilities(user)
    if key == "tasks":
        return flags.get("dashboard", False) or flags.get("requests", False)
    return bool(flags.get(key, False))


def require(user, key):
    if not allowed(user, key):
        from .audit import note
        note(denied_feature=key)
        label = FEATURES[key][0] if key in FEATURES else "任务详情"
        raise HTTPException(403, f"当前账号未开放「{label}」。请联系管理员。")


def enforce(user, request):
    # Use the matched route, independent of proxy prefixes or encoded query strings.
    path = getattr(request.scope.get("route"), "path", request.url.path)
    method = request.method
    if path == "/api/dashboard" and request.query_params.get(
        "statistics_only", ""
    ).lower() in {"1", "true", "on", "yes", "y", "t"}:
        return
    if path in {"/api/requests", "/api/mobile/tasks"} and method == "POST":
        return require(user, "submit")
    if path.startswith("/api/mobile/tasks/"):
        return require(user, "tasks")
    if (
        path.startswith("/api/requests/")
        and method == "POST"
        and path.rsplit("/", 1)[-1]
        in {"retry", "restart", "repair", "retry-analysis-sync", "supplement"}
    ):
        require(user, "submit")
    if path == "/api/me/appearance" and method == "PUT":
        require(user, "wallpaper")
    if path.startswith("/api/shared-skills") and method in {"POST", "PUT"}:
        require(user, "skill-share")
    if (
        path == "/api/workshop"
        and method == "POST"
        or path.startswith("/api/workshop/designs/")
        and path.endswith(("/rounds", "/references"))
    ):
        require(user, "design")
    for prefix, key in PREFIX.items():
        if path == prefix or path.startswith(prefix + "/"):
            return require(user, key)


def describe(user):
    excluded = denied(user)
    blocked = role_blocks(user)
    return {
        "revision": user.get("permission_revision", 0),
        "id": user["id"],
        "name": user["display_name"],
        "role": user["role"],
        "items": [
            dict(
                key=k,
                label=label,
                group=group,
                enabled=k not in excluded and k not in blocked,
                inherited=k in blocked,
                parent=PARENT.get(k, ""),
            )
            for k, (label, group) in FEATURES.items()
            if user["role"] == "admin" or k not in ADMIN
        ],
    }


def ensure_admin_scope(actor, target=None):
    # A delegated user manager must not regain disabled privileges via a new
    # unrestricted account or by resetting a more privileged administrator.
    if target and target["id"] == actor["id"]:
        return
    if denied(actor):
        if target is None or any(
            v and not allowed(actor, k) for k, v in capabilities(target).items()
        ):
            raise HTTPException(403, "请由权限完整的管理员管理此账号。")


def change(actor, identifier, data):
    from .db import transaction, utc_now

    if identifier == actor["id"]:
        raise HTTPException(409, "不能在这里更改自己的权限，请由其他管理员操作。")
    with transaction() as c:
        c.execute("BEGIN IMMEDIATE")
        owner = c.execute("SELECT * FROM users WHERE id=?", (identifier,)).fetchone()
        if owner is None:
            raise HTTPException(404, "账号不存在")
        owner = dict(owner)
        actor = dict(
            c.execute("SELECT * FROM users WHERE id=?", (actor["id"],)).fetchone()
        )
        require(actor, "users")
        ensure_admin_scope(actor, owner)
        if owner["permission_revision"] != data.revision:
            raise HTTPException(409, "权限或角色已更新，请重新打开。")
        choices = {item["key"] for item in describe(owner)["items"]}
        if set(data.disabled) - choices or len(set(data.disabled)) != len(
            data.disabled
        ):
            raise HTTPException(422, "权限项与账号角色不匹配。")
        before = denied(owner)
        blocked = role_blocks(owner)
        # A role lock is not an individual denial. Older clients may submit
        # the effective unchecked value. Preserve the stored decision instead.
        editable = choices - blocked
        after = (set(data.disabled) & editable) | (before - editable)
        if any(not allowed(actor, k) for k in before - after):
            raise HTTPException(403, "不能授予自己未拥有的权限。")
        c.execute(
            "UPDATE users SET disabled_features=?, permission_revision=permission_revision+1 WHERE id=?",
            (json.dumps(sorted(after)), identifier),
        )
        c.execute(
            """INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at)
                     VALUES(?,?,?,?,?,?)""",
            (
                actor["id"],
                "user.permissions",
                "user",
                str(identifier),
                json.dumps({"previous": sorted(before), "disabled": sorted(after)}),
                utc_now(),
            ),
        )
        diff = audit.permission_changes(before, after)
        audit.note(changes=diff, subject=owner["display_name"])
        if len(diff) == 1:
            verb = "收回" if after - before else "恢复"
            audit.note(title=f"{verb}「{diff[0]['label']}」权限")
        elif not diff:
            audit.note(title="保存权限（无变化）")
        # Revoking daily reports also pauses unattended execution. Restoring
        # access must never re-enable automatic submission implicitly.
        if "daily" in after | before:
            plan = c.execute("SELECT enabled FROM daily_profiles WHERE owner_id=?", (identifier,)).fetchone()
            if "daily" in after - before and plan and plan["enabled"]:
                audit.paused(c, identifier, actor["id"])
                audit.note(effect="系统同步暂停了自动填报计划")
            elif "daily" in before - after and plan and not plan["enabled"]:
                audit.note(effect="权限已恢复，自动填报计划仍处于暂停状态")
        if "daily" in after - before:
            c.execute(
                "UPDATE daily_profiles SET enabled=0,approval='{}',revision=revision+1 WHERE owner_id=?",
                (identifier,),
            )
        return describe(
            dict(c.execute("SELECT * FROM users WHERE id=?", (identifier,)).fetchone())
        )
