import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app.services.task_timings import intake_timing, stage_timings


def stamp(time):
    return f"2026-11-19T{time}+00:00"


def step(code, start, end=None, status="completed"):
    return {"step_code": code, "status": status, "started_at": stamp(start), "finished_at": stamp(end) if end else None}


def milestones(**entries):
    return {kind.replace("_", ".", 1): {"at": stamp(value)} for kind, value in entries.items()}


class TaskTimingTests(unittest.TestCase):
    def test_historical_delivery_excludes_waiting_for_pr_and_deployment(self):
        record = {
            "status": "delivered",
            "delivery_mode": "sichuan_auto_review",
            "steps": [step("validate", "07:48:13.570", "07:48:14.230"),
                      step("prepare", "07:48:14", "07:48:44"),
                      step("submit", "08:02:56", "08:03:39"),
                      step("release", "08:56:49", "09:05:05"),
                      step("deliver", "08:03:40", "09:05:11")],
            "repository_states": [{"pr_id": 1, "merge_commit": "first"}, {"pr_id": 2, "merge_commit": "second"}],
            "task_trace": {
                "milestones": milestones(pr_waiting_merge="08:03:40", pr_merged="08:56:45", release_started="08:56:54"),
                "release": {"build_id": 1, "at": stamp("09:05:05"), "deployment_status": "deployed",
                            "runtime_started_at": "2026-11-19T09:03:52.000000002Z"},
            },
        }
        result = stage_timings(record, now=datetime.fromisoformat(stamp("09:06:11")))
        elapsed = {key: timing["duration_seconds"] for key, timing in result.items()}
        self.assertEqual(elapsed, {"intake": 0, "requirement": 30, "submit": 43, "merge": 3185,
                                   "release": None, "deploy": 73, "delivery": 6, "acceptance": 60})
        self.assertEqual(result["delivery"]["started_at"], stamp("09:05:05"))
        self.assertTrue(result["acceptance"]["running"])

    def test_build_deployment_and_feedback_have_separate_recorded_durations(self):
        record = {
            "status": "delivered",
            "completed_at": stamp("09:05:13"),
            "task_trace": {
                "milestones": milestones(release_started="09:00:00", delivery_started="09:05:02", delivery_completed="09:05:13"),
                "release": {"build_id": 1, "at": stamp("09:05:00"), "deployment_status": "deployed",
                            "build_finished_at": stamp("09:02:00"), "deployment_started_at": stamp("09:02:10"),
                            "deployment_finished_at": stamp("09:04:59")},
            },
            "acceptance_progress": {"latest_feedback_at": stamp("09:15:13")},
        }
        result = stage_timings(record, now=datetime.fromisoformat(stamp("10:00:00")))
        self.assertEqual({key: value["duration_seconds"] for key, value in result.items()},
                         {"release": 120, "deploy": 169, "delivery": 11, "acceptance": 600})
        self.assertFalse(any(value["running"] for value in result.values()))

    def test_partial_merge_uses_now_until_all_prs_have_been_merged(self):
        result = stage_timings({
            "status": "waiting_merge",
            "repository_states": [{"pr_id": 1, "merge_commit": "done"}, {"pr_id": 2}],
            "steps": [step("deliver", "08:03:40", status="running")],
            "task_trace": {"milestones": milestones(pr_waiting_merge="08:03:40", pr_merged="08:04:40")},
        }, now=datetime.fromisoformat(stamp("08:08:40")))
        self.assertEqual(result["merge"]["duration_seconds"], 300)
        self.assertTrue(result["merge"]["running"])
        self.assertNotIn("delivery", result)

    def test_planning_receipt_splits_development_and_preserves_the_original_execution_span(self):
        result = stage_timings({
            "status": "developing",
            "steps": [step("prepare", "08:00:00", "08:00:20"), step("develop", "08:00:20", status="running")],
            "task_trace": {"milestones": milestones(workspace_planning="08:00:22", workspace_plan_recorded="08:01:52")},
        }, now=datetime.fromisoformat(stamp("08:03:00")))
        self.assertEqual(result["requirement"]["duration_seconds"], 90)
        self.assertEqual(result["development"]["started_at"], stamp("08:01:52"))
        self.assertEqual(result["development"]["duration_seconds"], 68)
        self.assertTrue(result["development"]["running"])

    def test_skipped_or_synthetic_terminal_starts_are_not_displayed(self):
        result = stage_timings({
            "status": "delivered",
            "steps": [step("validate", "08:00:00", "08:00:00"), step("submit", "08:00:10", "08:00:10", "skipped")],
        })
        self.assertFalse(result)
        self.assertFalse(intake_timing({"status": "queued"}))
        intake = intake_timing({"status": "routed", "claimed_at": stamp("08:00:01"), "completed_at": stamp("08:00:08")})
        self.assertEqual(intake["intake"]["duration_seconds"], 7)

    def test_historical_tfs_times_only_apply_to_the_matching_build(self):
        from app.services.task_trace import for_request

        identity = {"buildId": 8, "definitionId": 97, "tfsProject": "DCS"}
        receipt = {"event_type": "release.build_observed", "created_at": stamp("12:00:00"), "message": "",
                   "metadata": json.dumps(identity | {"buildStartedAt": stamp("08:56:51"), "buildFinishedAt": stamp("08:59:50")})}
        release = {"event_type": "release.completed", "created_at": stamp("09:05:05"), "message": "",
                   "metadata": json.dumps(identity | {"result": "succeeded"})}
        with patch("app.services.task_trace.rows", return_value=[receipt, release]):
            trace = for_request("task")
        timing = stage_timings({"status": "delivered", "task_trace": trace})
        self.assertEqual(timing["release"]["started_at"], stamp("08:56:51"))
        self.assertEqual(timing["release"]["duration_seconds"], 179)

        release["metadata"] = json.dumps(identity | {"buildId": 9, "result": "succeeded"})
        with patch("app.services.task_trace.rows", return_value=[receipt, release]):
            self.assertIsNone(for_request("task")["release"]["build_started_at"])


class TaskExecutionTests(unittest.TestCase):
    def setUp(self):
        from app import db
        from app.config import settings

        self.db = db
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        original = {key: getattr(settings, key) for key in ("data_dir", "seed_demo", "environment")}
        for key, value in dict(data_dir=Path(temporary.name), seed_demo=True, environment="development").items():
            object.__setattr__(settings, key, value)
        self.addCleanup(lambda: [object.__setattr__(settings, key, value) for key, value in original.items()])
        db.init_db()
        self.actor = db.row("SELECT * FROM users WHERE role='admin'")
        self.project = db.row("SELECT * FROM projects")

    def create(self, work_item=61001):
        with patch.object(self.db, "utc_now", return_value=stamp("08:00:00")):
            return self.db.create_delivery_request(self.project, self.actor["id"], work_item, "product_manual_review", [])

    def update(self, request_id, time, **fields):
        with patch.object(self.db, "utc_now", return_value=stamp(time)):
            self.db.update_request(request_id, **fields)

    def test_waiting_merge_freezes_totals_across_repeated_polls_and_resumes_after_each_wait(self):
        from app.main import _analytics, dashboard, mobile_task_summary
        from app.services.delivery import Mailer
        from app.services.task_execution import durations

        request_id = self.create()
        self.update(request_id, "08:01:00", status="developing", started_at=stamp("08:01:00"))
        self.update(request_id, "08:05:00", status="waiting_merge")
        self.update(request_id, "08:20:00", status="waiting_merge", pr_id=12)
        detail = self.db.request_detail(request_id)
        for time in ("08:20:00", "09:05:00"):
            self.assertEqual(durations([detail], now=datetime.fromisoformat(stamp(time)))[request_id], 240)
        self.update(request_id, "09:05:00", status="developing")
        self.update(request_id, "09:07:00", status="waiting_merge")
        self.update(request_id, "09:17:00", status="releasing")
        self.update(request_id, "09:20:00", status="delivered", completed_at=stamp("09:20:00"))

        detail = self.db.request_detail(request_id)
        self.assertEqual(detail["duration_seconds"], 540)
        self.assertEqual(mobile_task_summary(detail, "request")["duration_seconds"], 540)
        recent = next(item for item in dashboard(self.actor, compact=True)["recent"] if item["id"] == request_id)
        self.assertEqual(recent["duration_seconds"], 540)
        analytics = _analytics()
        self.assertEqual(analytics["overview"]["avg_duration_seconds"], 540)
        self.assertEqual(analytics["project_distribution"][0]["avg_duration_seconds"], 540)
        self.assertIn(">9 分<", Mailer().delivery_html(detail))

    def test_cancellation_stops_current_wait_and_overlapping_projects_count_work_once(self):
        from app.services.task_execution import joint_duration

        first, second = self.create(), self.create(61002)
        self.update(first, "08:04:00", status="waiting_merge")
        self.update(second, "08:02:00", status="developing", started_at=stamp("08:02:00"))
        self.update(second, "08:06:00", status="waiting_merge")
        with self.db.transaction() as conn:
            end = stamp("08:09:00")
            conn.execute("UPDATE delivery_requests SET status='cancelled', completed_at=?,updated_at=?",
                         (end, end))
        details = [self.db.request_detail(task_id) for task_id in (first, second)]
        self.assertEqual([item["duration_seconds"] for item in details], [240, 240])
        self.assertEqual(joint_duration(details), 360)

    def test_existing_delivered_task_backfills_merge_wait_once(self):
        request_id = self.create()
        with self.db.transaction() as conn:
            # Restore the pre-upgrade schema in the isolated fixture.
            for trigger in ("task_pr_wait_insert", "task_pr_wait_start", "task_pr_wait_finish"):
                conn.execute(f"DROP TRIGGER {trigger}")
            conn.execute("DROP TABLE task_pr_waits")
            conn.executemany(
                """INSERT INTO delivery_events(request_id,event_type,level,message,created_at) VALUES(?,?,'info','',?)""",
                [(request_id, event, stamp(time)) for event, time in (
                    ("pr.waiting_merge", "08:10:00"), ("pr.merged", "09:00:00"), ("pr.merged", "09:00:30"),
                )],
            )
            conn.execute("UPDATE delivery_requests SET status='delivered', completed_at=?,updated_at=? WHERE id=?",
                         (stamp("09:06:00"), stamp("09:06:00"), request_id))
        for _ in range(2):
            self.db.init_db()
            self.assertEqual(self.db.request_detail(request_id)["duration_seconds"], 960)
            self.assertEqual(len(self.db.rows("SELECT request_id FROM task_pr_waits")), 1)
