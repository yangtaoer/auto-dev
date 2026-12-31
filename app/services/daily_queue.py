"""Durable runner handoff. Only a confirmed revision may cross the write boundary."""

from __future__ import annotations

import json
import secrets
from datetime import timedelta
from hmac import compare_digest
from urllib.parse import urlsplit

from ..db import transaction, utc_now
from . import daily_calendar
from . import daily_reports as reports
from .daily_template import Document
from .intake import dump, one, public_text


def notify(c, job):
    if job["kind"] == "auto":
        now = utc_now()
        c.execute(
            """INSERT OR IGNORE INTO daily_emails(id,owner_id,entry_id,updated_at,next_attempt_at)
                     VALUES (?,?,?,?,?)""",
            (job["id"], job["owner_id"], job["entry_id"], now, now),
        )


def finish(c, job, result, error=""):
    now = utc_now()
    kind, owner, entry_id = job["kind"], job["owner_id"], job["entry_id"]
    status = "failed" if error else "completed"
    msg = public_text(error or result.get("message"), 400)
    if entry_id:
        entry = reports.get_entry(c, owner, entry_id)
        state, doc, review = entry["state"], entry["document"], entry["review"]
        item, url = entry["item_id"], entry["item_url"]
        if error:
            if kind == "close":
                state = "close_failed"
            elif (
                kind == "verify"
                or result.get("uncertain")
                or (state == "writing" and not result.get("rejected"))
            ):
                state = "uncertain"
                msg = "创建回执待核对。请先查询原单，不要重新提交。" + msg
            elif kind in reports.WRITE:
                state = "failed"
                review = {}
            elif state == "reviewed":
                state, review = "draft", {}
        elif kind == "organize":
            doc = (
                Document.model_validate(result["document"])
                .checked(entry["options"]["kind"])
                .model_dump()
            )
            state, review = "draft", {}
        elif kind == "review":
            state, review = "reviewed", result["review"]
        elif kind in ("submit", "verify", "auto", "close"):
            if kind in ("submit", "auto") and state != "writing":
                raise RuntimeError("创建授权不存在")
            state = result["state"]
            if state not in ("created", "closed", "close_failed"):
                raise ValueError("无效的创建结果")
            if (
                type(result["item_id"]) is not int
                or result["item_id"] <= 0
                or (item and item != result["item_id"])
            ):
                raise ValueError("无效的工单编号")
            item, url = result["item_id"], result["item_url"]
            if urlsplit(url).scheme not in ("https", "http") or not url.endswith(
                "/" + str(item)
            ):
                raise ValueError("无效的工单地址")
        c.execute(
            """UPDATE daily_entries SET document=?,review=?,state=?,message=?,item_id=?,item_url=?,
                     updated_at=?,revision=revision+1 WHERE id=?""",
            (dump(doc), dump(review), state, msg, item, url, now, entry_id),
        )
        result = {}
        notify(c, job)
    # The owner can authorize only the exact revision that passed plan review.
    saved = {}
    if kind == "plan" and not error:
        payload = json.loads(job["payload"])
        saved = {
            k: payload[k] for k in ("profile_revision", "credential_revision", "email")
        }
    c.execute(
        """UPDATE daily_jobs SET status=?,message=?,updated_at=?,payload=?,result=? WHERE id=?""",
        (status, msg, now, dump(saved), dump(result if not error else {}), job["id"]),
    )
    if kind in reports.WRITE or kind == "verify":
        reports.audit(c, owner, kind, entry_id, {"state": state, "item": item})
    return {"status": status}


def expire(c, now):
    stale = (now - timedelta(seconds=165)).isoformat()
    queued = (now - timedelta(minutes=12)).isoformat()
    for job in c.execute(
        """SELECT * FROM daily_jobs WHERE (status='running' AND updated_at<?)
                    OR (status='queued' AND created_at<? AND kind!='auto')""",
        (stale, queued),
    ).fetchall():
        finish(c, job, {}, "执行器连接中断，请稍后重试")
    for job in c.execute(
        """SELECT j.* FROM daily_jobs j JOIN daily_entries d ON d.id=j.entry_id
                    WHERE j.status='queued' AND j.kind='auto' AND d.day<?""",
        (now.astimezone(daily_calendar.CN).date().isoformat(),),
    ).fetchall():
        finish(c, job, {}, "执行器未在当日上线，未跨日提交，请手动补填")
    c.execute(
        """UPDATE daily_jobs SET result='{}' WHERE entry_id IS NULL AND status='completed'
                 AND updated_at<? AND result<>'{}'""",
        ((now - timedelta(days=1)).isoformat(),),
    )


def validate(c, job):
    owner = job["owner_id"]
    p = reports.project(c, job["project_key"])
    user = one(c, "SELECT id FROM users WHERE id=? AND active=1", (owner,))
    if not user or p["runner_id"] != job["runner_id"]:
        raise RuntimeError("用户、项目或执行器已变更，操作已取消")
    data = json.loads(job["payload"])
    if job["kind"] == "auto":
        prefs = reports.profile(c, owner)
        if (
            not prefs["enabled"]
            or prefs["revision"] != data["profile_revision"]
            or prefs["approval"]["runner"] != p["runner_id"]
            or prefs["approval"]["email"] != reports.primary_email(c, owner)
            or data.get("route_name", data["context"]["project"]) != p["name"]
        ):
            raise RuntimeError("自动填报已停用或授权信息已更改，请检查个人设置")
        if data["context"]["day"] != daily_calendar.today().isoformat():
            raise RuntimeError("当日触发时间已过，请手动补填")
    credential = {}
    if job["kind"] in reports.EXTERNAL:
        credential = reports.credentials(c, owner, p["runner_id"])
        if (
            p["simulation_mode"]
            or data.get("credential_revision") != credential["revision"]
        ):
            raise RuntimeError("个人 TFS 凭据或项目已变更，请重新核对身份")
    return p, user, data, credential


def claim(rid):
    with transaction() as c:
        c.execute("BEGIN IMMEDIATE")
        job = one(
            c,
            "SELECT * FROM daily_jobs WHERE runner_id=? AND status='queued' ORDER BY rowid LIMIT 1",
            (rid,),
        )
        if not job:
            return None
        try:
            p, user, data, credential = validate(c, job)
        except (RuntimeError, ValueError) as exc:
            finish(c, job, {}, str(exc))
            return None
        token = secrets.token_urlsafe(32)
        c.execute(
            "UPDATE daily_jobs SET status='running',updated_at=?,token=? WHERE id=?",
            (utc_now(), token, job["id"]),
        )
        entry = (
            reports.get_entry(c, user["id"], job["entry_id"])
            if job["entry_id"]
            else None
        )
        if entry:
            entry.pop("raw", None)
        return {
            "id": job["id"],
            "token": token,
            "kind": job["kind"],
            "project_key": p["project_key"],
            "project": p["name"],
            "actor": user,
            "entry": entry,
            "payload": data,
            "credential": credential,
        }


def update(rid, identifier, token, event, result, message):
    with transaction() as c:
        c.execute("BEGIN IMMEDIATE")
        job = one(
            c, "SELECT * FROM daily_jobs WHERE id=? AND runner_id=?", (identifier, rid)
        )
        if not job or not job["token"] or not compare_digest(job["token"], token):
            raise PermissionError("执行凭据无效")
        if job["status"] != "running":
            return {"status": job["status"]}
        if event == "writing":
            if job["kind"] not in reports.WRITE:
                raise PermissionError("无创建权限")
            _, _, payload, _ = validate(c, job)
            entry = reports.get_entry(c, job["owner_id"], job["entry_id"])
            if entry["revision"] != payload["revision"] or entry["state"] == "writing":
                raise RuntimeError("本次写入已授权或版本变更，不能重复提交")
            document, review = entry["document"], entry["review"]
            if job["kind"] == "auto":
                document = (
                    Document.model_validate(result["document"])
                    .checked(entry["options"]["kind"])
                    .model_dump()
                )
                # Keep the approved team for receipt checks and the submitted details for mail.
                review = {"parent": payload["parent"]}
                for key in ("title", "area", "iteration"):
                    if value := result.get("review", {}).get(key):
                        review[key] = public_text(value, 512)
            c.execute(
                "UPDATE daily_entries SET state='writing',document=?,review=?,updated_at=? WHERE id=?",
                (dump(document), dump(review), utc_now(), entry["id"]),
            )
        elif event in ("completed", "failed"):
            return finish(
                c, job, result, (message or "处理未完成") if event == "failed" else ""
            )
        c.execute(
            "UPDATE daily_jobs SET updated_at=? WHERE id=?", (utc_now(), identifier)
        )
        return {"status": "running"}
