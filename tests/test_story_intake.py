"""Story workflow tests. External write paths are replaced with local doubles."""

import json
import os
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx

from app import db, main
from app.services import (
    intake,
    intake_brain as brain,
    intake_knowledge as kb,
    intake_tfs,
)
from app.services.process_env import sanitized_process_env


DOC = dict(
    title="【旧项目】汇总任务",
    background="按班组分列的任务可能重复",
    scope="月报，跨页",
    checks=["编号 A、A、B 汇总为两项", "导出与筛选后的总数保持一致"],
)


class StoryTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = main.settings
        for key, value in dict(
            data_dir=tmp,
            worker_enabled=False,
            seed_demo=True,
            environment="development",
            runner_token="story-test",
            redis_url="",
            project_preset_dir=tmp / "project-presets",
        ).items():
            self.addCleanup(object.__setattr__, cfg, key, getattr(cfg, key))
            object.__setattr__(cfg, key, value)
        self.client = self.enterContext(TestClient(main.app))
        self.pm = db.row("SELECT * FROM users WHERE role='pm'")
        self.admin = db.row("SELECT * FROM users WHERE role='admin'")
        self.project = db.row("SELECT * FROM projects LIMIT 1")
        self.login(self.pm)
        self.remote = "/api/runner/stories"
        self.headers = {
            "Authorization": "Bearer story-test",
            "X-AutoDev-Runner-Id": self.project["runner_id"],
            "X-AutoDev-Execution-Session": "test-session",
        }
        r = self.client.post(
            "/api/stories", json={"project_key": self.project["project_key"]}
        )
        self.assertEqual(r.status_code, 201, r.text)
        self.path = "/api/stories/" + r.json()["id"]

    def login(self, actor):
        self.client.cookies.set("autodev_session", db.create_session(actor["id"])[0])

    def draft(self):
        return self.client.get(self.path).json()

    def submit(self, kind="ask", **kw):
        body = {
            "kind": kind,
            "id": str(uuid4()),
            "revision": self.draft()["revision"],
            "text": "月报新增合计",
            **kw,
        }
        return self.client.post(self.path + "/jobs", json=body)

    def claim(self, lane="normal"):
        return self.client.post(
            self.remote + "/claim?lane=" + lane, headers=self.headers
        ).json()["job"]

    def update(self, job, result, status="completed", **extra):
        return self.client.patch(
            self.remote + "/" + job["id"],
            headers=self.headers,
            json={"token": job["token"], "status": status, "result": result, **extra},
        )

    def populate(self):
        self.assertEqual(self.submit().status_code, 202)
        self.assertEqual(
            self.update(self.claim(), {"document": DOC, "reply": "完成"}).status_code,
            200,
        )
        return self.draft()

    def test_admin_story_review_is_separate_read_only_and_redacted(self):
        endpoint = "/api/stories/review/conversations"
        item = self.populate()
        detail = endpoint + "/" + item["id"]
        for url in ("/requirements", "/mobile/?view=intake"):
            self.assertNotIn('id="qa-review-toggle"', self.client.get(url).text)
        self.assertEqual(self.client.get(endpoint).status_code, 403)
        self.assertEqual(self.client.get(detail).status_code, 403)
        messages = item["messages"] + [
            {
                "role": "user",
                "text": "已确认 2 项需求",
                "files": ["统计规则.txt"],
                "answers": [
                    {"question": "需要去重吗？", "answer": "按业务编号去重"},
                    {"question": "导出范围？", "answer": "所有页"},
                ],
            },
            {
                "role": "assistant",
                "text": "已补充跨页合并",
                "question": {"text": "需要分组吗？"},
                "internal": "private metadata",
            },
        ]
        doc = {**item["document"], "background": "已有月报，密码：private-password"}
        with db.transaction() as conn:
            conn.execute(
                """UPDATE story_drafts SET messages=?,document=?,pending=?,review=?,sources=?,
                            created_item=713579,locked=1 WHERE id=?""",
                (
                    intake.dump(messages),
                    intake.dump(doc),
                    intake.dump(["需要分组吗？"]),
                    '{"identity":"private identity"}',
                    '[{"fact":"private evidence"}]',
                    item["id"],
                ),
            )
            conn.execute(
                """UPDATE story_jobs SET payload=?,token=?,partial=? WHERE draft_id=?""",
                (
                    '{"text":"private job"}',
                    "private token",
                    "private partial",
                    item["id"],
                ),
            )
        before = self.draft()
        self.client.cookies.clear()  # The mobile route refreshed the PM's scoped session.
        self.login(self.admin)
        for url in ("/requirements", "/mobile/?view=intake"):
            page = self.client.get(url)
            self.assertIn('id="qa-review-toggle"', page.text)
            self.assertIn("需求审阅", page.text)
        self.assertIn('id="entry-story-review"', self.client.get("/mobile/").text)
        self.assertEqual(self.client.get("/api/stories").json()["drafts"], [])
        self.assertEqual(self.client.get(self.path).status_code, 404)
        listing = self.client.get(endpoint)
        self.assertIn("no-store", listing.headers["cache-control"])
        result = listing.json()
        self.assertEqual(result["owners"][0]["conversation_count"], 1)
        self.assertEqual(result["conversations"][0]["latest_status"], "created")
        self.assertNotIn("messages", result["conversations"][0])
        self.assertEqual(
            result["conversations"][0]["project_name"], self.project["name"]
        )
        for term in (
            "跨页合并",
            "按业务编号去重",
            self.pm["username"].upper(),
            "#713579",
        ):
            rows = self.client.get(
                endpoint, params={"search": term, "owner_id": self.pm["id"]}
            )
            self.assertEqual(
                [d["id"] for d in rows.json()["conversations"]], [item["id"]]
            )
        self.assertFalse(
            self.client.get(endpoint, params={"owner_id": self.admin["id"]}).json()[
                "conversations"
            ]
        )
        response = self.client.get(detail)
        self.assertIn("no-store", response.headers["cache-control"])
        reviewed = response.json()
        self.assertEqual(reviewed["messages"][2]["answers"], messages[2]["answers"])
        self.assertEqual(reviewed["messages"][2]["files"], ["统计规则.txt"])
        self.assertEqual(reviewed["messages"][3]["question"], "需要分组吗？")
        self.assertEqual(reviewed["activity"][0]["kind"], "ask")
        self.assertEqual(reviewed["document"]["checks"], DOC["checks"])
        self.assertNotIn("private", response.text)
        self.assertEqual(self.client.patch(detail, json={}).status_code, 405)
        self.assertEqual(
            self.client.patch(
                self.path, json={"revision": before["revision"], "document": DOC}
            ).status_code,
            404,
        )
        self.assertEqual(self.client.post(self.path + "/stop").status_code, 404)
        self.assertEqual(
            self.client.post(
                self.path + "/jobs",
                json={
                    "kind": "ask",
                    "id": str(uuid4()),
                    "revision": before["revision"],
                    "text": "修改",
                },
            ).status_code,
            404,
        )
        self.client.cookies.clear()
        self.login(self.pm)
        self.assertEqual(self.draft(), before)

    def test_admin_story_review_filters_shells_own_drafts_and_pages_by_owner(self):
        from app.services import intake_review

        endpoint = "/api/stories/review/conversations"
        ids = [str(uuid4()) for _ in range(3)]
        with db.transaction() as conn:
            for i, identifier in enumerate(ids):
                owner = self.admin if i == 0 else self.pm
                now = db.utc_now()
                conn.execute(
                    """INSERT INTO story_drafts
                    (id,owner_id,project_key,title,document,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?)""",
                    (
                        identifier,
                        owner["id"],
                        self.project["project_key"],
                        "手动保存" + str(i),
                        intake.dump(DOC),
                        now,
                        now,
                    ),
                )
        self.login(self.admin)
        self.assertEqual(self.client.get(endpoint + "/" + ids[0]).status_code, 404)
        self.assertEqual(
            self.client.get(endpoint + "/" + self.path.split("/")[-1]).status_code, 404
        )
        with patch.object(intake_review, "PAGE_SIZE", 1):
            first = self.client.get(endpoint).json()
            second = self.client.get(endpoint, params={"offset": 1}).json()
        self.assertTrue(first["has_more"])
        self.assertFalse(second["has_more"])
        self.assertEqual(
            {first["conversations"][0]["id"], second["conversations"][0]["id"]},
            set(ids[1:]),
        )
        self.assertEqual(
            self.client.get(endpoint, params={"offset": -1}).status_code, 422
        )
        self.assertEqual(
            self.client.get(endpoint, params={"search": "无匹配记录"}).json()[
                "conversations"
            ],
            [],
        )
        self.client.cookies.clear()
        self.assertEqual(self.client.get(endpoint).status_code, 401)
        self.assertEqual(self.client.get(endpoint + "/" + ids[1]).status_code, 401)

    def test_reload_exposes_only_the_owners_redacted_pending_answer(self):
        queued = self.submit(text="月报新增合计，密码：不要回显").json()["job"]
        self.assertEqual(queued["text"], "月报新增合计，密码〔已隐藏〕")
        self.assertGreaterEqual(queued["elapsed_seconds"], 0)
        self.claim()
        running = self.draft()["job"]
        self.assertEqual(running["text"], queued["text"])
        self.assertFalse({"payload", "token"} & running.keys())
        self.login(self.admin)
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.login(self.pm)
        stopped = self.client.post(self.path + "/stop").json()["job"]
        self.assertNotIn("text", stopped)
        self.assertNotIn("elapsed_seconds", stopped)
        self.assertEqual(self.draft()["messages"], [])

    def test_single_choice_custom_answers_and_skipped_pending_question(self):
        question = "两个班组上报同一个任务，应如何统计？"
        draft = {"messages": [], "project": "巡检", "pending": []}
        raw = dict(
            DOC,
            question=question,
            options=[
                " 按编号去重 ",
                "其他（请说明）",
                "按编号去重",
                "自定义回答",
                "逐条统计",
                "跳过",
            ],
        )
        ask = brain.normalize(raw, draft, {}, [], [])["question"]
        self.assertEqual(ask["options"], ["按编号去重", "逐条统计"])
        self.assertFalse(ask["multiple"])
        raw.update(dimension="role", question="哪些岗位可以使用？")
        roles = {"role": ["审核岗", "填报岗"]}
        ask = brain.normalize(raw, draft, roles, [], [])["question"]
        self.assertEqual(ask["options"], roles["role"])
        self.assertFalse(ask["multiple"])
        self.assertEqual(
            brain.normalize(raw, draft, {}, [], [])["question"]["options"], []
        )
        draft.update(pending=[question])
        skipped = brain.normalize(dict(DOC), draft, {}, [], [], skip=True)
        self.assertEqual(skipped["pending"], [question])
        self.assertIsNone(skipped["question"])

    def test_pending_selection_uses_current_revision_and_keeps_other_questions(self):
        pending = ["签收后从哪个菜单进入？", "是否可以删除已有记录？", "截止到几点？"]
        self.submit()
        self.update(
            self.claim(), {"document": DOC, "reply": "已整理", "pending": pending}
        )
        before = self.draft()
        for index in (-1, 3, True):
            self.assertEqual(
                self.submit(text="否", pending_index=index).status_code, 422
            )
        self.assertEqual(self.submit("review", pending_index=0).status_code, 422)
        self.assertEqual(
            self.submit(
                text="否", pending_index=1, revision=before["revision"] - 1
            ).status_code,
            409,
        )
        self.assertEqual(self.submit(text="否", pending_index=1).status_code, 202)
        job = self.claim()
        self.assertEqual(job["payload"]["answer_to"], pending[1])
        self.assertEqual(self.draft()["job"]["answer_to"], pending[1])
        outcome = {**DOC, "reply": "已补充不能删除记录", "pending": [pending[2]]}
        with patch.object(
            brain, "stream", return_value={"content": json.dumps(outcome)}
        ) as llm:
            result = brain.analyze(
                job, self.project, [], lambda *args: None, lambda: False
            )
        context = json.loads(llm.call_args.args[0][1]["content"])
        self.assertEqual(context["本轮回答的问题"], pending[1])
        self.assertEqual(context["本轮输入"], "否")
        self.assertEqual(result["pending"], [pending[0], pending[2]])
        self.assertEqual(result["reply"], outcome["reply"])
        self.update(job, result)
        draft = self.draft()
        self.assertEqual(draft["messages"][-2]["answer_to"], pending[1])
        self.assertIn("仍有未确认的业务问题", draft["blockers"])

    def test_cards_keep_independent_choice_modes_and_answers_between_turns(self):
        self.submit()
        first = self.claim()
        q = "哪些端需要显示？"
        other = "统计合计采用什么口径？"
        last = "还有哪些通知需要发送？"
        raw = dict(
            DOC, question=q, dimension="client", multiple=True, options=["模型猜测"],
            pending=[
                {"text": other, "multiple": False, "options": ["按编号去重", "逐条累计", "自定义输入"]},
                {"text": last, "multiple": True, "options": ["短信", "站内信", "站内信", "其他（请说明）"]},
                "截止到几点？",
            ],
        )
        result = brain.normalize(raw, first["draft"], {"client": ["发令端", "受令端"]}, [], [])
        self.assertEqual(result["question"]["options"], ["发令端", "受令端"])
        self.assertTrue(result["question"]["multiple"])
        self.assertEqual(result["pending"], [q, other, last, "截止到几点？"])
        self.assertEqual(result["cards"][1]["options"], ["按编号去重", "逐条累计"])
        self.assertEqual(result["cards"][2]["options"], ["短信", "站内信"])
        self.assertEqual([c["multiple"] for c in result["cards"]], [True, False, True])
        self.update(first, result)
        self.assertEqual(self.draft()["messages"][-1]["cards"], result["cards"])
        combined = "短信、站内信、邮件"
        self.assertEqual(self.submit(text=combined, pending_index=2).status_code, 202)
        job = self.claim()
        with patch.object(brain, "stream", return_value={"content": json.dumps(DOC)}) as llm:
            outcome = brain.analyze(job, self.project, [], lambda *a: None, lambda: False)
        payload = json.loads(llm.call_args.args[0][1]["content"])
        self.assertEqual(payload["本轮回答的问题"], last)
        self.assertEqual(payload["本轮输入"], combined)
        self.assertNotIn("cards", payload["历史对话"][-1])
        self.update(job, outcome)
        draft = self.draft()
        self.assertEqual(draft["pending"], [q, other, "截止到几点？"])
        self.assertEqual(draft["messages"][-1]["cards"], result["cards"][:2])
        self.assertEqual(draft["messages"][-2]["text"], combined)
        self.assertIn("仍有未确认的业务问题", draft["blockers"])

    def test_card_metadata_survives_auto_question_limit_and_filters_invalid_values(self):
        d = {"messages": [{"question": {"text": str(i)}} for i in range(4)],
             "project": "示例", "pending": []}
        raw = dict(
            DOC, question="如何提醒？", multiple=True, options=["弹窗", "声音"],
            pending=[
                {"text": "是否启用？", "multiple": "false", "options": ["是", "否", "自定义", "跳过"]},
                {"text": "哪些岗位可以使用？", "dimension": "role", "multiple": True, "options": ["假岗位"]},
                {"text": "是否启用？"}, {}, None,
            ],
        )
        result = brain.normalize(raw, d, {"role": ["审核人", "填报人"]}, [], [])
        self.assertIsNone(result["question"])
        first, second, third = result["cards"]
        self.assertTrue(first["multiple"])
        self.assertFalse(second["multiple"])
        self.assertEqual(second["options"], ["是", "否"])
        self.assertEqual(third["options"], ["审核人", "填报人"])
        self.assertEqual([c["text"] for c in result["cards"]], result["pending"])

    def test_whole_deck_is_bound_to_one_revision_and_one_model_turn(self):
        questions = ["统计合计按什么口径？", "通知通过哪些渠道？", "是否保留历史记录？"]
        self.submit()
        self.update(self.claim(), {"document": DOC, "pending": questions, "reply": "请确认"})
        draft = self.draft()
        batch = [
            {"index": 1, "answer": "短信、邮件、站内信"},
            {"index": 2, "answer": "是"},
            {"index": 0, "answer": "按编号去重"},
        ]
        key = str(uuid4())
        for _ in range(2):
            response = self.submit(id=key, text="", pending_answers=batch)
            self.assertEqual(response.status_code, 202, response.text)
            self.assertEqual(response.json()["job"]["answer_count"], 3)
            self.assertEqual(response.json()["pending"], questions)
        job = self.claim()
        self.assertIsNone(self.claim())
        answers = [{"question": question, "answer": value} for question, value in zip(
            questions, ["按编号去重", "短信、邮件、站内信", "是"]
        )]
        self.assertEqual(job["payload"]["answers"], answers)
        self.assertNotIn("answer_to", job["payload"])
        self.assertFalse(job["assets"])
        self.assertFalse(job["credential"])
        doc = dict(DOC, checks=DOC["checks"] + ["通过短信、邮件、站内信通知，并保留历史记录"])
        with patch.object(brain, "stream", return_value={"content": json.dumps(doc)}) as llm:
            result = brain.analyze(job, self.project, [], lambda *a: None, lambda: False)
        llm.assert_called_once()
        self.assertFalse(llm.call_args.args[1])
        ctx = json.loads(llm.call_args.args[0][1]["content"])
        self.assertEqual(ctx["本轮确认的问答"], answers)
        self.assertEqual(ctx["尚待确认"], [])
        self.assertFalse(result["pending"])
        self.update(job, result)
        self.update(job, result)
        merged = self.draft()
        self.assertEqual(merged["revision"], draft["revision"] + 1)
        self.assertEqual(len(merged["messages"]), len(draft["messages"]) + 2)
        self.assertEqual(merged["messages"][-2]["answers"], answers)
        self.assertEqual(merged["document"]["checks"], doc["checks"])
        self.assertFalse(merged["blockers"])
        self.assertFalse(merged["created_item"])

    def test_rejects_invalid_or_stale_batches_without_mutating_pending(self):
        questions = ["填报入口？", "导出范围？"]
        self.submit()
        self.update(self.claim(), {"document": DOC, "pending": questions, "reply": "请确认"})
        rev = self.draft()["revision"]
        a, b = {"index": 0, "answer": "清单"}, {"index": 1, "answer": "本页"}
        for invalid in [[], [a], [a, a], [a, b, b], [a, {**b, "index": 2}],
                        [a, {**b, "index": True}], [a, {**b, "question": "伪造的问题"}],
                        [a, {**b, "answer": "  "}], [a, {**b, "answer": "x"*12001}]]:
            self.assertEqual(self.submit(text="", pending_answers=invalid).status_code, 422)
        for extra in [{"pending_index": 1}, {"item": 3}, {"kind": "review"}, {"kind": "research"}]:
            self.assertEqual(self.submit(text="", pending_answers=[a, b], **extra).status_code, 422)
        self.assertEqual(self.submit(text="另外一件事", pending_answers=[a, b]).status_code, 422)
        self.assertEqual(self.submit(text="", revision=rev-1, pending_answers=[a, b]).status_code, 409)
        self.assertIsNone(self.claim())
        self.assertEqual(self.draft()["pending"], questions)
        self.assertEqual(self.draft()["revision"], rev)
        self.assertEqual(self.submit("review").status_code, 422)

    def test_batch_stop_retry_preserves_pending_and_only_new_questions_continue(self):
        questions = ["导出范围？", "是否允许修改？"]
        self.submit()
        self.update(self.claim(), {"document": DOC, "pending": questions, "reply": "请确认"})
        batch = [{"index": 0, "answer": "全部，密码：模拟机密"}, {"index": 1, "answer": "否"}]
        self.submit(text="", pending_answers=batch)
        first = self.claim()
        self.assertNotIn("模拟机密", str(first["payload"]))
        self.client.post(self.path + "/stop")
        self.assertEqual(self.update(first, {}).json()["status"], "failed")
        self.assertEqual(self.draft()["pending"], questions)
        self.assertEqual(len(self.draft()["messages"]), 2)
        self.submit(text="", pending_answers=batch)
        job = self.claim()
        remaining = "导出是否包含已归档的数据？"
        raw = dict(DOC, question=remaining, options=["包含", "不包含"])
        with patch.object(brain, "stream", return_value={"content": json.dumps(raw)}):
            result = brain.analyze(job, self.project, [], lambda *a: None, lambda: False)
        self.update(job, result)
        self.assertEqual(self.draft()["pending"], [remaining])
        self.assertIn("仍有未确认的业务问题", self.draft()["blockers"])

    def test_pending_preservation_when_model_repeats_a_question_or_reaches_the_limit(
        self,
    ):
        questions = ["签收后从哪个菜单填报？", "允许修改以前保存的记录吗？"]
        draft = {
            "messages": [{"question": {"text": str(i)}} for i in range(4)],
            "pending": questions,
            "project": "巡检",
        }
        result = brain.normalize(
            dict(DOC, question=questions[1]), draft, {}, [], [], answer_to=questions[1]
        )
        self.assertIsNone(result["question"])
        self.assertEqual(result["pending"], questions)
        self.assertEqual(
            brain.normalize(DOC, draft, {}, [], [], skip=True, answer_to=questions[0])[
                "pending"
            ],
            questions,
        )

    def test_sidebar_numbers_include_requirements_for_both_roles(self):
        for actor, count in ((self.pm, 8), (self.admin, 13)):
            with self.subTest(role=actor["role"]):
                self.login(actor)
                page = self.client.get("/")
                self.assertEqual(page.status_code, 200)
                nav = page.text.split('aria-label="工作台">', 1)[1].split("</nav>", 1)[0]
                numbers = re.findall(r'<span class="nav-index"[^>]*>(\d+)</span>', nav)
                self.assertEqual(numbers, [f"{i:02d}" for i in range(1, count + 1)])
                self.assertIn(">04</span><span>需求助手</span>", nav)
                self.assertIn(">05</span><span>每日填报</span>", nav)
                self.assertIn(">06</span><span>系统问答</span>", nav)
                self.assertIn(f">{count:02d}</span><span>Skills 共享</span>", nav)
                self.assertEqual(nav.count('data-view="skills"'), 1)

    def test_isolation_and_authentication(self):
        self.assertEqual(self.client.get("/requirements").status_code, 200)
        self.assertEqual(self.client.post(self.remote + "/claim").status_code, 401)
        self.login(self.admin)
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.assertFalse(self.client.get("/api/stories").json()["drafts"])
        self.client.cookies.clear()
        self.assertEqual(
            self.client.get("/requirements", follow_redirects=False).status_code, 303
        )
        self.assertEqual(self.client.get("/api/stories").status_code, 401)

    def test_websocket_bound_to_heartbeat(self):
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO runners(runner_id,last_seen_at,detail) VALUES(?,?,?)",
                (
                    self.project["runner_id"],
                    db.utc_now(),
                    json.dumps({"execution_session_id": "test-session"}),
                ),
            )
        with self.client.websocket_connect(
            self.remote + "/live", headers=self.headers
        ) as socket:
            socket.send_json({"configured": True, "model": "glm-5.4", "index": {}})
            self.assertEqual(socket.receive_text(), "check")
            self.assertTrue(
                self.client.get("/api/stories").json()["projects"][0]["online"]
            )
            self.submit()
            self.assertEqual(socket.receive_text(), "ping")

    def test_revision_idempotency_import_pending_and_events(self):
        key = str(uuid4())
        self.assertEqual(self.submit(id=key).status_code, 202)
        self.assertEqual(self.submit(id=key).status_code, 202)
        self.assertEqual(self.submit().status_code, 409)
        job = self.claim()
        self.assertIsNone(self.claim())
        self.assertEqual(self.update({**job, "token": "stale"}, {}).status_code, 403)
        result = {"document": DOC, "pending": ["是否去重？"], "reply": "确认范围"}
        self.assertEqual(self.update(job, result).status_code, 200)
        self.assertEqual(self.update(job, result).json()["status"], "completed")
        self.assertIn("completed", self.client.get(self.path + "/events").text)
        d = self.draft()
        self.assertEqual(len(d["messages"]), 2)
        self.assertEqual(
            d["document"]["title"], "【" + self.project["name"] + "】汇总任务"
        )
        self.assertEqual(self.submit("review").status_code, 422)
        self.assertEqual(self.submit(revision=1).status_code, 409)
        self.assertEqual(
            self.client.patch(
                self.path, json={"revision": 2, "document": DOC, "resolved": True}
            ).status_code,
            422,
        )
        body = dict(
            revision=2, document={**DOC, "scope": "月报按编号去重"}, resolved=True
        )
        self.assertEqual(self.client.patch(self.path, json=body).json()["blockers"], [])
        self.assertEqual(self.submit("import", item=1).status_code, 422)

    def test_private_attachment_and_interruption(self):
        url = self.path + "/assets?revision=1"
        self.assertEqual(
            self.client.post(url, files={"file": ("bad.jpg", b"bad")}).status_code, 422
        )
        data = self.client.post(
            url, files={"file": ("sample.md", "月报任务号 AAB".encode())}
        ).json()
        self.assertEqual(data["files"][0]["name"], "sample.md")
        self.assertNotIn("preview", data["files"][0])
        self.assertEqual(self.submit("research", text="").status_code, 202)
        self.assertIsNone(self.claim())
        job = self.claim("research")
        self.assertIn("AAB", job["assets"][0]["preview"])
        self.assertEqual(self.client.post(self.path + "/stop").status_code, 200)
        self.assertEqual(self.update(job, {}).json()["status"], "failed")
        self.assertEqual(len(self.draft()["files"]), 1)
        self.assertFalse(self.draft()["messages"])

    def test_create_requires_preview_and_explicit_confirmation_and_write_lock(self):
        self.populate()
        self.assertEqual(self.submit("create", confirmed=True).status_code, 422)
        self.assertEqual(self.submit("review").status_code, 202)
        self.update(
            self.claim(),
            {
                "feature": {"id": 42},
                "fields": {"区域": "四川"},
                "choices": {"区域": ["四川"]},
                "duplicates": [{"id": 10}],
            },
        )
        data = dict(
            confirmed=True,
            review_id=self.draft()["review"]["id"],
            fields={"区域": "四川"},
        )
        self.assertEqual(self.submit("create", **data).status_code, 422)
        data["allow_duplicate"] = True
        self.assertEqual(
            self.submit("create", **{**data, "feature_id": 43}).status_code, 422
        )
        self.assertEqual(
            self.submit("create", **{**data, "fields": {"区域": "别处"}}).status_code,
            422,
        )
        self.assertEqual(self.submit("create", **data).status_code, 202)
        job = self.claim()
        self.assertEqual(job["payload"]["feature_id"],42)
        self.assertTrue(self.draft()["locked"])
        self.assertEqual(self.client.post(self.path + "/stop").status_code, 409)
        self.assertEqual(
            self.update(job, {"uncertain": True}, status="failed").status_code, 200
        )
        self.assertEqual(self.submit("create", **data).status_code, 409)

    def test_rejected_create_is_editable_and_success_is_final(self):
        self.populate()
        self.submit("review", feature_id=42)
        self.update(
            self.claim(),
            {
                "feature": {"id": 42},
                "fields": {"名称": "产品"},
                "choices": {},
                "duplicates": [],
            },
        )
        data = dict(
            confirmed=True,
            feature_id=42,
            review_id=self.draft()["review"]["id"],
            fields={"名称": "产品"},
        )
        self.submit("create", **data)
        self.update(self.claim(), {"uncertain": False}, "failed")
        self.assertFalse(self.draft()["locked"])
        self.submit("create", **data)
        self.update(self.claim(), {"id": 88, "url": "https://example.org/88"})
        self.assertEqual(self.draft()["created_item"], 88)
        self.assertEqual(self.submit("create", **data).status_code, 409)

    def test_missing_epic_metadata_is_prompted_once_and_cannot_skip_review(self):
        self.populate()
        details = {"项目名称": "巡检", "项目编号": "P123", "项目类型": "预实施项目"}
        self.assertEqual(self.submit("review", epic_fields=details).status_code, 422)
        self.submit("review")
        job = self.claim()
        self.assertNotIn("feature_id", job["payload"])
        self.update(job, {"needs_epic": True})
        self.assertTrue(self.draft()["review"]["needs_epic"])
        self.assertEqual(
            self.submit("create", confirmed=True, review_id=job["id"]).status_code,
            422,
        )
        self.assertEqual(self.submit("review", epic_fields=details).status_code, 202)
        self.assertEqual(self.claim()["payload"]["epic_fields"], details)

    def test_only_authorized_history_used(self):
        for actor, n in ((self.pm, 111), (self.admin, 222)):
            i = db.create_delivery_request(
                self.project, actor["id"], n, self.project["delivery_mode"], []
            )
            db.update_request(
                i,
                status="delivered",
                title="合计填报",
                requirement_summary="查询汇总",
                completed_at=db.utc_now(),
            )
        self.submit()
        job = self.claim()
        self.assertEqual([x["work_item_id"] for x in job["history"]], [111])
        self.assertEqual(
            kb.scoped_context(job, self.project)["history"][0]["ref"], "TFS #111"
        )

    def test_mcp_and_model_loop(self):
        with kb.Knowledge({"history": []}, self.project) as service:
            self.assertEqual(len(service.tools), 3)
            self.assertEqual(
                service.search(
                    "lookup_rules", {"project": "elsewhere", "query": "测试"}
                ),
                [],
            )
            self.assertEqual(service.search("read_file", {"query": "测试"}), [])
        self.submit()
        job = self.claim()
        call = {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "tool1",
                    "function": {
                        "name": "lookup_rules",
                        "arguments": '{"query":"月报"}',
                    },
                }
            ],
        }
        outcome = {
            "content": json.dumps(
                {
                    **DOC,
                    "reply": "完成",
                    "question": "选择岗位？",
                    "dimension": "role",
                    "options": ["管理员"],
                }
            )
        }
        with patch.object(brain, "stream", side_effect=[call, outcome]) as llm:
            response = brain.analyze(
                job, self.project, [], lambda *args: None, lambda: False
            )
        self.assertEqual(llm.call_count, 2)
        self.assertIsNone(llm.call_args.args[1])
        self.assertEqual(response["question"]["options"], [])
        self.assertTrue(response["pending"])

    def test_pat_bound_to_owner_and_runner_without_echo_or_model_access(self):
        from app.services import intake_identity as identity
        from app.intake_api import online
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        import base64

        cfg = main.settings
        rid = self.project["runner_id"]
        root = cfg.data_dir
        private, public = identity.keypair(root)
        online(rid, {"public_key": public})
        base = "https://example.org/tfs"
        with db.transaction() as c:
            c.execute(
                "UPDATE projects SET simulation_mode=0,tfs_collection_url=?", (base,)
            )
        addr = "/api/me/story-pat"
        secret = uuid4().hex
        packet = {
            "user": self.pm["id"],
            "runner": rid,
            "collections": [base],
            "pat": secret,
        }
        buf = private.public_key().encrypt(
            json.dumps(packet).encode(),
            padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=identity.LABEL,
            ),
        )
        data = {
            "runner": rid,
            "key_id": public["key_id"],
            "suffix": secret[-4:],
            "envelope": base64.b64encode(buf).decode(),
        }
        headers = {"X-Story-Intent": "personal"}
        self.assertEqual(self.client.put(addr, json=data).status_code, 403)
        bad = self.client.put(addr, json={**data, "pat": secret}, headers=headers)
        self.assertEqual(bad.status_code, 422)
        self.assertNotIn(secret, bad.text)
        written = self.client.put(addr, json=data, headers=headers)
        self.assertEqual(written.status_code, 200, written.text)
        self.assertNotIn(data["envelope"], written.text)
        self.assertNotIn(secret, written.text)
        self.assertEqual(
            self.client.put(
                addr, json={**data, "suffix": secret}, headers=headers
            ).status_code,
            422,
        )
        self.assertEqual(self.client.get("/api/users").status_code, 403)
        self.submit()
        job = self.claim()
        self.assertFalse(job["credential"])
        self.update(job, {"document": DOC, "reply": "完成"})
        self.submit("review", feature_id=77)
        job = self.claim()
        p = dict(self.project, tfs_collection_url=base)
        self.assertEqual(identity.personal_client(job, p).pat, secret)
        with self.assertRaises(brain.IntakeError):
            identity.personal_client({**job, "actor": self.admin}, p)
        with self.assertRaises(brain.IntakeError):
            identity.personal_client(
                job, dict(p, tfs_collection_url="https://another.example.org")
            )
        self.update(
            job, {"feature": {"id": 77}, "fields": {}, "choices": {}, "duplicates": []}
        )
        self.login(self.admin)
        self.assertFalse(self.client.get(addr).json()["workers"][0]["configured"])
        response = self.client.get("/api/users")
        self.assertNotIn(secret, response.text)
        self.assertNotIn(data["envelope"], response.text)
        user = next(u for u in response.json()["users"] if u["id"] == self.pm["id"])
        self.assertEqual(user["pats"][0]["masked"], "•••• •••• " + secret[-4:])
        self.assertTrue(
            {"tasks", "delivered", "stories", "created_at", "last_request_at"}
            <= set(user)
        )
        self.login(self.pm)
        self.assertTrue(self.client.get(addr).json()["workers"][0]["configured"])
        self.client.request("DELETE", addr, json={"runner": rid}, headers=headers)
        self.assertEqual(
            self.submit(
                "create", feature_id=77, confirmed=True, review_id=job["id"]
            ).status_code,
            422,
        )
        self.assertFalse(self.client.get(addr).json()["workers"][0]["configured"])
        self.assertNotIn(secret, str(db.rows("SELECT detail FROM audit_logs")))

    def test_identify_and_ask_without_creating_a_default_story(self):
        before = self.client.get("/api/stories").json()["drafts"]
        result = self.client.post(
            "/api/stories/identify", json={"text": "增加一个合计行"}
        ).json()
        self.assertTrue(result["question"])
        self.assertFalse(result["project_key"])
        named = self.client.post(
            "/api/stories/identify", json={"text": self.project["name"] + "增加合计行"}
        ).json()
        self.assertEqual(named["project_key"], self.project["project_key"])
        materials = self.client.post(
            "/api/stories/identify-material",
            files={"files": ("story.txt", self.project["name"].encode())},
        )
        self.assertEqual(materials.json()["project_key"], self.project["project_key"])
        self.assertEqual(self.client.get("/api/stories").json()["drafts"], before)


class StoryUnitTests(unittest.TestCase):
    def test_project_resolution_suppresses_nested_aliases_and_asks_on_multiple(self):
        from app.services.story_routing import identify

        projects = [
            {
                "name": "成都网络发令",
                "project_key": "cd",
                "routing_title_keywords": ["成都网络下令"],
            },
            {
                "name": "网络发令APP",
                "project_key": "app",
                "routing_title_keywords": ["成都网络发令APP", "网络下令APP"],
            },
            {"name": "南充网络发令", "project_key": "nc"},
            {"name": "阿坝自巡航", "project_key": "ab1"},
            {"name": "阿坝调度日志", "project_key": "ab2"},
        ]
        for text, key in [
            ("成都网络下令增加合计", "cd"),
            ("成都网络发令 APP 调整", "app"),
            ("南充网络下令APP签到", "app"),
            ("成都的网络发令", "cd"),
            ("成都的APP", "app"),
            ("阿坝日志", "ab2"),
            ("南充网络发令，不修改成都网络发令", "nc"),
            ("成都网络发令和南充网络发令", ""),
            ("阿坝需要增加字段", ""),
            ("操作票合计", ""),
        ]:
            self.assertEqual(identify(text, projects)["project_key"], key, text)
        self.assertEqual(set(identify("阿坝", projects)["candidates"]), {"ab1", "ab2"})
        self.assertEqual(
            identify("成都网络发令", [{**projects[0], "enabled": False}])[
                "project_key"
            ],
            "",
        )

    def test_parent_must_be_tfs_feature_same_team(self):
        client = Mock()
        t = intake_tfs.StoryTfs(
            {"tfs_collection_url": "https://example.org", "tfs_project": "Sample"},
            client,
        )
        fields = {
            "System.Title": "汇总",
            "System.WorkItemType": "特性",
            "System.TeamProject": "Sample",
            "System.State": "新建",
        }
        client._request.return_value = {"id": 22, "fields": fields}
        self.assertEqual(t.feature(22)["title"], "汇总")
        for v in [0, -1, None, True]:
            with self.assertRaises(brain.IntakeError):
                t.feature(v)
        fields["System.TeamProject"] = "Other"
        with self.assertRaises(brain.IntakeError):
            t.feature(22)
        fields.update(
            {"System.TeamProject": "Sample", "System.WorkItemType": "用户情景"}
        )
        with self.assertRaises(brain.IntakeError):
            t.feature(22)

    def test_project_index_and_archived_facts_are_isolated(self):
        conn = kb.connect(":memory:")
        self.addCleanup(conn.close)
        with conn:
            for p in ("A", "B"):
                conn.execute(
                    "INSERT INTO terms VALUES(?,?,?,?,?)",
                    (p, p, p, "审核 提醒", json.dumps(["file", ["审核", "提醒"]])),
                )
        context = {"key": "A", "history": [], "facts": []}
        self.assertEqual(
            [
                x["ref"]
                for x in kb.lookup(conn, context, "lookup_code", {"query": "审核提醒"})
            ],
            ["本地代码 A"],
        )
        for inputs in ({"query": "abc", "path": "other"}, {"query": "x" * 160}):
            with self.assertRaises(ValueError):
                kb.lookup(conn, context, "lookup_rules", inputs)

    def test_escaping_validation_and_redaction(self):
        doc = intake.document(
            {
                **DOC,
                "background": "隐藏 <script> & 标记",
                "checks": ["1. 隐藏 <script> 脚本", "2. 1.5 秒内显示结果"],
            },
            "月报",
        )
        self.assertEqual(
            intake.render_description(doc), "需求背景\n隐藏 <script> & 标记\n适用范围\n月报，跨页"
        )
        self.assertIn("隐藏 &lt;script&gt; &amp; 标记", intake.render_description(doc, rich=True))
        checks = intake.render_acceptance(doc["checks"])
        self.assertNotIn("<script>", checks)
        self.assertEqual(intake.description_criteria(checks), doc["checks"])
        self.assertEqual(intake.blockers(doc, []), [])
        self.assertTrue(intake.blockers({**DOC, "checks": []}, []))
        self.assertTrue(intake.blockers({**DOC, "checks": ["测试无误"]}, []))
        self.assertNotIn("123456", intake.public_text("密码：123456"))
        with patch.dict(os.environ, {"AUTODEV_INTAKE_API_KEY": "demo"}):
            self.assertNotIn("AUTODEV_INTAKE_API_KEY", sanitized_process_env())

    def test_prompt_options_and_question_limit(self):
        raw = {
            **DOC,
            "question": "哪些岗位可以使用？",
            "options": ["模型猜测"],
            "dimension": "role",
        }
        d = {"messages": [], "project": "巡检", "pending": []}
        self.assertEqual(
            brain.normalize(raw, d, {"role": ["真实角色"]}, [], [])["question"][
                "options"
            ],
            ["真实角色"],
        )
        d["messages"] = [{"question": {"text": "哪些岗位可以使用?"}}]
        self.assertIsNone(brain.normalize(raw, d, {}, [], [])["question"])
        d["messages"] = [{"question": {"text": "前序问题"}}] * 4
        result = brain.normalize(raw, d, {}, [], [])
        self.assertIsNone(result["question"])
        self.assertTrue(result["pending"])
        raw.update(
            question="相同任务出现在两个班组，是否去重？",
            pending=["按编号去重还是直接相加？"],
        )
        self.assertEqual(len(brain.normalize(raw, d, {}, [], [])["pending"]), 1)

    def test_provider_stream_and_no_private_reasoning_in_progress(self):
        response = [
            {"choices": [{"delta": {"reasoning_content": "private"}}]},
            {
                "choices": [
                    {
                        "delta": {"content": '{"reply":"已核实范围"}'},
                        "finish_reason": "stop",
                    }
                ]
            },
        ]
        content = "\n".join(
            "data: " + json.dumps(x, ensure_ascii=False) for x in response
        )

        def fake(request):
            self.assertEqual(request.url.host, "open.bigmodel.cn")
            return httpx.Response(200, text=content)

        with (
            httpx.Client(transport=httpx.MockTransport(fake)) as client,
            patch.object(brain, "client", return_value=client),
            patch.dict(
                os.environ,
                {"AUTODEV_INTAKE_API_KEY": "fake", "AUTODEV_INTAKE_PROVIDER": "glm"},
            ),
        ):
            progress = Mock()
            reply = brain.stream([], None, progress)
            self.assertEqual(json.loads(reply["content"])["reply"], "已核实范围")
            self.assertNotIn("private", str(progress.call_args))
            self.assertNotIn("private", str(reply))

    def test_confirmed_tfs_creates_only_new_and_checks_duplicate_tag(self):
        client = Mock()
        client._request.return_value = {"id": 456}
        p = dict(
            project_key="proj",
            name="巡检",
            tfs_project="Demo",
            tfs_collection_url="https://example.org",
        )
        t = intake_tfs.StoryTfs(p, client)
        t.mapping = Mock(return_value={"开始日期": "Start", "目标日期": "End"})
        feature = {"id": 33, "title": "月度统计"}
        self.enterContext(patch.object(intake_tfs.StoryParents, "verified",return_value=feature))
        t.identity = Mock(return_value={"id": "self", "personal": True})
        t.duplicates = Mock(return_value=[])
        t.query = Mock(return_value=[])
        fields = {"开始日期": "2026-12-20", "目标日期": "2026-12-22"}
        job = {
            "draft": {
                "id": "id",
                "document": intake.document(DOC, "巡检"),
                "pending": [],
                "review": {
                    "choices": {},
                    "fields": fields,
                    "feature": feature,
                    "identity": t.identity.return_value,
                },
            },
            "payload": {"fields": fields, "approved": [], "feature_id": 33},
        }
        self.assertEqual(t.create_confirmed(job)["id"], 456)
        patchdata = {
            x["path"]: x["value"] for x in client._request.call_args.kwargs["json"]
        }
        self.assertNotIn("/fields/System.State", patchdata)
        self.assertEqual(
            patchdata["/relations/-"],
            {
                "rel": "System.LinkTypes.Hierarchy-Reverse",
                "url": "https://example.org/_apis/wit/workItems/33",
            },
        )
        self.assertEqual(
            patchdata["/fields/System.Description"],
            "<p>需求背景</p><p>按班组分列的任务可能重复</p><p>适用范围</p><p>月报，跨页</p>",
        )
        self.assertEqual(
            patchdata["/fields/Microsoft.VSTS.Common.AcceptanceCriteria"],
            "<ol><li>编号 A、A、B 汇总为两项</li><li>导出与筛选后的总数保持一致</li></ol>",
        )
        t.query.return_value = [{"id": 456}]
        self.assertEqual(t.create_confirmed(job)["id"], 456)
        self.assertEqual(client._request.call_count, 1)
        t.query.return_value = []
        client._request.side_effect = TimeoutError()
        with self.assertRaises(intake_tfs.UnconfirmedWrite):
            t.create_confirmed(job)

    def test_scoped_import_rejects_namesake_and_never_mutates(self):
        p = {
            "project_key": "sample",
            "name": "演示项目",
            "tfs_project": "Team",
            "tfs_collection_url": "https://example.org",
        }
        client = Mock()
        client._request.return_value = {
            "rev": 9,
            "fields": {
                "System.CreatedBy": "同名 <test\\first>",
                "System.Title": "【演示项目】测试",
                "System.TeamProject": "Team",
                "System.WorkItemType": "用户情景",
                "System.Description": "<p>保持现有导出</p>",
                "Microsoft.VSTS.Common.AcceptanceCriteria": "无重复编号",
            },
        }
        t = intake_tfs.StoryTfs(p, client)
        t.personal = False
        job = {
            "payload": {"item": 22},
            "actor": {"username": "another", "role": "pm", "display_name": "同名"},
        }
        with patch("app.project_catalog.load_project_presets", return_value=[p]):
            with self.assertRaises(brain.IntakeError):
                t.import_story(job)
            job["actor"]["username"] = "first"
            r = t.import_story(job)
            self.assertIn("无重复编号", r["import_text"])
            self.assertTrue(r["pending"])
            self.assertTrue(
                all(a.args[0] == "GET" for a in client._request.call_args_list)
            )

    def test_project_sources_include_no_raw_paths_or_credentials(self):
        p = dict(name="演示项目", project_key="sample")
        j = {
            "history": [
                dict(
                    title="操作票",
                    requirement_summary="账号:abc",
                    verified_scope="合计",
                    feedback_note="域外信息，人员权限有误",
                    work_item_id=2,
                    updated_at="2026-10-12",
                )
            ]
        }
        ctx = kb.scoped_context(j, p)
        self.assertNotIn("abc", intake.dump(ctx))
        self.assertIn("权限", ctx["history"][0]["focus"])
        self.assertIn("合计", ctx["history"][0]["terms"])

    def test_provider_tool_stream_reassembles_without_executing(self):
        def fake(request):
            chunks = [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "c",
                                "function": {
                                    "name": "lookup_rules",
                                    "arguments": '{"query":',
                                },
                            }
                        ]
                    }
                },
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '"新任务"}'}}
                        ]
                    },
                    "finish_reason": "tool_calls",
                },
            ]
            return httpx.Response(
                200,
                text="\n".join("data: " + json.dumps({"choices": [v]}) for v in chunks),
            )

        with (
            httpx.Client(transport=httpx.MockTransport(fake)) as client,
            patch.object(brain, "client", return_value=client),
            patch.dict(
                os.environ,
                {"AUTODEV_INTAKE_API_KEY": "fake", "AUTODEV_INTAKE_PROVIDER": "glm"},
            ),
        ):
            reply = brain.stream([], kb.TOOLS, Mock())
            self.assertEqual(
                json.loads(reply["tool_calls"][0]["function"]["arguments"]),
                {"query": "新任务"},
            )

    def test_research_uses_only_authorized_evidence_with_isolated_tools(self):
        from app.services import intake_research

        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(intake_research, "extract", return_value=["操作票审核"]),
            patch(
                "app.services.project_qa_runner.answer",
                return_value="当前提示可能与审核流程有关",
            ) as answer,
        ):
            b = main.settings.data_dir
            try:
                object.__setattr__(main.settings, "data_dir", Path(root))
                value = intake_research.research(
                    {"model_config": {}},
                    {"name": "测试"},
                    [("test", "123456789", "file")],
                    "审核",
                    lambda: False,
                )
            finally:
                object.__setattr__(main.settings, "data_dir", b)
            self.assertIn("123456789", value["ref"])
            self.assertFalse(answer.call_args.args[0]["local_knowledge"])
