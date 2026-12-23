"""Exercise the real Q&A control loop without querying a workspace, model or database."""

import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from app.services import intake_openai, project_qa_runner as runner, qa_research, qa_responses
from app.services.task_cancellation import TaskCancelled


class ResponseTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(runner, "settings", SimpleNamespace(data_dir=folder)))
        self.enterContext(patch.dict(os.environ, {
            "AUTODEV_INTAKE_PROVIDER": "openai", "AUTODEV_INTAKE_MODEL": "fixture-model",
            "AUTODEV_INTAKE_API_KEY": "fixture-key", "AUTODEV_QA_USE_API": "true",
            "AUTODEV_QA_TIMEOUT_SECONDS": "900",
        }))
        self.now = 1234.0
        for module in (runner, qa_research, qa_responses):
            self.enterContext(patch.object(module, "time", SimpleNamespace(monotonic=lambda: self.now)))
        self.requests = []
        self.updates = []
        self.stop = threading.Event()
        self.job = {"id": "test", "mode": "answer", "local_knowledge": True, "images": [],
                    "sources": [], "question": "为什么登录很慢？", "history": [], "projects": []}
        self.sdk = self.enterContext(patch.object(runner, "answer", return_value="备用回复"))
        self.db = self.enterContext(patch.object(qa_research.Dm7Read, "call", return_value="合成证据"))
        self.client = self.enterContext(httpx.Client(transport=httpx.MockTransport(self.respond)))
        self.enterContext(patch.object(intake_openai, "client", return_value=self.client))
        self.frames = []
        self.on_progress = lambda fields: "running"

    def respond(self, request):
        self.requests.append(json.loads(request.content))
        frame = self.frames.pop(0)
        if callable(frame):
            frame = frame()
        if isinstance(frame, int):
            return httpx.Response(frame)
        return httpx.Response(200, text="\n\n".join("data: " + json.dumps(event) for event in frame))

    @staticmethod
    def call(n=1, name="dm7_query"):
        item = {"type": "function_call", "id": f"f{n}", "name": name, "call_id": f"c{n}",
                "arguments": json.dumps({"sql": f"SELECT {n}"})}
        return [{"type": "response.completed", "response": {"status": "completed", "output": [item]}}]

    @staticmethod
    def reply():
        return [
            {"type": "response.output_item.added", "item": {"id": "p", "phase": "commentary"}},
            {"type": "response.output_text.delta", "item_id": "p", "delta": "中间信息"},
            {"type": "response.reasoning_summary_text.delta", "delta": "不可见"},
            {"type": "response.output_text.delta", "delta": "正文"},
            {"type": "response.completed", "response": {"status": "completed", "output": [
                {"type": "message", "phase": "commentary", "content": [{"type": "output_text", "text": "中间信息"}]},
                {"type": "message", "content": [{"type": "output_text", "text": "正文完毕"}]},
            ]}},
        ]

    def project_qa_update(self, job, **fields):
        self.updates.append(fields)
        return {"status": fields["status"] if "status" in fields else self.on_progress(fields)}

    def process(self):
        runner.process_turn(self, self.job, self.stop)
        return self.updates[-1]

    def test_api_synthesizes_after_limit_and_streams_only_visible_text(self):
        self.frames = [self.call(n) for n in range(qa_research.CALL_LIMIT)] + [self.reply()]
        final = self.process()
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["answer"], "正文完毕")
        self.assertEqual(len(final["local_sources"]), 8)
        self.assertEqual(self.db.call_count, 8)
        self.assertNotIn("tools", self.requests[-1])
        self.assertIn("检索阶段已经结束", self.requests[-1]["instructions"])
        self.assertIn("合成证据", self.requests[-1]["input"][-1]["output"])
        self.assertTrue(all(not r["store"] for r in self.requests))
        self.assertIn("检索 8/8 次", str(self.updates))
        self.assertTrue(any(u.get("answer") == "正文" for u in self.updates))
        self.assertNotIn("不可见", str(self.updates))
        self.assertNotIn("中间信息", str(self.updates))
        self.assertNotIn("fixture-key", str(self.requests))
        self.sdk.assert_not_called()

    def test_no_tools_without_grant_and_refuse_unsolicited_call(self):
        self.job["local_knowledge"] = False
        self.frames = [self.call()]
        self.assertEqual(self.process()["answer"], "备用回复")
        self.assertNotIn("tools", self.requests[0])
        self.db.assert_not_called()
        self.assertFalse(self.sdk.call_args.args[0]["local_knowledge"])

    def test_duplicate_does_not_query_again(self):
        self.frames = [self.call(), self.call(), self.reply()]
        self.assertEqual(len(self.process()["local_sources"]), 1)
        self.db.assert_called_once()
        self.assertNotIn("tools", self.requests[-1])

    def test_slow_planning_request_disables_tools_before_reserved_time(self):
        os.environ["AUTODEV_QA_TIMEOUT_SECONDS"] = "200"
        def slow():
            self.now += 110
            return self.call()
        self.frames = [slow, self.reply()]
        self.assertEqual(self.process()["answer"], "正文完毕")
        self.assertIn("tools", self.requests[0])
        self.assertNotIn("tools", self.requests[-1])
        self.db.assert_not_called()

    def test_blocked_read_cannot_hold_up_synthesis_or_append_late_sources(self):
        release = threading.Event()
        def slow_read(*args):
            self.now += runner.RESEARCH_SECONDS
            release.wait(3)
            return "过期的查询结果"
        self.db.side_effect = slow_read
        self.frames = [self.call(), self.reply()]
        with patch.object(qa_research.Dm7Read, "close") as close:
            try:
                final = self.process()
                self.assertEqual(final["answer"], "正文完毕")
                self.assertNotIn("local_sources", final)
                self.assertNotIn("tools", self.requests[-1])
                self.assertNotIn("过期的查询结果", str(self.requests))
                close.assert_not_called()
            finally:
                release.set()

    def test_full_source_budget_ends_research_early(self):
        def results(*args, **kwargs):
            return [{"kind": "file", "title": "示例", "body": "内容"} for _ in range(4)]
        self.job.update(attempt=2, sources=[
            {"kind": "file", "number": i, "title": "旧摘录", "body": "缓存", "locator": ""}
            for i in range(1, 9)
        ])
        for n in range(4):
            request = self.call(n, name="search_local")
            request[0]["response"]["output"][0]["arguments"] = json.dumps({"kind": "files", "query": f"demo{n}"})
            self.frames.append(request)
        self.frames.append(self.reply())
        with patch.object(qa_research, "search_files", side_effect=results) as read:
            final = self.process()
        self.assertEqual(read.call_count, 4)
        self.assertEqual([s["number"] for s in final["local_sources"]], list(range(1, 25)))
        self.assertNotIn("tools", self.requests[-1])

    def test_prior_excerpts_are_preserved_and_new_ones_continue_numbering(self):
        self.job.update(attempt=2, sources=[
            {"kind": "attachment", "number": 1, "title": "附件", "body": "附件内容", "asset_id": "private-id"},
            {"kind": "file", "number": 2, "title": "示例", "body": "上次摘录", "locator": "private-path"},
        ])
        self.frames = [self.call(), 503]
        final = self.process()
        self.assertEqual(final["answer"], "备用回复")
        self.assertEqual([s["number"] for s in final["local_sources"]], [2, 3])
        self.assertIn("上次摘录", str(self.requests[0]))
        self.assertNotIn("private-", str(self.requests[0]))
        fallback = self.sdk.call_args.args[0]
        self.assertFalse(fallback["local_knowledge"])
        self.assertIn("合成证据", runner._prompt(fallback))

    def test_no_transfer_to_other_intake_provider(self):
        os.environ["AUTODEV_INTAKE_PROVIDER"] = "glm"
        self.assertEqual(self.process()["answer"], "备用回复")
        self.assertFalse(self.requests)
        self.assertIn("features.plugins=false", runner.RESTRICTED)
        self.assertIn("features.apps=false", runner.RESTRICTED)

    def test_stop_during_lookup_never_starts_another_request(self):
        self.frames = [self.call()]
        self.on_progress = lambda u: "stopping" if "数据库" in u.get("progress", "") else "running"
        self.assertEqual(self.process()["status"], "stopped")
        self.assertEqual(len(self.requests), 1)
        self.db.assert_not_called()
        self.sdk.assert_not_called()

    def test_sdk_research_deadline_starts_one_tool_free_summary_with_evidence(self):
        os.environ["AUTODEV_QA_USE_API"] = "0"
        def sdk(job, cwd, images, *, progress, cancelled):
            if job["local_knowledge"]:
                reader = qa_research.Research(qa_research.prepare(cwd, job))
                reader.call("dm7_query", {"sql": "SELECT 1"})
                self.now += 180
                self.assertTrue(cancelled())
                raise TaskCancelled()
            self.assertFalse(cancelled())
            self.assertIn("合成证据", runner._prompt(job))
            self.assertEqual(runner._research_options(job, cwd), ())
            return "完成整理"
        self.sdk.side_effect = sdk
        self.assertEqual(self.process()["answer"], "完成整理")
        self.assertEqual(self.sdk.call_count, 2)

    def test_timeout_preserves_partial_and_distinguishes_shutdown(self):
        os.environ["AUTODEV_QA_USE_API"] = "false"
        self.job["local_knowledge"] = False
        def timeout(job, cwd, images, *, progress, cancelled):
            self.now += 301
            self.assertFalse(cancelled())
            progress("正在回答", "已取得的部分回答")
            self.now += 599
            self.assertTrue(cancelled())
            raise TaskCancelled()
        self.sdk.side_effect = timeout
        final = self.process()
        self.assertEqual(final["status"], "failed")
        self.assertEqual(final["answer"], "已取得的部分回答")
        self.assertIn("900 秒", final["error"])
        self.stop.set()
        self.assertIn("执行器已停止", self.process()["error"])
        self.sdk.assert_called_once()
