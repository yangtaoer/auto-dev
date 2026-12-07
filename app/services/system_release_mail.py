"""Send the release outcome to each recipient independently."""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from .. import db
from . import mail_outbox
from .delivery import Mailer


logger = logging.getLogger("autodev.system_release_mail")


def queue(conn, release_id: str, requester_id: int, completed_at: str) -> None:
    requester = conn.execute(
        """SELECT COALESCE((SELECT email FROM user_emails WHERE user_id=u.id ORDER BY is_primary DESC,id LIMIT 1),
                           u.email) AS email
           FROM users u WHERE u.id=?""",
        (requester_id,),
    ).fetchone()
    administrators = Mailer().admin_copy_recipients([])
    if not administrators:
        administrators = [item["email"] for item in conn.execute(
            """SELECT COALESCE((SELECT email FROM user_emails WHERE user_id=u.id ORDER BY is_primary DESC,id LIMIT 1),
                               u.email) AS email
               FROM users u WHERE u.role='admin' AND u.active=1 ORDER BY u.id"""
        )]
    recipients = Mailer._deduplicate_emails([requester["email"] if requester else "", *administrators])
    conn.executemany(
        """INSERT INTO system_release_emails(release_id,recipient,created_at,updated_at,next_attempt_at)
           VALUES(?,?,?,?,?) ON CONFLICT(release_id,recipient) DO NOTHING""",
        [(release_id, recipient, completed_at, completed_at, completed_at) for recipient in recipients],
    )


def _record(job: dict, status: str, *, delay: int = 0) -> None:
    now = datetime.now(UTC)
    with db.transaction() as conn:
        changed = conn.execute(
            """UPDATE system_release_emails SET status=?,updated_at=?,next_attempt_at=?
               WHERE id=? AND attempts=? AND status IN ('sending','uncertain') AND status<>?""",
            (status, now.isoformat(), (now + timedelta(seconds=delay)).isoformat(), job["id"], job["attempts"], status),
        ).rowcount
    if changed and status != "sent":
        logger.warning("系统发版邮件状态 %s，发版 %s", status, job["release_id"])


def send_next(mailer: Mailer) -> bool:
    def deliver(job: dict) -> None:
        detail = db.row(
            """SELECT r.*,u.display_name AS actor_name FROM system_releases r
               JOIN users u ON u.id=r.requester_id WHERE r.id=?""", (job["release_id"],),
        )
        if not detail:
            raise ValueError("发版邮件对应的记录不存在")
        rows = db.rows("SELECT * FROM system_releases WHERE batch_id=? ORDER BY project_name,id", (detail["batch_id"],)) \
            if detail["batch_id"] else [detail.copy()]
        for item in rows:
            plan = db.json_value(item["plan"], {})
            item["branches"] = plan.get("branches", [])
            item["component"] = plan.get("component", "")
            for key, fallback in (("builds", []), ("packages", []), ("deployment", {})):
                item[key] = db.json_value(item[key], fallback)
        detail["targets"] = rows
        detail["branches"] = rows[0]["branches"]
        mailer.send(to=[job["recipient"]], include_admin_copy=False, **mailer.system_release_mail(detail))

    return mail_outbox.send_next("system_release_emails", deliver=deliver, record=_record)
