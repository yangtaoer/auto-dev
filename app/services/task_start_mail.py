from __future__ import annotations

import logging
import smtplib
import socket
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Event, Thread

from .. import db
from .delivery import Mailer


logger = logging.getLogger("autodev.task_start_mail")


def _detail(job: dict) -> dict | None:
    if job["target_kind"] == "intake":
        detail = db.row(
            """SELECT i.id,i.work_item_id,i.title,u.display_name actor_name,'自动识别项目' project_name
               FROM request_intakes i JOIN users u ON u.id=? WHERE i.id=?""",
            (job["actor_id"], job["target_id"]),
        )
    else:
        detail = db.row(
            """SELECT r.id,r.work_item_id,r.title,u.display_name actor_name,p.name project_name
               FROM delivery_requests r JOIN projects p ON p.id=r.project_id
               JOIN users u ON u.id=? WHERE r.id=?""",
            (job["actor_id"], job["target_id"]),
        )
    if detail is not None:
        detail["created_at"] = job["created_at"]
    return detail


def _record(job: dict, status: str, *, delay: int = 0) -> None:
    now = datetime.now(UTC)
    with db.transaction() as conn:
        changed = conn.execute(
            """UPDATE task_start_emails SET status=?,updated_at=?,next_attempt_at=?
               WHERE target_id=? AND attempts=? AND status IN ('sending','uncertain') AND status<>?""",
            (status, now.isoformat(), (now + timedelta(seconds=delay)).isoformat(),
             job["target_id"], job["attempts"], status),
        ).rowcount
        if changed:
            conn.execute(
                """INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at)
                   VALUES(?,?,?,?, '{}',?)""",
                (job["actor_id"], f"mail.task_start_{status}", job["target_kind"], job["target_id"], now.isoformat()),
            )
    if changed and status != "sent":
        logger.warning("研发发起邮件状态 %s，任务 %s", status, job["target_id"])


def send_next(mailer: Mailer, recipients: list[str]) -> bool:
    now = datetime.now(UTC)
    job = db.row(
        """SELECT * FROM task_start_emails
           WHERE (status='queued' AND next_attempt_at<=?) OR (status='sending' AND updated_at<=?)
           ORDER BY next_attempt_at,target_id LIMIT 1""",
        (now.isoformat(), (now - timedelta(minutes=10)).isoformat()),
    )
    if not job:
        return False
    if job["status"] == "sending":
        # A lost SMTP acknowledgement cannot safely be retried.
        _record(job, "uncertain")
        return True

    with db.transaction() as conn:
        claimed = conn.execute(
            """UPDATE task_start_emails SET status='sending',attempts=attempts+1,updated_at=?
               WHERE target_id=? AND status='queued' AND updated_at=?""",
            (now.isoformat(), job["target_id"], job["updated_at"]),
        ).rowcount
    if not claimed:
        return True
    job["attempts"] += 1

    detail = _detail(job)
    if detail is None:
        _record(job, "failed")
        return True
    try:
        mailer.send(to=recipients, include_admin_copy=False,
                    **mailer.task_started_mail(detail, target_kind=job["target_kind"]))
    except (smtplib.SMTPConnectError, ConnectionRefusedError, socket.gaierror):
        _record(job, "queued", delay=min(600, 15 * 2 ** min(job["attempts"] - 1, 6)))
    except (ValueError, smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
        _record(job, "failed")
    except Exception:
        _record(job, "uncertain")
    else:
        _record(job, "sent")
    return True


def _dispatch(stop: Event, mailer: Mailer, recipients: list[str]) -> None:
    while not stop.is_set():
        try:
            if send_next(mailer, recipients):
                continue
        except Exception:
            logger.exception("读取或记录研发发起邮件失败")
        stop.wait(2)


@contextmanager
def dispatching():
    mailer = Mailer()
    recipients = mailer.admin_copy_recipients([])
    if not (mailer.configured() and recipients):
        yield
        return
    stop = Event()
    thread = Thread(target=_dispatch, args=(stop, mailer, recipients), name="autodev-task-start-mail", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)
