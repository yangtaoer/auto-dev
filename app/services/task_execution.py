"""Task execution time excludes the intervals spent waiting for PRs to merge."""
from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

from ..domain import TERMINAL_STATUSES


WAIT_START_EVENTS = {"pr.waiting_merge", "execution.resumed"}
WAIT_END_EVENTS = {"pr.merged", "release.started", "delivery.started", "request.failed", "request.cancelled"}

_SCHEMA_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS task_pr_waits (
        request_id TEXT NOT NULL REFERENCES delivery_requests(id) ON DELETE CASCADE,
        started_at TEXT NOT NULL,
        finished_at TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS ix_task_pr_waits_request ON task_pr_waits(request_id)",
    """CREATE UNIQUE INDEX IF NOT EXISTS ux_task_pr_waits_open ON task_pr_waits(request_id)
       WHERE finished_at IS NULL""",
    """CREATE TRIGGER IF NOT EXISTS task_pr_wait_insert AFTER INSERT ON delivery_requests
        WHEN NEW.status='waiting_merge'
        BEGIN
            INSERT INTO task_pr_waits VALUES (NEW.id, NEW.updated_at, NULL);
        END""",
    """CREATE TRIGGER IF NOT EXISTS task_pr_wait_start AFTER UPDATE OF status ON delivery_requests
        WHEN OLD.status<>'waiting_merge' AND NEW.status='waiting_merge'
        BEGIN
            INSERT INTO task_pr_waits VALUES (NEW.id, NEW.updated_at, NULL);
        END""",
    """CREATE TRIGGER IF NOT EXISTS task_pr_wait_finish AFTER UPDATE OF status ON delivery_requests
        WHEN OLD.status='waiting_merge' AND NEW.status<>'waiting_merge'
        BEGIN
            UPDATE task_pr_waits SET finished_at=NEW.updated_at
            WHERE request_id=NEW.id AND finished_at IS NULL;
        END""",
)
SCHEMA = ";\n".join(_SCHEMA_STATEMENTS) + ";\n"


def _timestamp(value: str | None) -> datetime | None:
    try:
        result = datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None
    return result.replace(tzinfo=UTC) if result and result.tzinfo is None else result


def _end(task: dict) -> datetime | None:
    finished = _timestamp(task.get("completed_at"))
    if not finished and task.get("status") in TERMINAL_STATUSES:
        finished = _timestamp(task.get("updated_at"))
    return finished


def initialize(conn) -> None:
    """Install atomic status tracking and recover the waits recorded before it existed."""
    conn.execute("BEGIN IMMEDIATE")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_pr_waits'").fetchone():
        return
    for statement in _SCHEMA_STATEMENTS:
        conn.execute(statement)
    _recover_historical_waits(conn)


def _recover_historical_waits(conn) -> None:
    tracked = (*sorted(WAIT_START_EVENTS | WAIT_END_EVENTS), "pr.created")
    placeholders = ",".join("?" for _ in tracked)
    events = defaultdict(list)
    for event in conn.execute(
        f"""SELECT request_id,event_type,created_at FROM delivery_events
            WHERE event_type IN ({placeholders}) ORDER BY id""", tracked,
    ):
        moment = _timestamp(event["created_at"])
        if moment:
            events[event["request_id"]].append((moment, event["event_type"]))

    waits = []
    for task in conn.execute(
        """SELECT r.id,r.status,r.pr_id,r.completed_at,r.updated_at,s.finished_at AS submitted_at
           FROM delivery_requests r LEFT JOIN delivery_steps s ON s.request_id=r.id AND s.step_code='submit'"""
    ):
        task_events = events.get(task["id"], [])
        start = None
        waiting = task["status"] == "waiting_merge"
        kinds = {kind for _, kind in task_events}
        if not kinds & WAIT_START_EVENTS and (waiting or (task["pr_id"] and "pr.merged" in kinds)):
            start = _timestamp(task["submitted_at"]) or next(
                (moment for moment, kind in reversed(task_events) if kind == "pr.created"), None,
            )
        for moment, kind in task_events:
            if kind in WAIT_START_EVENTS:
                start = start or moment
            elif kind in WAIT_END_EVENTS and start and moment >= start:
                waits.append((task["id"], start.isoformat(), moment.isoformat()))
                start = None
        if waiting:
            start = start or _timestamp(task["updated_at"])
            if start:
                waits.append((task["id"], start.isoformat(), None))
        elif start and (end := _end(dict(task))) and end >= start:
            waits.append((task["id"], start.isoformat(), end.isoformat()))
    conn.executemany("INSERT INTO task_pr_waits VALUES (?,?,?)", waits)


def _waiting_periods(tasks: list[dict]) -> dict:
    from ..db import rows

    ids = list(dict.fromkeys(task["id"] for task in tasks))
    periods = defaultdict(list)
    for offset in range(0, len(ids), 400):
        batch = ids[offset:offset + 400]
        placeholders = ",".join("?" for _ in batch)
        for item in rows(
            f"SELECT * FROM task_pr_waits WHERE request_id IN ({placeholders})", tuple(batch),
        ):
            start = _timestamp(item["started_at"])
            if start:
                periods[item["request_id"]].append((start, _timestamp(item["finished_at"])))
    return periods


def _working_periods(task: dict, waits: list, now: datetime) -> list | None:
    cursor = _timestamp(task.get("started_at")) or _timestamp(task.get("created_at"))
    if cursor is None:
        return None
    finish = _end(task) or now
    working = []
    for start, end in sorted(waits, key=lambda period: period[0]):
        if start >= finish:
            break
        if end is not None and end <= max(start, cursor):
            continue
        if start > cursor:
            working.append((cursor, start))
        cursor = max(cursor, end or finish)
    if cursor < finish:
        working.append((cursor, finish))
    return working


def _seconds(periods: list) -> int:
    return int(sum((end - start).total_seconds() for start, end in periods))


def durations(tasks: list[dict], *, now: datetime | None = None) -> dict[str, int | None]:
    now = now or datetime.now(UTC)
    waits = _waiting_periods(tasks)
    result = {}
    for task in tasks:
        working = _working_periods(task, waits[task["id"]], now)
        result[task["id"]] = _seconds(working) if working is not None else None
    return result


def joint_duration(children: list[dict]) -> int | None:
    now = datetime.now(UTC)
    waits = _waiting_periods(children)
    working = [_working_periods(child, waits[child["id"]], now) for child in children]
    if all(periods is None for periods in working):
        return None
    # Concurrent work counts once, and work in one project continues during another project's PR wait.
    combined = []
    for start, end in sorted(period for periods in working if periods for period in periods):
        if combined and start <= combined[-1][1]:
            combined[-1] = (combined[-1][0], max(end, combined[-1][1]))
        else:
            combined.append((start, end))
    return _seconds(combined)
