"""Cloud scheduler: the owner need not have a browser open or confirm again."""

import logging
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from html import escape
from threading import Event, Thread
from uuid import uuid4

from .. import db
from . import daily_calendar as calendar
from . import daily_queue, mail_outbox
from . import daily_reports as reports
from .daily_template import Config
from .intake import dump, one

LOG = logging.getLogger(__name__)


def schedule(c, owner, now):
    prefs = reports.profile(c, owner)
    if not prefs["enabled"]:
        return
    config = Config.model_validate(prefs["config"])
    day = now.date().isoformat()
    when = datetime.fromisoformat(day + "T" + config.time).replace(tzinfo=calendar.CN)
    approval = prefs["approval"]
    if now < when or datetime.fromisoformat(approval["approved_at"]) > when:
        return
    if one(c, "SELECT 1 FROM daily_schedule WHERE owner_id=? AND day=?", (owner, day)):
        return
    skipped = calendar.skip_reason(now.date(), prefs["config"])
    entry = reports.on_day(c, owner, day, config.project_key)
    if entry and entry["job"]:
        return
    if entry and entry["state"] in reports.LOCKED:
        skipped = "当日已有填报"
    stamp = now.astimezone(UTC).isoformat()
    if not skipped:
        opts = config.options().model_dump()
        if not entry:
            identifier = str(uuid4())
            c.execute(
                """INSERT INTO daily_entries(id,owner_id,day,project_key,options,origin,created_at,updated_at)
                    VALUES(?,?,?,?,?,'auto',?,?)""",
                (identifier, owner, day, config.project_key, dump(opts), stamp, stamp),
            )
        else:
            identifier = entry["id"]
            c.execute(
                """UPDATE daily_entries SET options=?,state='draft',origin='auto',review='{}',
                         message='',revision=revision+1,updated_at=? WHERE id=?""",
                (dump(opts), stamp, identifier),
            )
        entry = reports.get_entry(c, owner, identifier)
        template = reports.template_for(prefs, opts, True)
        p = one(
            c,
            "SELECT project_key,name FROM projects WHERE project_key=?",
            (config.project_key,),
        )
        payload = reports.material(c, owner, entry, p, template, automatic=True)
        payload.update(
            revision=entry["revision"],
            profile_revision=prefs["revision"],
            credential_revision=approval["credential_revision"],
            identity=approval["identity"],
            parent=approval["parent"],
        )
        job_id = str(uuid4())
        c.execute(
            """INSERT INTO daily_jobs(id,owner_id,runner_id,project_key,entry_id,kind,payload,created_at,updated_at)
                    VALUES(?,?,?,?,?,'auto',?,?,?)""",
            (
                job_id,
                owner,
                approval["runner"],
                config.project_key,
                identifier,
                dump(payload),
                stamp,
                stamp,
            ),
        )
        job = one(c, "SELECT * FROM daily_jobs WHERE id=?", (job_id,))
        try:
            daily_queue.validate(c, job)
        except (RuntimeError, ValueError) as exc:
            daily_queue.finish(c, job, {}, str(exc))
    c.execute(
        "INSERT INTO daily_schedule(owner_id,day,entry_id,reason,created_at) VALUES(?,?,?,?,?)",
        (owner, day, entry["id"] if entry else None, skipped or "已调度", stamp),
    )


def tick(now=None):
    now = (now or datetime.now(UTC)).astimezone(calendar.CN)
    with db.transaction() as c:
        daily_queue.expire(c, now.astimezone(UTC))
    for row in db.rows(
        """SELECT d.owner_id FROM daily_profiles d JOIN users u ON u.id=d.owner_id
                     WHERE d.enabled=1 AND u.active=1 AND json_extract(d.config,'$.time')<=?
                       AND NOT EXISTS(SELECT 1 FROM daily_schedule s WHERE s.owner_id=d.owner_id AND day=?)""",
        (now.strftime("%H:%M"), now.date().isoformat()),
    ):
        try:
            with db.transaction() as c:
                c.execute("BEGIN IMMEDIATE")
                schedule(c, row["owner_id"], now)
        except Exception:
            LOG.exception("每日填报调度异常 owner_id=%d", row["owner_id"])


def send_next(mailer):
    def record(job, status, delay=0):
        now = datetime.now(UTC)
        if status == "queued" and job["attempts"] >= 6:
            status = "failed"
        with db.transaction() as c:
            c.execute(
                """UPDATE daily_emails SET status=?,updated_at=?,next_attempt_at=?
                WHERE id=? AND attempts=? AND status='sending'""",
                (
                    status,
                    now.isoformat(),
                    (now + timedelta(seconds=delay)).isoformat(),
                    job["id"],
                    job["attempts"],
                ),
            )

    def deliver(job):
        with db.transaction() as c:
            email = reports.primary_email(c, job["owner_id"])
            entry = reports.get_entry(c, job["owner_id"], job["entry_id"])
        if not email:
            raise ValueError("无收件人")
        state = {
            "created": "已创建",
            "closed": "已创建并关闭",
            "close_failed": "已创建，关闭待核对",
            "uncertain": "创建结果待核对",
        }.get(entry["state"], "未完成")
        title = entry["document"].get("title") or "每日填报"
        kind = entry["options"]["kind"]
        subject = f"AutoDev 每日报告 · {entry['day']} · {state}"
        lines = [f"{entry['day']} · {kind} · {state}", title, entry["message"]]
        if entry["item_id"]:
            lines.append(f"TFS #{entry['item_id']}")
        body = "".join("<p>" + escape(line) + "</p>" for line in lines if line)
        if entry["item_url"]:
            body += f'<p><a href="{escape(entry["item_url"], quote=True)}">查看 TFS 工作项</a></p>'
        mailer.send(
            to=[email],
            include_admin_copy=False,
            subject=subject,
            html_body=body,
            text_body="\n".join(lines + [entry["item_url"]]),
        )

    return mail_outbox.send_next("daily_emails", deliver=deliver, record=record)


@contextmanager
def dispatching():
    stop = Event()

    def loop():
        while not stop.is_set():
            try:
                tick()
            except Exception:
                LOG.exception("每日填报定时检查失败")
            stop.wait(20)

    thread = Thread(target=loop, name="daily-scheduler", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=3)
