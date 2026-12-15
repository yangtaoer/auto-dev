"""Transport faults must not reopen the delivery workflow."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import httpx


def event(method, **payload):
    return SimpleNamespace(method=method, payload=payload)


def completed():
    return iter([
        event("item/completed", item={"type": "agentMessage", "text": '{"summary":"verified","decision":"completed"}'}),
        event("turn/completed", turn={"status": "completed"}),
    ])


def failure(**details):
    return iter([event("turn/completed", turn={"status": "failed", "error": details})])


class DevelopmentRetryTests(unittest.TestCase):
    def setUp(self):
        from app.services.codex_runner import CodexRunner

        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.client = self.enterContext(patch("openai_codex.Codex")).return_value.__enter__.return_value
        self.thread = MagicMock(id="thread-1")
        self.client.thread_start.return_value = self.client.thread_resume.return_value = self.thread
        self.stream = self.thread.turn.return_value.stream
        self.enterContext(patch("app.services.codex_runner.resolve_codex_runtime",
                                return_value={"version": "test", "path": "test.exe"}))
        self.enterContext(patch("app.services.codex_runner.discover_dm7_plugin",
                                return_value=SimpleNamespace(available=False, message="offline", config_overrides=())))
        self.enterContext(patch("app.services.codex_runner.settings", SimpleNamespace(codex_api_key="")))
        self.runner = CodexRunner()
        self.events = []
        self.waits = []
        self.started = []
        self.options = dict(
            cwd=Path(self.directory), work_item={"id": 1774832, "title": "测试网络中断"}, project={},
            model_config={"model": "gpt-6.3-astra", "effort": "max", "service_tier": "priority"},
            on_event=lambda kind, message: self.events.append((kind, message)),
            retry_wait=self.waits.append, on_thread_started=self.started.append,
        )

    def test_real_handshake_outage_delays_only_the_failed_event(self):
        from app.services.development_retry import DevelopmentProgress
        from app.store import RemoteStore

        store = RemoteStore("https://control.example.test", "test-only", "test-runner")
        self.addCleanup(store.close)
        seen = []
        def upload(request):
            seen.append(json.loads(request.content))
            if len(seen) == 1:
                raise httpx.ConnectTimeout("_ssl.c:993: The handshake operation timed out")
            return httpx.Response(200, json={"ok": True})

        store.client.close()
        store.client = httpx.Client(base_url="https://control.example.test", transport=httpx.MockTransport(upload))
        progress = DevelopmentProgress(store, "task", threading.Event())
        self.options["on_event"] = progress
        self.stream.return_value = completed()
        with patch("app.services.development_retry.time.monotonic", return_value=1):
            result = self.runner.run(**self.options)
            self.assertEqual(len(seen), 1)
            progress.finish()
        self.assertEqual(result.result["summary"], "verified")
        self.assertEqual(seen[0], seen[1])
        self.assertEqual(len({x["event_id"] for x in seen[1:]}), len(seen) - 1)
        self.assertEqual(seen[-1]["event_type"], "devcore.progress_recovered")
        self.thread.turn.assert_called_once()
        self.client.thread_resume.assert_not_called()

    def test_stream_disconnect_reuses_workspace_model_and_thread_without_replaying_partial_result(self):
        def broken():
            yield event("item/completed", item={"type": "agentMessage", "text": '{"summary":"partial"}'})
            raise TimeoutError("_ssl.c:993: The handshake operation timed out")
        self.stream.side_effect = [broken(), completed()]
        outcome = self.runner.run(**self.options)
        self.assertEqual(outcome.result["summary"], "verified")
        self.assertEqual(self.started, ["thread-1"])
        self.client.thread_start.assert_called_once()
        options = dict(self.client.thread_start.call_args.kwargs)
        options.pop("service_name")
        self.client.thread_resume.assert_called_once_with("thread-1", **options)
        self.assertEqual(self.client.thread_resume.call_args.kwargs["cwd"], self.directory)
        first, second = self.thread.turn.call_args_list
        self.assertEqual(first.kwargs, second.kwargs)
        self.assertIn("只完成剩余工作", second.args[0][0].text)
        self.assertEqual(sum(self.waits), 5)
        kinds = [e[0] for e in self.events]
        self.assertIn("devcore.connection_retry", kinds)
        self.assertIn("devcore.connection_restored", kinds)

    def test_early_end_and_native_retry_are_bounded(self):
        self.stream.side_effect = [
            iter([]),
            failure(codexErrorInfo={"responseStreamDisconnected": {"httpStatusCode": 502}}),
            httpx.ReadError("connection reset"),
            failure(message="timeout Bearer sensitive-credential"),
        ]
        with self.assertRaisesRegex(RuntimeError, "自动重试 3 次") as error:
            self.runner.run(**self.options)
        self.assertNotIn("sensitive-credential", str(error.exception))
        self.assertEqual(self.thread.turn.call_count, 4)
        self.assertEqual(self.client.thread_resume.call_count, 3)
        self.assertEqual(sum(self.waits), 50)
        self.assertEqual(len([k for k, _ in self.events if k == "devcore.connection_retry"]), 3)

    def test_sdk_retry_and_success_do_not_start_a_second_turn(self):
        self.stream.return_value = iter([
            event("error", willRetry=True, error={"message": "connection reset"}),
            *completed(),
        ])
        self.runner.run(**self.options)
        self.thread.turn.assert_called_once()
        self.assertFalse(self.waits)

    def test_nonretryable_errors_and_cancellation_are_terminal(self):
        for error in [
            {"message": "unauthorized connection", "httpStatusCode": 401},
            {"message": "timeout", "codexErrorInfo": "usageLimitExceeded"},
            {"message": "CERTIFICATE_VERIFY_FAILED"},
            {"message": "unsupported config", "httpStatusCode": 400},
            {"message": "timeout", "codexErrorInfo": "contextWindowExceeded"},
        ]:
            with self.subTest(error=error):
                self.stream.return_value = failure(**error)
                with self.assertRaises(RuntimeError):
                    self.runner.run(**self.options)
        self.assertFalse(self.waits)
        self.client.thread_resume.assert_not_called()

    def test_cancel_during_backoff_stops_before_resume(self):
        from app.services.task_cancellation import TaskCancelled
        self.stream.return_value = failure(message="connection reset")
        with self.assertRaises(TaskCancelled):
            self.runner.run(**self.options, is_cancelled=lambda: bool(self.waits))
        self.assertLess(sum(self.waits), 5)
        self.client.thread_resume.assert_not_called()

    def test_ambiguous_database_write_is_not_repeated(self):
        writes = []
        self.stream.return_value = iter([
            event("item/started", item={"type": "mcpToolCall", "tool": "dm7_execute", "id": "one",
                                       "arguments": {"sql": "UPDATE sample SET title='private'"}}),
            *failure(message="connection reset"),
        ])
        with self.assertRaisesRegex(RuntimeError, "数据库写入未确认"):
            self.runner.run(**self.options, on_database_write=writes.append)
        self.assertEqual(len(writes), 1)
        self.assertNotIn("private", str(writes))
        self.client.thread_resume.assert_not_called()

    def test_callback_failure_is_never_misclassified_as_a_model_failure(self):
        self.stream.return_value = completed()
        def publish(kind, _text):
            if kind == "devcore.event":
                raise RuntimeError("local audit timeout")
        self.options["on_event"] = publish
        with self.assertRaisesRegex(RuntimeError, "^local audit timeout$"):
            self.runner.run(**self.options)
        self.thread.turn.assert_called_once()
        self.client.thread_resume.assert_not_called()

    def test_control_plane_retry_preserves_the_completed_turn(self):
        from app.services.development_retry import CloudUnavailable
        self.stream.return_value = completed()
        status = Mock(side_effect=[False, CloudUnavailable("云端连接失败"), False])
        result = self.runner.run(**self.options, is_cancelled=status)
        self.assertEqual(result.thread_id, "thread-1")
        self.assertEqual(self.waits, [5])
        self.thread.turn.assert_called_once()

    def test_worker_checkpoints_thread_before_running_and_retries_only_result_persistence(self):
        from app.orchestrator import Worker
        from app.services.development_retry import CloudUnavailable, DevelopmentProgress

        store = Mock(remote=True)
        store.get_status.return_value = "developing"
        worker = Worker(store=store)
        waits = []
        worker.stop_event.wait = waits.append
        saved = []

        def update(request_id, **values):
            self.assertEqual(request_id, "test-transport")
            saved.append(values)
            if len(saved) == 2:
                raise CloudUnavailable("connection reset")

        def read():
            self.assertEqual(saved, [{"codex_thread_id": "thread-1"}])
            return completed()

        self.stream.side_effect = read
        store.update_request.side_effect = update
        result = worker._run_with_recovery(
            request_id="test-transport", repository_states=[], task_type="analysis",
            cwd=Path(self.directory), work_item=self.options["work_item"], project={},
            on_event=DevelopmentProgress(store, "test-transport", worker.stop_event),
            model_config=self.options["model_config"],
        )
        self.assertEqual(waits, [5])
        self.assertEqual(saved[1], saved[2])
        self.assertEqual(saved[2]["result_summary"], result.result["summary"])
        self.thread.turn.assert_called_once()
        store.notify.assert_not_called()
        store.release_claim.assert_not_called()

    def test_progress_backoff_is_ordered_and_bounded_during_a_long_outage(self):
        from app.services.development_retry import CloudUnavailable, DevelopmentProgress
        store = Mock()
        store.add_event.side_effect = CloudUnavailable("TLS handshake timeout")
        stop = threading.Event()
        stop.wait = Mock(return_value=False)
        progress = DevelopmentProgress(store, "task", stop)
        with patch("app.services.development_retry.time.monotonic", return_value=0):
            for i in range(200):
                progress("devcore.event", str(i))
        self.assertEqual(store.add_event.call_count, 1)
        self.assertEqual(len(progress.pending), 128)
        progress.finish()
        self.assertEqual([args.args[0] for args in stop.wait.call_args_list], [5, 15, 30])
        store.add_event.side_effect = None
        store.reset_mock()
        progress.finish()
        sent = [call.args[2] for call in store.add_event.call_args_list]
        self.assertEqual(sent[:-1], [str(i) for i in range(72, 200)])
        self.assertIn("72", sent[-1])

    def test_thread_open_failure_retries_before_submitting_any_input(self):
        self.client.thread_start.side_effect = [httpx.ConnectTimeout("handshake timed out"), self.thread]
        self.stream.return_value = completed()
        self.runner.run(**self.options)
        self.assertEqual(self.client.thread_start.call_count, 2)
        self.thread.turn.assert_called_once()
        self.assertIn("测试网络中断", self.thread.turn.call_args.args[0][0].text)
        self.assertEqual(self.started, ["thread-1"])

    def test_completed_write_receipts_are_kept_in_continuation_without_sql(self):
        self.stream.side_effect = [iter([
            event("item/completed", item={"type": "mcpToolCall", "tool": "dm7_execute", "id": "receipt",
                                          "arguments": {"sql": "UPDATE sample SET title='private'"},
                                          "status": "completed"}),
            *failure(message="connection reset"),
        ]), completed()]
        self.runner.run(**self.options)
        prompt = self.thread.turn.call_args.args[0][0].text
        self.assertIn("receipt", prompt)
        self.assertNotIn("private", prompt)
        self.assertNotIn("UPDATE sample", prompt)

    def test_unknown_disconnect_never_falls_back_to_a_new_thread(self):
        self.stream.return_value = failure(message="connection reset")
        self.client.thread_resume.return_value = MagicMock(id="different")
        with self.assertRaisesRegex(RuntimeError, "会话与原任务不一致"):
            self.runner.run(**self.options)
        self.client.thread_start.assert_called_once()
        self.thread.turn.assert_called_once()
        self.client.thread_resume.return_value.turn.assert_not_called()
