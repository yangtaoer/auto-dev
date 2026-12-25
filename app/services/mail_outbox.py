"""Claim and send queued email without replaying an ambiguous SMTP delivery."""
from __future__ import annotations

import smtplib
import socket
from datetime import UTC, datetime, timedelta
from typing import Literal

from .. import db


def send_next(table: Literal["task_start_emails", "system_release_emails", "pr_permission_emails", "daily_emails"], *, deliver, record) -> bool:
    key = "target_id" if table == "task_start_emails" else "id"
    now = datetime.now(UTC)
    job = db.row(
        f"""SELECT * FROM {table}
            WHERE (status='queued' AND next_attempt_at<=?) OR (status='sending' AND updated_at<=?)
            ORDER BY next_attempt_at,{key} LIMIT 1""",
        (now.isoformat(), (now - timedelta(minutes=10)).isoformat()),
    )
    if not job:
        return False
    if job["status"] == "sending":
        record(job, "uncertain")
        return True
    with db.transaction() as conn:
        claimed = conn.execute(
            f"""UPDATE {table} SET status='sending',attempts=attempts+1,updated_at=?
                WHERE {key}=? AND status='queued' AND updated_at=?""",
            (now.isoformat(), job[key], job["updated_at"]),
        ).rowcount
    if not claimed:
        return True
    job["attempts"] += 1
    try:
        deliver(job)
    except (smtplib.SMTPConnectError, ConnectionRefusedError, socket.gaierror):
        record(job, "queued", delay=min(600, 15 * 2 ** min(job["attempts"] - 1, 6)))
    except (ValueError, smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
        record(job, "failed")
    except Exception:
        record(job, "uncertain")
    else:
        record(job, "sent")
    return True
