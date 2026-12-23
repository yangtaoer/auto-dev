from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from PIL import Image


class ProjectQaTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app import db, main
        from app.services import project_qa

        self.db, self.service = db, project_qa
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = main.settings
        changes = {
            "data_dir": folder, "worker_enabled": False, "seed_demo": True,
            "environment": "development", "runner_token": "project-qa-test-token", "redis_url": "",
        }
        old = {key: getattr(settings, key) for key in changes}
        for key, value in changes.items():
            object.__setattr__(settings, key, value)
        self.addCleanup(lambda: [object.__setattr__(settings, key, value) for key, value in old.items()])
        db.init_db()
        self.actor = db.row("SELECT * FROM users WHERE role='pm'")
        self.admin = db.row("SELECT * FROM users WHERE role='admin'")
        self.project = db.row("SELECT * FROM projects ORDER BY id LIMIT 1")
        self.client = self.enterContext(TestClient(main.app))
        session, _ = db.create_session(self.actor["id"])
        self.client.cookies.set("autodev_session", session)
        self.headers = {"Authorization": "Bearer project-qa-test-token"}
        self.conversation_id = str(uuid4())
        self.conversations = "/api/project-qa/conversations"
        self.path = f"{self.conversations}/{self.conversation_id}"
        self.runner_path = "/api/runner/project-qa"
        self.create()

    @staticmethod
    def png():
        data = BytesIO()
        with Image.new("RGB", (120, 72), "#f5f7f0") as image:
            image.save(data, "PNG")
        return data.getvalue()

    def create(self, project_key=""):
        response = self.client.post(self.conversations, json={"id": self.conversation_id, "project_key": project_key})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["conversation"]

    def test_groups_and_titles_are_private_and_the_start_time_is_preserved(self):
        group_response = self.client.post("/api/project-qa/groups", json={"name": "发版答疑"})
        self.assertEqual(group_response.status_code, 201, group_response.text)
        group = group_response.json()["group"]
        original = self.detail()["conversation"]
        response = self.client.patch(self.path, json={"title": "打包记录", "group_id": group["id"]})
        self.assertEqual(response.status_code, 200, response.text)
        item = self.client.get(self.conversations).json()["conversations"][0]
        self.assertEqual((item["title"], item["group_id"], item["created_at"]),
                         ("打包记录", group["id"], original["created_at"]))
        self.assertEqual(self.client.get(self.conversations).json()["groups"], [group])
        other, _ = self.db.create_session(self.admin["id"])
        self.client.cookies.set("autodev_session", other)
        self.assertEqual(self.client.get(self.conversations).json()["groups"], [])
        self.assertEqual(self.client.patch(self.path, json={"title": "越权", "group_id": None}).status_code, 404)
        current = str(uuid4())
        self.assertEqual(self.client.post(self.conversations, json={"id": current}).status_code, 201)
        self.assertEqual(self.client.patch(self.conversations + "/" + current, json={
            "title": "不能使用他人的分组", "group_id": group["id"],
        }).status_code, 404)

    def add_record(self, actor, number, title, project=None):
        project = project or self.project
        identifier = self.db.create_delivery_request(project, actor["id"], number, project["delivery_mode"], [])
        self.db.update_request(identifier, status="delivered", title=title, requirement_summary="回执按要求核对。",
                               result_summary="已交付回执模块。", completed_at=self.db.utc_now())
        return identifier

    def send(self, question, **fields):
        response = self.client.post(self.path + "/turns", json={"id": str(uuid4()), "question": question, **fields})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["turn"]

    def upload(self, filename, body, asset_id=None):
        asset_id = asset_id or str(uuid4())
        response = self.client.put(self.path + "/assets/" + asset_id, files={"file": (filename, body)})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["asset"]

    def claim(self):
        response = self.client.post(self.runner_path + "/claim", headers=self.headers,
                                    json={"runner_id": self.project["runner_id"]})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["job"]

    def update(self, job, **fields):
        return self.client.patch(self.runner_path + "/" + job["id"], headers=self.headers, json={
            "runner_id": self.project["runner_id"], "claim_token": job["claim_token"], **fields,
        })

    def complete_image(self, job, body):
        return self.client.post(self.runner_path + "/" + job["id"] + "/complete-image", headers=self.headers,
                                data={"runner_id": self.project["runner_id"], "claim_token": job["claim_token"],
                                      "answer": "流程图已生成。"}, files={"file": ("diagram.png", body, "image/png")})

    def detail(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_read_only_evidence_obeys_task_visibility_and_survives_migration(self):
        visible = self.add_record(self.actor, 1701234, "回执验收")
        hidden = self.add_record(self.admin, 1701235, "其他账号的交付")
        turn = self.send("TFS #1701234 交付了什么？", project_key=self.project["project_key"])
        self.assertEqual(turn["status"], "queued")
        self.assertEqual(self.client.post(self.runner_path + "/claim", json={
            "runner_id": self.project["runner_id"],
        }).status_code, 401)
        job = self.claim()
        self.assertEqual({source["request_id"] for source in job["sources"]}, {visible})
        citation = next(source for source in job["sources"] if source["kind"] == "delivery")
        self.assertEqual(self.update(job, status="completed", answer=f"已交付回执模块。[{citation['number']}]").status_code, 200)
        self.db.init_db()
        data = self.detail()["turns"][0]
        self.assertEqual(data["sources"][0]["href"], f"/?request={visible}")
        self.assertNotIn("claim_token", data)
        self.assertEqual(self.db.request_detail(hidden)["status"], "delivered")

    def test_attachment_idempotency_preview_and_account_isolation(self):
        asset = self.upload("验收说明.txt", "验收须核对回执。".encode())
        self.assertEqual(self.upload("验收说明.txt", "验收须核对回执。".encode(), asset["id"]), asset)
        asset_path = self.path + "/assets/" + asset["id"]
        self.assertIn("核对回执", self.client.get(asset_path + "/preview").json()["text"])
        self.assertEqual(self.client.get(asset_path).headers["cache-control"], "no-store")
        invalid = self.client.put(self.path + "/assets/" + str(uuid4()), files={"file": ("invalid.png", b"<svg/>")})
        self.assertEqual(invalid.status_code, 422)
        self.send("", assets=[asset["id"]])
        self.assertEqual(self.detail()["draft_assets"], [])
        self.assertEqual(self.client.delete(asset_path).status_code, 204)
        self.assertEqual(self.client.get(asset_path).status_code, 200)
        admin_session, _ = self.db.create_session(self.admin["id"])
        self.client.cookies.set("autodev_session", admin_session)
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.assertEqual(self.client.get(asset_path).status_code, 404)
        self.assertEqual(self.client.get(self.conversations).json()["conversations"], [])

    def test_admin_review_browses_submitted_questions_without_access_to_drafts_or_writes(self):
        review = "/api/project-qa/review/conversations"
        sent = self.upload("回执.txt", "回执需核对审核人。".encode())
        self.send("回执审核流程是什么？", assets=[sent["id"]])
        self.assertEqual(self.update(self.claim(), status="completed", answer="核对审核人后提交回执。").status_code, 200)
        draft = self.upload("待发送.txt", b"unsent")
        draft_conversation = str(uuid4())
        self.service.create_conversation(draft_conversation, self.actor, "")
        sent_path = self.path + "/assets/" + sent["id"]
        draft_path = self.path + "/assets/" + draft["id"]
        self.assertNotIn('id="qa-review-toggle"', self.client.get("/project-qa").text)
        self.assertEqual(self.client.get(review).status_code, 403)
        self.assertEqual(self.client.get(f"{review}/{self.conversation_id}").status_code, 403)
        self.assertEqual(self.client.get(sent_path, params={"review": 1}).status_code, 403)

        with self.db.transaction() as conn:
            self.db._seed_user(conn, "second", "第二位项目经理", "second@example.invalid", "pm", "fixture-password")
        other = self.db.row("SELECT * FROM users WHERE username='second'")
        other_conversation, other_turn = str(uuid4()), str(uuid4())
        self.service.create_conversation(other_conversation, other, "")
        self.service.queue(other_conversation, other, identifier=other_turn, question="交付包保存多久？",
                           project_key="", asset_ids=[], imagegen=False)
        with self.db.transaction() as conn:
            old = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
            conn.execute("UPDATE project_qa_turns SET status='running',updated_at=? WHERE id=?", (old, other_turn))

        session, _ = self.db.create_session(self.admin["id"])
        self.client.cookies.set("autodev_session", session)
        self.assertIn('id="qa-review-toggle"', self.client.get("/project-qa").text)
        self.assertIn('id="qa-review-toggle"', self.client.get("/mobile/?view=qa").text)
        listing = self.client.get(review)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.headers["cache-control"], "no-store")
        self.assertEqual({item["id"] for item in listing.json()["conversations"]},
                         {self.conversation_id, other_conversation})
        self.assertEqual({owner["id"]: owner["conversation_count"] for owner in listing.json()["owners"]},
                         {self.actor["id"]: 1, other["id"]: 1})
        filtered = self.client.get(review, params={"owner_id": other["id"]}).json()["conversations"]
        self.assertEqual([item["owner_username"] for item in filtered], ["second"])
        searched = self.client.get(review, params={"search": "回执"}).json()["conversations"]
        self.assertEqual([item["id"] for item in searched], [self.conversation_id])
        self.assertEqual(self.client.get(f"{review}/{draft_conversation}").status_code, 404)
        other_detail = self.client.get(f"{review}/{other_conversation}").json()
        self.assertEqual(other_detail["turns"][0]["status"], "running")
        self.assertEqual(self.db.row("SELECT status FROM project_qa_turns WHERE id=?", (other_turn,))["status"], "running")

        detail = self.client.get(f"{review}/{self.conversation_id}")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.headers["cache-control"], "no-store")
        payload = detail.json()
        self.assertEqual(payload["conversation"]["owner_username"], self.actor["username"])
        turn = payload["turns"][0]
        self.assertEqual(turn["answer"], "核对审核人后提交回执。")
        self.assertEqual([item["id"] for item in turn["inputs"]], [sent["id"]])
        self.assertNotIn("sources", turn)
        self.assertNotIn("draft_assets", payload)
        download = self.client.get(sent_path, params={"download": 1, "review": 1})
        self.assertEqual(download.content, "回执需核对审核人。".encode())
        self.assertIn("attachment;", download.headers["content-disposition"])
        self.assertIn("核对审核人", self.client.get(sent_path + "/preview?review=1").json()["text"])
        self.assertEqual(self.client.get(draft_path, params={"review": 1}).status_code, 404)
        self.assertEqual(self.client.get(sent_path).status_code, 404)
        self.assertEqual(self.client.patch(self.path, json={"title": "越权修改", "group_id": None}).status_code, 404)
        self.assertEqual(self.client.delete(draft_path, params={"review": 1}).status_code, 404)

    def test_image_queue_native_result_and_generated_reference(self):
        original = self.upload("回执.png", self.png())
        turn = self.send("参考截图，用 ImageGen 优化回执详情页。", assets=[original["id"]])
        self.assertEqual(turn["mode"], "image")
        job = self.claim()
        file_path = f"{self.runner_path}/{job['id']}/assets/{original['id']}"
        params = {"runner_id": self.project["runner_id"], "claim_token": job["claim_token"]}
        self.assertEqual(self.client.get(file_path, headers=self.headers, params=params).content, self.png())
        unrelated = self.upload("另一个文件.png", self.png())
        self.assertEqual(self.client.get(
            file_path.replace(original["id"], unrelated["id"]), headers=self.headers, params=params,
        ).status_code, 404)
        self.assertEqual(self.complete_image(job, b"fake").status_code, 422)
        self.assertEqual(self.complete_image(job, self.png()).json(), {"status": "completed"})
        self.complete_image(job, self.png())  # Safe after a lost response.
        assets = self.detail()["turns"][0]["assets"]
        self.assertEqual(len(assets), 1)
        generated = assets[0]
        self.assertEqual(self.client.get(self.path + "/assets/" + generated["id"]).content, self.png())
        self.send("把上一张图补上异常分支。", assets=[generated["id"]], imagegen=True)
        self.assertEqual([image["id"] for image in self.claim()["images"]], [generated["id"]])

    def test_idempotent_send_and_runner_stop_retry_are_attempt_scoped(self):
        key = str(uuid4())
        payload = {"id": key, "question": "最近交付了什么？"}
        for _ in range(2):
            self.assertEqual(self.client.post(self.path + "/turns", json=payload).status_code, 201)
        with ThreadPoolExecutor(max_workers=2) as pool:
            claimed = list(pool.map(lambda _: self.service.claim(self.project["runner_id"]), range(2)))
        job = next(item for item in claimed if item)
        self.assertEqual(sum(bool(item) for item in claimed), 1)
        self.assertEqual(self.update(job, progress="正在回答", answer="阶段性结果").status_code, 200)
        path = self.path + f"/turns/{key}/actions"
        self.assertEqual(self.client.post(path, json={"action": "stop", "attempt": 1}).json()["turn"]["status"], "stopping")
        self.assertEqual(self.update(job, status="stopped").json()["status"], "stopped")
        self.assertEqual(self.detail()["turns"][0]["answer"], "阶段性结果")
        for _ in range(2):
            self.assertEqual(self.client.post(path, json={"action": "retry", "attempt": 1}).json()["turn"]["attempt"], 2)
        resumed = self.claim()
        self.assertNotEqual(job["claim_token"], resumed["claim_token"])
        self.assertEqual(self.update(job, status="completed", answer="过时结果").status_code, 403)
        self.assertEqual(self.update(resumed, status="completed", answer="本轮回复完成").status_code, 200)
        self.assertEqual(len(self.detail()["turns"]), 1)

    def test_expired_turn_and_older_history_keep_their_own_inputs(self):
        upload = self.upload("流程.txt", "步骤一打开回执，步骤二核对。".encode())
        self.send("这份流程如何验收？", assets=[upload["id"]])
        job = self.claim()
        self.update(job, status="completed", answer="检查回执。[1]")
        turn = self.send("再说明异常处理。")
        claimed = self.claim()
        self.assertEqual(claimed["sources"][0]["asset_id"], upload["id"])
        self.assertEqual(claimed["history"][0]["answer"], "检查回执。[1]")
        past = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
        with self.db.transaction() as conn:
            conn.execute("UPDATE project_qa_turns SET updated_at=? WHERE id=?", (past, turn["id"]))
        self.assertEqual(self.detail()["turns"][-1]["status"], "failed")
        self.assertEqual(self.update(claimed, status="completed", answer="已断开").json()["status"], "failed")

    def test_retry_wakes_worker_reuses_own_sources_and_rechecks_permission(self):
        from app import intake_api

        with self.db.transaction() as conn:
            conn.execute("UPDATE users SET qa_local_access=1 WHERE id=?", (self.actor["id"],))
        event = Mock()
        with patch.dict(intake_api.wakeups, {self.project["runner_id"]: {event}}):
            turn = self.send("根据附件和历史讨论排查原因", assets=[self.upload("例子.txt", b"fixture")["id"]])
            job = self.claim()
            self.assertTrue(job["local_knowledge"])
            source = {"number": len(job["sources"]) + 1, "kind": "file", "title": "例子.java",
                      "locator": "第 3 行", "body": "只限原用户"}
            self.assertEqual(self.update(job, local_sources=[source]).status_code, 200)
            self.update(job, status="failed", error="timeout")
            path = self.path + f"/turns/{turn['id']}/actions"
            self.assertEqual(self.client.post(path, json={"action": "retry", "attempt": 1}).status_code, 200)
            retry = self.claim()
            self.assertEqual(event.set.call_count, 2)
            self.assertEqual(retry["sources"][-1], source)
            self.assertEqual(retry["attempt"], 2)
            self.assertEqual(self.update(job, status="completed", answer="旧请求").status_code, 403)
            self.update(retry, status="failed", error="timeout")
            self.client.post(path, json={"action": "retry", "attempt": 2})
            with self.db.transaction() as conn:
                conn.execute("UPDATE users SET qa_local_access=0 WHERE id=?", (self.actor["id"],))
            revoked = self.claim()
            self.assertFalse(revoked["local_knowledge"])
            self.assertNotIn(source, revoked["sources"])
            self.assertNotIn("只限原用户", str(revoked))

    def test_worker_dispatches_multimodal_job_without_delivery_changes(self):
        from app.orchestrator import Worker
        from app.store import LocalStore
        self.send("画一张测试流程图。")
        with patch("app.services.project_qa_runner.imagegen", return_value=("已生成流程图。", self.png())) as imagegen:
            self.assertTrue(Worker(store=LocalStore())._process_project_qa())
        self.assertEqual(imagegen.call_count, 1)
        self.assertEqual(self.detail()["turns"][0]["status"], "completed")
        self.assertFalse(self.db.rows("SELECT id FROM delivery_requests"))

    def test_page_inherits_account_theme_and_returns_through_login(self):
        appearance = {"theme_id": "orbital-station", "font_size": "large", "density": "comfortable", "motion": "reduced"}
        self.assertEqual(self.client.put("/api/me/appearance", json=appearance).status_code, 200)
        page = self.client.get("/project-qa")
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-theme-mode="dark"', page.text)
        self.assertIn('data-font-size="large"', page.text)
        self.assertIn('href="/project-qa"', self.client.get("/").text)
        self.client.cookies.clear()
        route = "/project-qa?conversation=" + self.conversation_id + "&return=https://example.invalid"
        redirected = self.client.get(route, follow_redirects=False)
        self.assertEqual(redirected.headers["location"], "/login?project_qa=1&conversation=" + self.conversation_id)

    def test_general_question_and_account_grant_for_local_sources(self):
        from app.main import app

        ordinary = self.send("解释一下这个项目的例外边界。", project_key="legacy-missing-project")
        self.assertEqual(ordinary["status"], "queued")
        job = self.claim()
        self.assertFalse(job["local_knowledge"])
        source = {"number": 1, "kind": "codex", "title": "归档讨论", "locator": "第 3 行", "body": "具体核对记录"}
        self.assertEqual(self.update(job, status="completed", answer="只读。[1]", local_sources=[source]).status_code, 403)
        self.assertEqual(self.update(job, status="completed", answer="可以根据资料进一步判断。").status_code, 200)

        admin_session, _ = self.db.create_session(self.admin["id"])
        pm_session, _ = self.db.create_session(self.actor["id"])
        user_path = f"/api/users/{self.actor['id']}"
        account = {key: self.actor[key] for key in ("username", "display_name", "role", "email")}
        self.client.cookies.set("autodev_session", admin_session)
        granted = self.client.put(user_path, json={**account, "qa_local_access": True})
        self.assertEqual(granted.status_code, 200, granted.text)
        self.client.cookies.set("autodev_session", pm_session)
        self.assertNotIn('id="qa-scope"', self.client.get("/project-qa").text)
        self.send("上次讨论过什么？")
        claimed = self.claim()
        self.assertTrue(claimed["local_knowledge"])
        self.assertEqual(self.update(claimed, status="completed", answer="引用归档讨论。[1]", local_sources=[source]).status_code, 200)
        self.assertEqual(self.detail()["turns"][-1]["sources"][0]["locator"], "第 3 行")
        self.client.cookies.set("autodev_session", admin_session)
        self.assertEqual(self.client.put(user_path, json={**account, "qa_local_access": False}).status_code, 200)
        self.client.cookies.set("autodev_session", pm_session)
        restricted = self.detail()["turns"][-1]
        self.assertNotIn("归档讨论", restricted["answer"])
        self.assertEqual(restricted["sources"], [])
        self.assertIn(app.version, self.client.get("/project-qa").text)

    def test_mobile_update_appears_only_for_a_new_available_package(self):
        from app import main

        filename = "AutoDev-1.0-Beta.60-Android-debug.apk"
        catalog = {"version": "1.0-Beta.60", "packages": {filename: {"bytes": 3, "sha256": "a" * 64}}}
        with patch.object(main, "_official_catalog", catalog):
            path = "/api/mobile/update"
            self.assertIsNone(self.client.get(path, params={"version_code": 1000059}).json()["update"])
            folder = main.settings.data_dir / "public-downloads"
            folder.mkdir()
            (folder / filename).write_bytes(b"apk")
            update = self.client.get(path, params={"version_code": 1000059})
            self.assertEqual(update.json()["update"]["download_path"], "/official/downloads/" + filename)
            self.assertEqual(update.headers["cache-control"], "no-store")
            self.assertIsNone(self.client.get(path, params={"version_code": 1000060}).json()["update"])
            web = self.client.get(path, params={"version_code": 1000059, "platform": "web"})
            self.assertEqual(web.json()["update"], {"version": "1.0-Beta.60", "version_code": 1000060})


if __name__ == "__main__":
    unittest.main()
