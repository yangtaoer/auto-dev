import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect


class MockRecognizer:
    def __init__(self):
        self.events = asyncio.Queue()
        self.commands = []
        self.data = []

    async def send(self, raw):
        if isinstance(raw, bytes):
            self.data.append(raw)
            await self.emit("result-generated", sentence_id=1, text="正在输入", sentence_end=False)
        else:
            obj = json.loads(raw)
            self.commands.append(obj)
            if obj["header"]["action"] == "run-task":
                await self.emit("task-started")
            else:
                await self.emit("result-generated", sentence_id=1, text="错别自", sentence_end=True)
                await self.emit("task-finished")

    async def emit(self, event, **kw):
        await self.events.put(json.dumps({"header":{"event":event}, "payload":{"output":{"sentence":kw}}}))

    async def recv(self):
        return await self.events.get()

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.recv()


class LiveTests(unittest.TestCase):
    def setUp(self):
        from app import main
        from app.services import live_voice, voice

        self.live = live_voice
        self.voice = voice
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name,value in {"data_dir":work, "worker_enabled":False, "redis_url":"", "seed_demo":False}.items():
            self.addCleanup(object.__setattr__,main.settings,name,getattr(main.settings,name))
            object.__setattr__(main.settings,name,value)
        self.client = self.enterContext(TestClient(main.app, base_url="http://testserver"))
        self.actor = self.enterContext(patch.object(main, "get_session_user",
            return_value={"id": 4, "role":"pm", "permissions":{"requirements":True}}))
        self.enterContext(patch.object(voice, "_key", return_value="private-fixture"))
        self.enterContext(patch.object(voice, "_usage", {}))
        self.recognizer = MockRecognizer()
        @asynccontextmanager
        async def connect(*args, **kwargs):
            yield self.recognizer
        self.enterContext(patch.object(live_voice, "connect", connect))

    def test_incremental_result_then_correction_and_no_private_metadata(self):
        with patch.object(self.live, "polish", return_value="错别字。") as edit:
            with self.client.websocket_connect("/api/voice/live") as ws:
                ws.send_bytes(bytes(16000))
                self.assertEqual(ws.receive_json(), {"type":"partial", "text":"正在输入"})
                edit.assert_not_awaited()
                ws.send_text("finish")
                self.assertEqual(ws.receive_json()["text"], "错别自")
                self.assertEqual(ws.receive_json(), {"type":"final", "text":"错别字。"})
                edit.assert_awaited_once_with("错别自", "private-fixture")
        commands = self.recognizer.commands
        self.assertEqual([c["header"]["action"] for c in commands], ["run-task", "finish-task"])
        self.assertEqual(commands[0]["header"]["task_id"], commands[1]["header"]["task_id"])
        self.assertTrue(commands[0]["payload"]["parameters"]["intermediate_result_enabled"])

    def test_access_and_origin(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/api/voice/live", headers={"Origin":"https://other.invalid"}):
                pass
        for user in (None, {"id": 4, "role":"pm", "permissions":{"models":True}}):
            self.actor.return_value = user
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect("/api/voice/live"):
                    pass
        self.assertEqual(self.recognizer.commands, [])

    def test_cancel_never_finishes_or_edits(self):
        with patch.object(self.live,"polish") as edit:
            with self.client.websocket_connect("/api/voice/live") as ws:
                ws.send_bytes(bytes(3200))
                self.assertEqual(ws.receive_json()["type"], "partial")
                ws.close()
            edit.assert_not_awaited()
            self.assertEqual(len(self.recognizer.commands), 1)

    def test_malformed_and_short_audio_do_not_reach_editor(self):
        with patch.object(self.live,"polish") as edit:
            for value in ("finish", "anything", b"1", bytes(32002)):
                with self.client.websocket_connect("/api/voice/live") as ws:
                    if isinstance(value, str):
                        ws.send_text(value)
                    else:
                        ws.send_bytes(value)
                    self.assertEqual(ws.receive_json(), {"type":"error"})
            edit.assert_not_awaited()

    def test_partial_replacement_order_and_pause(self):
        transcript = self.live.Sentences()
        transcript.update({"sentence_id":1, "text":"这"})
        transcript.update({"sentence_id":1, "text":"这是"})
        self.assertEqual(transcript.text(), "这是")
        transcript.update({"sentence_id":1, "text":"这是第一段。","end_time":4200,"sentence_end":True})
        transcript.update({"sentence_id":2, "text":"第二段","begin_time":6100})
        self.assertFalse(transcript.update({"sentence_id":1, "text":"重放"}))
        self.assertEqual(transcript.text(), "这是第一段。\n第二段")
        self.assertEqual(transcript.text(final=True), "这是第一段。")

    def test_correction_safeguards(self):
        text = "不要修该 TFS-103 的 v2.3 权限。"
        edited = text.replace("该","改")
        self.assertEqual(self.live.safe_edit(text,edited), edited)
        for result in [edited.replace("不要","请"), edited.replace("103","203"), edited.replace("v2.3","v2.4"), "好的。"]:
            self.assertEqual(self.live.safe_edit(text,result), text)
        self.assertEqual(self.live.paragraphs("第一点，确认。第二点，检查。"), "第一点，确认。\n第二点，检查。")
        self.assertEqual(self.live.paragraphs("检查登陆夜的按钮。"), "检查登录页的按钮。")

    def test_voice_ui_uses_plain_labels(self):
        root = Path(__file__).resolve().parents[1]
        for name in ["app/templates/index.html", "app/templates/voice.html", "app/static/dictation.js",
                     "app/static/voice.js", "desktop/src/main.rs", "desktop/src/admin.rs",
                     "desktop/ui/conversation.slint", "desktop/ui/settings.slint","desktop/ui/workspace.slint"]:
            self.assertNotRegex((root/name).read_text("utf8"), re.compile("千问|百炼|阿里云|qwen|dashscope",re.I))
        info = self.voice.describe(admin=True)
        self.assertEqual(set(info), {"voice","label","configured","voices"})
        self.assertNotRegex(json.dumps(info),"private-fixture|qwen|dashscope")


class EditTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_keeps_original_and_verified_edit_is_used(self):
        from app.services import live_voice
        source = "先修复错别自。第二点，保留 123。"
        fixed = "先修复错别字。\n第二点，保留 123。"
        with patch.object(httpx.AsyncClient,"post",new_callable=AsyncMock) as post:
            post.return_value = httpx.Response(200,request=httpx.Request("POST",live_voice.EDIT_URL),
                json={"choices":[{"finish_reason":"stop","message":{"content":fixed}}]})
            self.assertEqual(await live_voice.polish(source,"test"),fixed)
            post.side_effect = httpx.ReadTimeout("private-fixture")
            self.assertEqual(await live_voice.polish(source,"test"),live_voice.paragraphs(source))
