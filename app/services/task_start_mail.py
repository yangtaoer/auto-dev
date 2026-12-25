from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from time import monotonic

from .. import db
from . import mail_outbox, pr_permission_mail, system_release_mail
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
    def deliver(job: dict) -> None:
        detail = _detail(job)
        if detail is None:
            raise ValueError("发起邮件对应的研发任务不存在")
        mailer.send(to=recipients, include_admin_copy=False,
                    **mailer.task_started_mail(detail, target_kind=job["target_kind"]))
    return mail_outbox.send_next("task_start_emails", deliver=deliver, record=_record)


def _dispatch(stop: Event, mailer: Mailer, recipients: list[str]) -> None:
    from .system_release import expire_claims
    from . import daily_scheduler

    next_expiry_check = 0.0
    while not stop.is_set():
        try:
            if monotonic() >= next_expiry_check:
                with db.transaction() as conn:
                    expire_claims(conn)
                next_expiry_check = monotonic() + 30
            started = bool(recipients) and send_next(mailer, recipients)
            released = system_release_mail.send_next(mailer)
            reviewed = pr_permission_mail.send_next(mailer)
            daily_sent = daily_scheduler.send_next(mailer)
            if started or released or reviewed or daily_sent:
                continue
        except Exception:
            logger.exception("读取或记录任务邮件失败")
        stop.wait(2)


@contextmanager
def dispatching():
    mailer = Mailer()
    recipients = mailer.admin_copy_recipients([])
    if not mailer.configured():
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
