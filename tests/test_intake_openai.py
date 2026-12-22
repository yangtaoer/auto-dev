"""Synthetic SSE frames only. No keys or network required."""

import json
import os
import unittest
from unittest.mock import Mock, patch

import httpx

from app.services import intake_brain as brain, intake_openai as adapter
from app.services.intake_knowledge import TOOLS


class OpenAIIntakeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "AUTODEV_INTAKE_PROVIDER": "openai",
                    "AUTODEV_INTAKE_API_KEY": "fake",
                    "AUTODEV_INTAKE_MODEL": "",
                    "AUTODEV_INTAKE_EFFORT": "low",
                    "AUTODEV_INTAKE_OPENAI_PROXY": "",
                },
            )
        )
        self.requests = []
        self.frames = []

        def reply(request):
            self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
            self.requests.append(json.loads(request.content))
            return httpx.Response(
                200,
                text="\n\n".join(
                    "data: " + json.dumps(f, ensure_ascii=False) for f in self.frames
                ),
            )

        client = self.enterContext(httpx.Client(transport=httpx.MockTransport(reply)))
        self.enterContext(patch.object(adapter, "client", return_value=client))
        self.progress = Mock()
        self.tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["inputSchema"],
                },
            }
            for t in TOOLS
        ]

    @staticmethod
    def finished(items):
        return {
            "type": "response.completed",
            "response": {"status": "completed", "output": items},
        }

    def test_stateless_tool_roundtrip_with_image_and_streaming_progress(self):
        msgs = [
            {"role": "system", "content": "只读核实"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "月报"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,AA=="},
                    },
                ],
            },
        ]
        items = [
            {"id": "rs_demo", "type": "reasoning", "encrypted_content": "test-only"},
            {
                "id": "fc_123",
                "type": "function_call",
                "name": "lookup_rules",
                "call_id": "call_1",
                "arguments": '{"query":"月报"}',
            },
        ]
        self.frames = [
            {"type": "response.reasoning_summary_text.delta", "delta": "private"},
            self.finished(items),
        ]
        first = brain.stream(msgs, self.tools, self.progress)
        req = self.requests[0]
        self.assertEqual(req["model"], "gpt-6.3-astra")
        self.assertFalse(req["store"])
        self.assertFalse(req["parallel_tool_calls"])
        self.assertEqual(req["instructions"], "只读核实")
        self.assertEqual(req["input"][0]["content"][1]["type"], "input_image")
        self.assertEqual(req["tools"][0]["name"], "lookup_rules")
        self.assertEqual(first["tool_calls"][0]["id"], "call_1")
        self.progress.assert_not_called()
        msgs.extend(
            [first, {"role": "tool", "tool_call_id": "call_1", "content": "每月"}]
        )
        text = '{"reply":"已找到规则","checks":[]}'
        self.frames = [
            {"type": "response.output_text.delta", "delta": text},
            self.finished(
                [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": text}],
                    }
                ]
            ),
        ]
        final = brain.stream(msgs, None, self.progress)
        self.assertNotIn("tools", self.requests[1])
        self.assertEqual(self.requests[1]["input"][1:3], items)
        self.assertEqual(
            self.requests[1]["input"][-1],
            {"type": "function_call_output", "call_id": "call_1", "output": "每月"},
        )
        self.assertEqual(final, {"role": "assistant", "content": text})
        self.progress.assert_called_once_with("正在整理需求与验收", "已找到规则")

    def test_rejects_extra_tools_unauthorized_calls_and_partial_answers(self):
        call = {
            "type": "function_call",
            "name": "lookup_rules",
            "call_id": "t",
            "arguments": "{}",
        }
        for frames, tools in [
            ([self.finished([call, call])], self.tools),
            ([self.finished([call])], None),
            ([self.finished([{**call, "name": "other"}])], self.tools),
            ([{"type": "response.output_text.delta", "delta": "partial"}], None),
            ([{"type": "response.incomplete"}], None),
            ([{"type": "response.failed", "error": {"message": "private"}}], None),
        ]:
            self.frames = frames
            with self.assertRaises(brain.IntakeError) as cm:
                brain.stream([], tools, self.progress)
            self.assertNotIn("private", str(cm.exception))

    def test_nonlocal_proxy_rejected(self):
        with self.assertRaises(brain.IntakeError):
            self.enterContext(self.original_client("http://external.invalid:8080"))

    original_client = staticmethod(adapter.client)

    def test_key_and_proxy_not_in_payload_or_subprocess(self):
        from app.services.process_env import sanitized_process_env

        self.frames = [
            self.finished(
                [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "{}"}],
                    }
                ]
            )
        ]
        brain.stream([], None, self.progress, deep=True)
        self.assertNotIn("fake", json.dumps(self.requests))
        self.assertEqual(self.requests[0]["reasoning"]["effort"], "high")
        self.assertNotIn("AUTODEV_INTAKE_OPENAI_PROXY", sanitized_process_env())
        self.assertNotIn("AUTODEV_INTAKE_API_KEY", sanitized_process_env())
