"""Queue a single approval notice for each PR the Tianfu reviewer cannot approve."""
from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

from .. import db
from ..domain import SICHUAN_APPROVAL_DELIVERY_MODES
from . import mail_outbox
from .delivery import Mailer
from .tfs import TIANFU_REVIEW_PROJECT


logger = logging.getLogger(__name__)


def _blocked_states(detail: dict) -> dict[int, dict]:
    if (detail["status"] != "waiting_merge" or detail["delivery_mode"] not in SICHUAN_APPROVAL_DELIVERY_MODES
            or detail["policy_snapshot"].get("project_key") != TIANFU_REVIEW_PROJECT):
        return {}
    blocked = {}
    for state in detail["repository_states"]:
        review = state.get("pr_validation") or {}
        identifier = str(state.get("pr_id") or "")
        if (state.get("status") == "waiting_merge" and identifier.isdecimal() and int(identifier) > 0
                and state.get("pr_url") and state.get("commit_hash") and review.get("review_permission_error")
                and review.get("review_permission_source") == state["commit_hash"]):
            blocked[int(identifier)] = state
    return blocked


def queue(request_id: str) -> list[int]:
    with db.transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT status,delivery_mode,policy_snapshot,repository_states FROM delivery_requests WHERE id=?""",
            (request_id,),
        ).fetchone()
        if not row:
            raise LookupError("任务不存在")
        detail = dict(row)
        detail["policy_snapshot"] = db.json_value(detail["policy_snapshot"], {})
        detail["repository_states"] = db.json_value(detail["repository_states"], [])
        noticed = {identifier for job in conn.execute(
            "SELECT pr_ids FROM pr_permission_emails WHERE request_id=? AND status<>'skipped'", (request_id,),
        ) for identifier in db.json_value(job["pr_ids"], [])}
        identifiers = [identifier for identifier in _blocked_states(detail) if identifier not in noticed]
        if identifiers:
            now = db.utc_now()
            conn.execute(
                """INSERT INTO pr_permission_emails(request_id,pr_ids,created_at,updated_at,next_attempt_at)
                   VALUES(?,?,?,?,?)""", (request_id, json.dumps(identifiers), now, now, now),
            )
        return identifiers


def _record(job: dict, status: str, *, delay: int = 0) -> None:
    now = datetime.now(UTC)
    with db.transaction() as conn:
        changed = conn.execute(
            """UPDATE pr_permission_emails SET status=?,pr_ids=?,updated_at=?,next_attempt_at=?
               WHERE id=? AND attempts=? AND status='sending'""",
            (status, job["pr_ids"], now.isoformat(), (now + timedelta(seconds=delay)).isoformat(),
             job["id"], job["attempts"]),
        ).rowcount
        if changed and status == "sent":
            conn.execute(
                """INSERT INTO delivery_events(request_id,level,event_type,message,metadata,created_at)
                   VALUES(?,'info','mail.action_required','已通知需人工审核的 PR',?,?)""",
                (job["request_id"], json.dumps({"pr_ids": db.json_value(job["pr_ids"], [])}), now.isoformat()),
            )
    if changed and status not in {"sent", "skipped"}:
        logger.warning("审核权限通知状态 %s，任务 %s", status, job["request_id"])


def send_next(mailer: Mailer) -> bool:
    from ..main import request_recipients

    def deliver(job: dict) -> None:
        detail = db.request_detail(job["request_id"])
        blocked = _blocked_states(detail) if detail else {}
        pending = {identifier: blocked[identifier] for identifier in db.json_value(job["pr_ids"], []) if identifier in blocked}
        if not pending:
            _record(job, "skipped")
            return
        job["pr_ids"] = json.dumps(list(pending))
        first_id, first = next(iter(pending.items()))
        scoped = {**detail, "repository_states": list(pending.values()), "pr_id": first_id,
                  "pr_url": first["pr_url"], "review_permission_only": True}
        mailer.send(to=request_recipients(scoped),
                    subject=mailer.delivery_subject(scoped, action_required=True),
                    html_body=mailer.delivery_html(scoped, action_required=True))

    return mail_outbox.send_next("pr_permission_emails", deliver=deliver, record=_record)
