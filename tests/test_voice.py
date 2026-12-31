"""Voice prompts, platform permissions, and provider contract (offline)."""
import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

import httpx
from fastapi.testclient import TestClient


def audio_sample():
    with BytesIO() as buf:
        with wave.open(buf, "wb") as out:
            out.setparams((1, 2, 24000, 0, "NONE", ""))
            out.writeframes(b"\x01\x02" * 128)
        return buf.getvalue()


class VoiceTests(unittest.TestCase):
    def setUp(self):
        from app import db, main
        from app.config import settings
        from app.services import voice

        self.voice = voice
        self.db = db
        self.main = main
        path = self.enterContext(tempfile.TemporaryDirectory())
        for key, value in dict(data_dir=Path(path), seed_demo=True, environment="development",
                               worker_enabled=False, redis_url="").items():
            self.addCleanup(object.__setattr__, settings, key, getattr(settings, key))
            object.__setattr__(settings, key, value)
        self.enterContext(patch.object(voice, "_key", return_value="private-fixture"))
        self.enterContext(patch.object(voice, "_retry_at", {}))
        self.enterContext(patch.object(voice, "_usage", {}))
        db.init_db()
        self.admin = db.row("SELECT * FROM users WHERE role='admin' LIMIT 1")
        self.pm = db.row("SELECT * FROM users WHERE role='pm' LIMIT 1")
        self.client = self.enterContext(TestClient(main.app))
        self.enterContext(patch.dict(main.app.dependency_overrides, {}))

    def as_user(self, user):
        self.main.app.dependency_overrides[self.main.current_user] = lambda: user

    def test_access_and_no_arbitrary_synthesis(self):
        url = "/api/admin/voice-settings"
        play = "/api/voice/play"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.post(play, json={"cue":"preview"}).status_code, 401)
        with patch.object(self.voice, "_synthesize", return_value=audio_sample()) as call:
            self.as_user(self.pm)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.put(url, json={"voice":"longcheng_v3.1"}).status_code, 403)
            self.assertEqual(self.client.post(play, json={"cue":"preview","voice":"longcheng_v3.1"}).status_code, 403)
            for payload in ({"cue":"preview","text":"secret"}, {"cue":"greet-15"}, {"cue":"<speak>"}, {"text":"secret"}):
                self.assertEqual(self.client.post(play, json=payload).status_code, 422)
            self.as_user({**self.admin, "permissions":{"models":False}})
            self.assertEqual(self.client.post(play, json={"cue":"preview","voice":"longcheng_v3.1"}).status_code, 403)
            self.as_user(self.admin)
            self.assertEqual(self.client.put(url, json={"voice":"other"}).status_code, 422)
            self.assertEqual(self.client.post(play, json={"cue":"failed","voice":"longcheng_v3.1"}).status_code, 403)
            call.assert_not_called()
            preview = self.client.post(play, json={"cue":"preview","voice":"longcheng_v3.1"})
            self.assertEqual(preview.headers["content-type"], "audio/wav")
            self.assertEqual(preview.headers["cache-control"], "no-store")
            self.assertEqual(self.voice.current(), "yuxiaoyun_v3.1")
            data = self.client.put(url, json={"voice":"longcheng_v3.1"}).json()
            self.assertEqual(len(data["voices"]), 6)
            self.assertEqual(self.voice.current(), "longcheng_v3.1")
            self.assertEqual(call.call_count, 1)
            self.as_user(self.pm)
            self.assertNotIn("voices", self.client.get("/api/voice").json())
            result = self.client.post(play, json={"cue":"delivered","voice":None})
            self.assertEqual(result.content, audio_sample())
            call.assert_called_with("private-fixture","longcheng_v3.1",self.voice.PROMPTS["delivered"])
            audit = self.db.row("SELECT detail FROM audit_logs WHERE action='voice.settings_updated'")
            self.assertEqual(json.loads(audit["detail"]), {"model":self.voice.MODEL,"voice":"longcheng_v3.1"})
            self.assertNotIn("private-fixture", str(data) + str(audit))

    def test_failed_previews_never_replace_current_voice_or_expose_keys(self):
        self.as_user(self.admin)
        with patch.object(self.voice, "_synthesize", side_effect=httpx.ReadTimeout("private-fixture")):
            result = self.client.put("/api/admin/voice-settings", json={"voice":"longanlingxin_v3.1"})
            self.assertEqual(result.status_code, 503)
            self.assertNotIn("private-fixture", result.text)
            self.assertEqual(self.voice.current(), "yuxiaoyun_v3.1")
        with patch.object(self.voice, "_key", return_value=""):
            self.assertFalse(self.client.get("/api/voice").json()["configured"])
            self.assertEqual(self.client.post("/api/voice/play", json={"cue":"preview"}).status_code, 503)

    def test_sse_to_pcm_wave_and_incomplete_stream(self):
        raw = bytearray(audio_sample())
        struct.pack_into("<I", raw, 4, 0x7fffffbf)
        struct.pack_into("<I", raw, 40, 0x7fffff9b)
        def frame(data, reason):
            return "data:" + json.dumps({"output":{"audio":{"data":base64.b64encode(data).decode()},
                                                    "finish_reason":reason}}) + "\n\n"
        def response(text):
            return httpx.Response(200, text=text, request=httpx.Request("POST", self.voice.ENDPOINT))
        partial = frame(raw[:60], None) + frame(raw[60:], None)
        with patch.object(httpx, "stream") as stream:
            stream.return_value.__enter__.return_value = response(partial + frame(b"", "stop"))
            self.assertEqual(self.voice.audio("preview", "longanhuan_v3.1"), audio_sample())
            self.assertEqual(stream.call_args.kwargs["json"], {
                "model":"qwen-audio-3.1-tts-flash", "input":{"voice":"longanhuan_v3.1","format":"wav","sample_rate":24000,
                                                  "text":self.voice.PROMPTS["preview"]}})
            stream.return_value.__enter__.return_value = response(partial)
            with self.assertRaises(self.voice.Unavailable):
                self.voice.audio("preview", "xunanchuan_v3.1")
        for bad in [b"bad", raw[:-1], b"RIFF"+bytes(50)]:
            with self.assertRaises(ValueError):
                self.voice._wav(bad)

    def test_parallel_requests_share_one_generation_per_voice_and_text(self):
        with patch.object(self.voice, "_synthesize", return_value=audio_sample()) as call:
            with ThreadPoolExecutor(max_workers=5) as pool:
                data = list(pool.map(lambda _: self.voice.audio("waiting_retry", "yuxiaoyun_v3.1"), range(8)))
            self.assertEqual(data,[audio_sample()]*8)
            self.voice.audio("waiting_stage_recovery", "yuxiaoyun_v3.1")
            self.assertEqual(call.call_count, 1)
            self.voice.audio("waiting_retry", "longcheng_v3.1")
            self.assertEqual(call.call_count, 2)

    def test_greeting_indices_match_both_clients(self):
        root = Path(__file__).resolve().parents[1]
        for rel in ("app/static/orb-character.js", "desktop/src/companion.rs"):
            src = (root/rel).read_text("utf8")
            positions = [src.index(phrase) for phrase in self.voice.GREETINGS]
            self.assertEqual(positions, sorted(positions))
            self.assertEqual(len(set(positions)), 15)

    def test_dictation_accepts_only_bounded_wav_and_returns_the_whole_transcript(self):
        from app.services import live_voice
        self.enterContext(patch.object(live_voice, "polish", return_value="第一句。第二句。"))
        path = "/api/voice/transcribe"
        with BytesIO() as buf:
            with wave.open(buf, "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", ""))
                out.writeframes(b"\x00\x01" * 16000)
            wav = buf.getvalue()
        def send(data, kind="audio/wav"):
            return self.client.post(path, content=data, headers={"Content-Type":kind})
        self.assertEqual(send(wav).status_code, 401)
        self.as_user(self.pm)
        with patch.object(httpx, "post") as post:
            self.assertEqual(send(b"https://invalid.example/audio").status_code, 422)
            self.assertEqual(send(wav, "application/json").status_code, 415)
            self.assertEqual(send(wav[:-1]).status_code, 422)
            self.assertEqual(send(bytes(self.voice.MAX_INPUT + 1)).status_code, 413)
            self.assertEqual(send(audio_sample()).status_code, 422)
            post.assert_not_called()
            post.return_value.json.return_value = {"output":{"sentence":{"text":"第一句。"}, "text":"第一句。第二句。"}}
            response = send(wav)
            self.assertEqual(response.json(), {"text":"第一句。第二句。"})
            self.assertEqual(response.headers["cache-control"], "no-store")
            body = post.call_args.kwargs["json"]
            self.assertEqual(body["model"], "qwen-audio-3.1-asr-flash")
            uri = body["input"]["messages"][0]["content"][0]["input_audio"]["data"]
            self.assertEqual(base64.b64decode(uri.split(",")[1]), wav)
            self.assertEqual(body["parameters"], {"format":"wav","sample_rate":"16000"})
            post.return_value.json.return_value = {"output":{}}
            self.assertEqual(send(wav).status_code, 503)
            post.side_effect = httpx.ReadTimeout("private-fixture")
            self.assertNotIn("private-fixture", send(wav).text)
        self.assertFalse((self.voice.settings.data_dir / "voice").exists())

    def test_read_aloud_is_private_and_uses_selected_voice(self):
        path = "/api/voice/read"
        def send(text):
            return self.client.post(path,json={"text":text})
        self.assertEqual(send("测试").status_code, 401)
        self.as_user(self.pm)
        with patch.object(self.voice, "_synthesize", return_value=audio_sample()) as call:
            self.assertEqual(send("文" * 51).status_code, 422)
            for _ in range(2):
                self.assertEqual(send("测试").content, audio_sample())
            self.assertEqual(call.call_count, 2)
            call.assert_called_with("private-fixture", self.voice.DEFAULT, "测试")
        self.assertFalse((self.voice.settings.data_dir / "voice").exists())
