"""Replay TFS read interruptions without contacting TFS or deploying anything."""

from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
import os
import subprocess
import sys
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from app.services import (
    pipeline_release,
    stage_recovery,
    system_release_runner,
    task_trace,
)
from app.services import tfs_pipeline_runner as runner
from app.services import tfs_query, tfs_release_integrity


def response(data):
    return BytesIO(json.dumps(data).encode())


def denied(code=401, headers=None):
    return HTTPError(
        "https://example.invalid/?secret=not-for-logs",
        code,
        "denied",
        headers or {},
        BytesIO(b"private error body"),
    )


class PipelineReadTests(unittest.TestCase):
    def setUp(self):
        self.client = runner.TfsBuildClient(
            "https://example.invalid", "DCOMS", "fake-test-token"
        )
        self.open = self.enterContext(patch.object(runner, "urlopen"))
        self.sleep = self.enterContext(patch.object(tfs_query.time, "sleep"))
        self.output = self.enterContext(redirect_stderr(StringIO()))

    def test_same_id_after_transient_401_and_network_failure(self):
        self.open.side_effect = [
            response({"id": 71, "status": "inProgress"}),
            denied(),
            URLError("temporary"),
            response({"id": 71, "status": "completed", "result": "succeeded"}),
        ]
        result = runner.wait_for_build(self.client, 71, 10, 600)
        self.assertEqual(result["result"], "succeeded")
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [10, 3, 8])
        self.assertEqual(self.open.call_count, 4)
        for call in self.open.call_args_list:
            request = call.args[0]
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.full_url, self.client.api_url("builds/71"))
        log = self.output.getvalue()
        self.assertIn("HTTP 401", log)
        self.assertIn("查询恢复", log)
        self.assertNotIn("private", log)
        self.assertNotIn("not-for-logs", log)

    def test_writes_never_replayed_and_auth_body_never_echoed(self):
        for error in (denied(), denied(403), denied(503), URLError("no reply")):
            with self.subTest(error=type(error)):
                self.open.reset_mock()
                self.open.side_effect = error
                with self.assertRaises(RuntimeError) as caught:
                    self.client.queue_build(12, "refs/heads/dev")
                if getattr(error, "code", None) in (401, 403):
                    self.assertNotIn("private", str(caught.exception))
                self.open.assert_called_once()
                self.assertEqual(self.open.call_args.args[0].method, "POST")
                self.sleep.assert_not_called()

    def test_explicit_forbidden_does_not_retry_or_reveal_body(self):
        self.open.side_effect = denied(403)
        with self.assertRaisesRegex(
            tfs_query.TfsQueryInterrupted, "Build #23.*HTTP 403"
        ) as caught:
            self.client.get_build(23)
        self.assertNotIn("private", str(caught.exception))
        self.sleep.assert_not_called()

    def test_preflight_retries_are_short_and_do_not_create_a_build(self):
        self.open.side_effect = [denied() for _ in range(4)]
        with self.assertRaises(tfs_query.TfsQueryInterrupted) as caught:
            self.client.get_definition(9593)
        self.assertEqual(caught.exception.retries, 3)
        self.assertIsNone(caught.exception.build_id)
        self.assertTrue(
            all(c.args[0].method == "GET" for c in self.open.call_args_list)
        )

    def test_progress_does_not_hide_recovery_or_the_next_build_result(self):
        from app.orchestrator import Worker

        worker = Worker.__new__(Worker)
        worker.store = Mock()
        publish = worker.progress_output("task", "release.output")
        with patch("app.orchestrator.time.monotonic", return_value=20):
            publish("build 71: status=inProgress result=None")
            publish("TFS 查询重试 · Build #71 状态读取遇到 HTTP 401")
            publish("TFS 查询恢复 · Build #71 状态已取得，继续原流程")
            publish("build 71: status=completed result=succeeded")
        reports = [call.args[2] for call in worker.store.add_event.call_args_list]
        self.assertEqual(len(reports), 4)
        self.assertIn("HTTP 401", reports[1])
        self.assertIn("查询恢复", reports[2])
        self.assertIn("构建成功", reports[3])

    def test_backoff_cannot_outlive_poll_deadline(self):
        self.open.side_effect = denied()
        with self.assertRaisesRegex(tfs_query.TfsQueryInterrupted, "Build #13.*401"):
            runner.wait_for_build(self.client, 13, 1, 2)
        self.sleep.assert_not_called()
        self.open.assert_called_once()
        self.assertLessEqual(self.open.call_args.kwargs["timeout"], 2)

    def test_artifact_retry_obeys_throttling_and_preserves_missing_artifacts(self):
        self.open.side_effect = [
            denied(429, {"Retry-After": "17"}),
            response({"value": []}),
        ]
        self.assertEqual(self.client.get_artifacts(72), [])
        self.sleep.assert_called_once_with(17)
        plan = dict(tfsProject="DCOMS", purpose="delivery", expectedArtifact="drop")
        result = runner.completed_build_result(
            plan,
            "https://example.invalid",
            "queued",
            {"id": 72, "result": "succeeded"},
            [],
        )
        self.assertEqual(runner.build_result_exit_code(result), 4)

    def test_cannot_substitute_different_build_after_recovery(self):
        self.open.side_effect = [
            denied(),
            response({"id": 101, "status": "completed", "result": "succeeded"}),
        ]
        with self.assertRaisesRegex(RuntimeError, "编号.*不一致"):
            runner.wait_for_build(self.client, 100, 1, 30)

    def test_missing_access_to_dependency_proof_does_not_queue_replacement(self):
        client = Mock()
        client.recent_builds.return_value = [
            {"id": 11, "status": "completed", "result": "succeeded"}
        ]
        client.get_build.side_effect = tfs_query.TfsQueryInterrupted(
            "DCOMS", 11, "状态", 401, 8
        )
        guard = tfs_release_integrity.ReleaseIntegrity.__new__(
            tfs_release_integrity.ReleaseIntegrity
        )
        with patch.object(tfs_release_integrity, "build_matches", return_value=True):
            with self.assertRaises(tfs_query.TfsQueryInterrupted):
                runner.guarded_build(
                    client,
                    {"purpose": "dependency", "definitionId": 1},
                    None,
                    guard,
                    SimpleNamespace(force_new=False),
                )
        client.queue_build.assert_not_called()

    def workflow(self, *, persistent=False, failed=False):
        catalog = {
            "projects": [
                {
                    "standardName": "样例",
                    "pipelines": [
                        dict(
                            definitionId=i,
                            name=name,
                            purpose="delivery",
                            tfsProject="DCOMS",
                            stage=1,
                            sourceBranch="refs/heads/dev",
                            artifactName="drop",
                        )
                        for i, name in [(9592, "后端"), (9593, "前端")]
                    ],
                }
            ]
        }
        posts, reads = [], []

        def tfs(request, timeout):
            path = urlsplit(request.full_url).path.split("/build/")[1]
            if request.method == "POST":
                self.assertEqual(path, "builds")
                definition = json.loads(request.data)["definition"]["id"]
                posts.append(definition)
                return response({"id": {9592: 1281412, 9593: 1281413}[definition]})
            if path.endswith("/artifacts"):
                return response({"value": [{"name": "drop"}]})
            bid = int(path.split("/")[-1])
            reads.append(bid)
            if bid == 1281413:
                if reads.count(bid) == 1:
                    return response({"id": bid, "status": "inProgress"})
                if persistent or reads.count(bid) == 2:
                    raise denied()
            return response(
                {
                    "id": bid,
                    "status": "completed",
                    "result": "failed" if failed and bid == 1281413 else "succeeded",
                }
            )

        self.open.side_effect = tfs
        argv = [
            "runner",
            "--confirm-run",
            "--project-name",
            "样例",
            "--base-url",
            "https://example.invalid",
        ]
        with (
            patch.dict(os.environ, {"TFS_PAT": "fake-test-token"}),
            patch.object(sys, "argv", argv),
            patch.object(runner, "load_json", return_value=catalog),
            patch.object(runner, "live_check", return_value=({}, None)),
            patch.object(runner, "attach_deployment14") as deploy,
            redirect_stdout(StringIO()) as out,
        ):
            code = runner.main()
        self.assertEqual(posts, [9592, 9593])
        self.assertEqual(reads[:4], [1281412, 1281413, 1281413, 1281413])
        self.assertEqual(deploy.call_count, 0 if (persistent or failed) else 2)
        return code, json.loads(out.getvalue())

    def test_parallel_workflow_recovers_without_requeue_or_duplicate_deployment(self):
        code, data = self.workflow()
        self.assertEqual(code, 0)
        self.assertEqual([d["buildId"] for d in data["deliveries"]], [1281412, 1281413])
        self.assertTrue(all(d["artifactValid"] for d in data["deliveries"]))

    def test_real_build_failure_after_recovery_still_blocks_deployment(self):
        code, data = self.workflow(failed=True)
        self.assertEqual(code, 3)
        self.assertEqual(data["deliveries"][-1]["result"], "failed")

    def test_persistent_401_retains_receipts_and_never_reruns_workflow(self):
        code, data = self.workflow(persistent=True)
        self.assertEqual(code, 1)
        self.assertEqual(data["queryFailure"]["retries"], len(tfs_query.RETRY_DELAYS))
        self.assertEqual(data["buildId"], 1281413)
        self.assertIn("HTTP 401", data["message"])
        self.assertNotIn("private", str(data))
        service = pipeline_release.TfsPipelineReleaseService()
        fake = SimpleNamespace(
            tfs_pat="fake-test-token", tfs_pipeline_timeout_seconds=300
        )
        process = subprocess.CompletedProcess(
            [], code, json.dumps(data), self.output.getvalue()
        )
        with (
            patch.object(pipeline_release, "settings", fake),
            patch.object(
                pipeline_release.subprocess, "run", return_value=process
            ) as run,
            patch.object(service, "_build_failure_diagnostics") as diagnostics,
        ):
            with self.assertRaisesRegex(
                pipeline_release.TfsPipelineReleaseError, "Build #1281413.*401"
            ) as caught:
                service.run("样例")
        run.assert_called_once()
        diagnostics.assert_not_called()
        self.assertFalse(caught.exception.transient)
        metadata = stage_recovery.failed_release_metadata(caught.exception.result)
        event = dict(
            event_type="release.failed",
            created_at="2026-12-25",
            message=data["message"],
            metadata=json.dumps(metadata),
        )
        with patch.object(task_trace, "rows", return_value=[event]):
            trace = task_trace.for_request("job")["release"]
        self.assertEqual(trace["result"], "unconfirmed")
        self.assertEqual(
            [x["result"] for x in trace["deliveries"]], ["succeeded", "unconfirmed"]
        )
        self.assertIn("buildId=1281413", trace["results_url"])
        store = Mock()
        job = dict(
            id="job",
            simulation_mode=False,
            project_name="样例",
            plan={"integrity_required": False, "sha256": "a" * 64},
        )
        store.update_system_release.return_value = {"status": "running"}
        with patch.object(
            system_release_runner, "TfsPipelineReleaseService"
        ) as adapter:
            adapter.return_value.run.side_effect = caught.exception
            system_release_runner.execute(store, job, Event())
        self.assertEqual(
            store.update_system_release.call_args.kwargs["status"], "interrupted"
        )
