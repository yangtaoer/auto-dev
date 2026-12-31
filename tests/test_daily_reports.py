import json
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app import db, main
from app.services import daily_calendar as calendar
from app.services import daily_mail, daily_queue, daily_reports, daily_runner
from app.services import daily_scheduler as schedule
from app.services import daily_template as forms
from app.services.daily_tfs import SCHEDULE, DailyTfs
from app.services.delivery import BRAND_MARK_CID, Mailer
from app.services.intake_brain import IntakeError
from app.services.intake_tfs import UnconfirmedWrite

FIXED = {
    "title": "{日期} {项目} {身份}日报",
    "style": "numbered",
    "sections": [
        {"name": "工作内容", "source": "fixed", "text": "持续跟进{项目}相关工作。"}
    ],
}


class DailyTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for k, v in dict(
            data_dir=tmp,
            worker_enabled=False,
            seed_demo=True,
            environment="development",
            smtp_host="",
            runner_token="daily-test",
            redis_url="",
            project_preset_dir=tmp / "presets",
        ).items():
            self.addCleanup(
                object.__setattr__, main.settings, k, getattr(main.settings, k)
            )
            object.__setattr__(main.settings, k, v)
        self.client = self.enterContext(TestClient(main.app))
        self.pm = db.row("SELECT * FROM users WHERE role='pm'")
        self.admin = db.row("SELECT * FROM users WHERE role='admin'")
        self.project = db.row("SELECT * FROM projects LIMIT 1")
        self.project["simulation_mode"] = False
        self.rid = self.project["runner_id"]
        self.pkey = self.project["project_key"]
        self.login(self.pm)
        self.t = datetime(2026, 12, 25, 17, 30, tzinfo=calendar.CN)
        self.enterContext(patch.object(calendar, "today", return_value=self.t.date()))
        self.options = {
            "role": "项目经理",
            "parent": 342,
            "activity": "需求",
            "hours": 7.5,
            "kind": "任务",
        }
        self.config = {
            "role": "项目经理",
            "project_key": self.pkey,
            "parents": {self.pkey: {"任务": 342, "用户情景": 8}},
            "activity": "需求",
            "time": "17:30",
        }
        self.review = {
            "identity": {"id": "self", "name": "项目经理", "personal": True},
            "parent": {
                "id": 342,
                "type": "用户情景",
                "area": "Team",
                "title": "项目沟通",
            },
            "iteration": "Team\\日迭代",
            "area": "Team",
            "title": "示例",
        }
        self.headers = {
            "Authorization": "Bearer daily-test",
            "X-AutoDev-Runner-Id": self.rid,
            "X-AutoDev-Execution-Session": "test-session",
        }
        with db.transaction() as c:
            c.execute(
                "UPDATE projects SET simulation_mode=0 WHERE project_key=?",
                (self.pkey,),
            )
            c.execute(
                "INSERT INTO story_credentials VALUES(?,?,?,?,?,?,?)",
                (
                    self.pm["id"],
                    self.rid,
                    1,
                    "key",
                    "private-envelope",
                    "abcd",
                    db.utc_now(),
                ),
            )

    def login(self, u):
        self.client.cookies.clear()
        self.client.cookies.set("autodev_session", db.create_session(u["id"])[0])

    def send(self, path, data, code=200, method="post"):
        res = getattr(self.client, method)("/api/daily" + path, json=data)
        self.assertEqual(res.status_code, code, res.text[:650])
        return res.json()

    def get(self, path=""):
        res = self.client.get("/api/daily" + path)
        self.assertEqual(res.status_code, 200, res.text[:280])
        self.assertIn("no-store", res.headers["cache-control"])
        self.assertNotIn("private-envelope", res.text)
        return res.json()

    def prefs(self):
        return self.send(
            "/profile", {"revision": 0, "config": self.config}, method="put"
        )

    def template(self, template=FIXED):
        return self.send(
            "/template",
            {
                "revision": 1,
                "kind": "任务",
                "role": "项目经理",
                "confirmed": True,
                "template": template,
            },
            method="put",
        )

    def claim(self):
        return self.client.post("/api/runner/daily/claim", headers=self.headers).json()[
            "job"
        ]

    def update(self, job, result, event="completed", message=""):
        res = self.client.patch(
            "/api/runner/daily/" + job["id"],
            headers=self.headers,
            json=dict(event=event, token=job["token"], result=result, message=message),
        )
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def enable(self, template=FIXED):
        self.prefs()
        self.template(template)
        plan = self.send("/plan", {"revision": 2}, 202)
        job = self.claim()
        self.assertEqual(job["kind"], "plan")
        self.update(job, {"review": self.review, "email": job["payload"]["email"]})
        with patch("app.daily_api.Mailer.configured", return_value=True):
            prefs = self.send(
                "/enable", {"revision": 2, "plan_id": plan["id"], "confirmed": True}
            )
        self.assertTrue(prefs["enabled"])
        # Simulate an approval on the previous working day regardless of the host date.
        with db.transaction() as c:
            c.execute(
                """UPDATE daily_profiles SET approval=json_set(approval,'$.approved_at',?)""",
                ((self.t - timedelta(days=1)).isoformat(),),
            )

    def entry(self):
        return self.send(
            "/entry",
            dict(
                revision=0,
                day="2026-12-25",
                project_key=self.pkey,
                raw="确认了进度",
                options=self.options,
                document={"title": "沟通", "body": "已确认进度"},
            ),
            method="put",
        )

    def test_parent_only_settings_lookup_parse_and_manual_story(self):
        self.config = {"role": "研发", "parent": 342, "hours": 5.5, "kind": "用户情景"}
        prefs = self.prefs()
        self.assertTrue(self.get()["connection"]["personal"])
        self.assertEqual(prefs["config"]["project_key"], self.pkey)
        self.assertEqual(forms.Config(**prefs["config"]).options().parent, 342)
        self.send("/lookup", {"kind": "用户情景", "search": "#342"}, 202)
        lookup = self.claim()
        self.assertEqual(lookup["credential"]["revision"], "1")
        self.assertEqual(lookup["project_key"], self.pkey)
        self.update(lookup, {"parents": [self.review["parent"]]})
        self.send(
            "/parse",
            {"kind": "用户情景", "role": "研发", "messages": ["写背景和验收"]},
            202,
        )
        self.assertEqual(self.claim()["kind"], "parse")
        data = dict(
            day="2026-12-22",
            revision=0,
            options={"kind": "用户情景", "role": "研发"},
            document=dict(title="导出", body="支持导出", checks=["可下载"]),
        )
        entry = self.send("/entry", data, method="put")
        self.assertEqual(entry["options"]["hours"], 5.5)
        self.assertEqual(entry["options"]["parent"], 342)
        self.assertEqual(self.get("?day=2026-12-22")["entry"]["id"], entry["id"])
        self.send("/entries/" + entry["id"] + "/review", {"revision": 1}, 202)
        self.assertEqual(self.claim()["entry"]["day"], "2026-12-22")
        for bad in (0, -1, 24.1):
            self.send(
                "/entry", {**data, "options": {**self.config, "hours": bad}}, 422, "put"
            )

    def test_parent_only_plan_keeps_hours_and_filters_records_by_user_story(self):
        self.config = {
            "role": "项目经理",
            "parent": 342,
            "hours": 7.5,
            "activity": "需求",
        }
        self.enable({**FIXED, "sections": [{"name": "进度", "source": "records"}]})
        self.send("/plan", {"revision": 3}, 409)
        for wid, title in ((342, "本人所选父级"), (343, "同系统其他工作")):
            rid = db.create_delivery_request(
                self.project, self.pm["id"], wid, self.project["delivery_mode"], []
            )
            db.update_request(
                rid, title=title, created_at=self.t.astimezone(UTC).isoformat()
            )
        schedule.tick(self.t)
        job = self.claim()
        self.assertEqual(job["entry"]["options"]["parent"], 342)
        self.assertEqual(job["entry"]["options"]["hours"], 7.5)
        context = job["payload"]["context"]
        self.assertEqual(context["project"], self.review["parent"]["title"])
        self.assertIn("本人所选父级", context["records"])
        self.assertNotIn("同系统其他工作", context["records"])
        self.assertIsNone(self.claim())

    def test_scheduled_story_resolves_the_parent_before_writing_and_sends_the_receipt(
        self,
    ):
        self.config = {"role": "研发", "kind": "用户情景", "hours": 4.5, "parent": 342}
        self.prefs()
        self.send(
            "/template",
            {
                "revision": 1,
                "role": "研发",
                "kind": "用户情景",
                "confirmed": True,
                "template": {
                    "title": "支持导出",
                    "style": "blocks",
                    "sections": [
                        {"name": "内容", "source": "fixed", "text": "按日期导出"},
                        {
                            "name": "验收",
                            "source": "fixed",
                            "text": "清单可下载",
                            "acceptance": True,
                        },
                    ],
                },
            },
            method="put",
        )
        posts = []

        def tfs(method, url, **kwargs):
            if method == "GET" and url.endswith("/workitems/342"):
                return {
                    "id": 342,
                    "fields": {
                        "System.Title": "【日报】查询",
                        "System.WorkItemType": "用户情景",
                        "System.TeamProject": "Other",
                        "System.AreaPath": "Other\\A",
                        "System.State": "已评审",
                        "Custom.product": "父级产品",
                    },
                }
            self.assertIn("/Other/_apis/wit/", url)
            if method == "POST" and "wiql" in url:
                return {"workItems": []}
            if method == "POST" and "workitems/$" in url:
                posts.append({x["path"]: x["value"] for x in kwargs["json"]})
                return {"id": 556}
            self.fail(f"unexpected TFS operation {method}")

        client = Mock()
        client._request.side_effect = tfs
        with (
            patch("app.services.intake_identity.personal_client", return_value=client),
            patch.object(DailyTfs, "identity", return_value=self.review["identity"]),
            patch.object(
                DailyTfs,
                "mapping",
                return_value={
                    "产品名称": "Custom.product",
                    "情景任务工时": "Custom.hours",
                },
            ),
            patch.object(
                DailyTfs,
                "story_fields",
                return_value={"fields": {"迭代路径": "Other\\迭代A"}},
            ),
            patch("app.daily_api.Mailer.configured", return_value=True),
        ):
            plan = self.send("/plan", {"revision": 2}, 202)
            job = self.claim()
            preview = daily_runner.execute(job, self.project, Mock())
            self.assertFalse(posts)
            self.assertEqual(preview["review"]["period"], "08:30–14:00")
            self.update(job, preview)
            self.send(
                "/enable", {"revision": 2, "plan_id": plan["id"], "confirmed": True}
            )
            with db.transaction() as c:
                c.execute(
                    "UPDATE daily_profiles SET approval=json_set(approval,'$.approved_at',?)",
                    ((self.t - timedelta(days=1)).isoformat(),),
                )
            schedule.tick(self.t)
            job = self.claim()
            result = daily_runner.execute(
                job, self.project, lambda x: self.update(job, x, "writing")
            )
            self.update(job, result)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["/fields/Custom.hours"], 4.5)
        self.assertEqual(
            posts[0]["/fields/" + SCHEDULE + "TargetDate"], "2026-12-25T14:00:00+08:00"
        )
        self.assertTrue(posts[0]["/relations/-"]["url"].endswith("/342"))
        self.assertEqual(self.get()["entry"]["review"]["parent"]["team"], "Other")
        mailer = Mock()
        self.assertTrue(schedule.send_next(mailer))
        for value in (
            "【日报】支持导出",
            "清单可下载",
            "08:30–14:00",
            "Other\\迭代A",
            "#342",
            "#556",
        ):
            self.assertIn(value, mailer.send.call_args.kwargs["html_body"])

    def test_template_dialogue_is_a_proposal_not_authorization(self):
        self.prefs()
        self.send("/plan", {"revision": 1}, 422)
        self.send(
            "/template",
            {"role": "项目经理", "kind": "任务", "revision": 1, "template": FIXED},
            422,
            "put",
        )
        draft = self.send(
            "/parse",
            {
                "role": "项目经理",
                "kind": "任务",
                "project_key": self.pkey,
                "messages": ["每天固定写项目沟通", "把标题加上日期"],
            },
            202,
        )
        job = self.claim()
        self.assertFalse(job["credential"])
        with patch(
            "app.services.intake_brain.stream",
            return_value={
                "content": json.dumps({"reply": "已处理", "template": FIXED})
            },
        ) as model:
            result = daily_runner.execute(job, self.project, Mock())
            self.assertNotIn("private-envelope", str(model.call_args))
            self.assertIn("把标题加上日期", str(model.call_args))
        self.update(job, result)
        self.assertIn("template", self.get("/jobs/" + draft["id"])["result"])
        self.assertFalse(self.get()["templates"])
        self.assertFalse(self.template()["enabled"])
        self.send("/enable", dict(plan_id=draft["id"], revision=2, confirmed=True), 409)
        self.send("/profile", {"revision": 0, "config": self.config}, 409, "put")

    def test_automatic_fixed_copy_runs_once_without_daily_confirmation_and_mails_only_owner(
        self,
    ):
        self.enable()
        schedule.tick(self.t - timedelta(minutes=1))
        self.assertIsNone(self.claim())
        schedule.tick(self.t)
        schedule.tick(self.t + timedelta(minutes=5))
        job = self.claim()
        self.assertEqual(job["kind"], "auto")
        self.assertIsNone(self.claim())
        self.assertEqual(job["credential"]["envelope"], "private-envelope")
        client = Mock()
        with (
            patch("app.services.intake_identity.personal_client", return_value=client),
            patch.object(DailyTfs, "find_created", return_value=None),
            patch.object(DailyTfs, "inspect", return_value=(self.review, {})),
            patch.object(
                DailyTfs,
                "submit",
                return_value={
                    "item_id": 52,
                    "item_url": "https://test.example/52",
                    "state": "created",
                },
            ) as create,
            patch("app.services.intake_brain.stream", side_effect=AssertionError),
        ):
            result = daily_runner.execute(
                job, self.project, lambda x: self.update(job, x, "writing")
            )
        create.assert_called_once()
        self.update(job, result)
        self.update(job, result)
        schedule.tick(self.t)
        self.assertIsNone(self.claim())
        current = self.get()["entry"]
        self.assertEqual(current["item_id"], 52)
        self.assertEqual(current["origin"], "auto")
        self.assertIn("2026-12-25", current["document"]["title"])
        self.assertIn("持续跟进", current["document"]["body"])
        self.assertEqual(current["mail"], "queued")
        mailer = Mock()
        self.assertTrue(schedule.send_next(mailer))
        self.assertFalse(schedule.send_next(mailer))
        self.assertEqual(mailer.send.call_args.kwargs["to"], [self.pm["email"]])
        self.assertFalse(mailer.send.call_args.kwargs["include_admin_copy"])
        sent = mailer.send.call_args.kwargs
        for part in ("html_body", "text_body"):
            for value in (
                "#52",
                "#342",
                "项目沟通",
                "持续跟进",
                "08:30–17:30",
                "8 小时",
                "https://test.example/52",
                "?view=daily",
            ):
                self.assertIn(value, sent[part])
            self.assertNotIn("private-envelope", sent[part])
        self.assertIn('data-mail-theme="mint-editorial"', sent["html_body"])
        self.assertIn(f"cid:{BRAND_MARK_CID}", sent["html_body"])
        message = Mailer().build_message(**sent)
        self.assertIsNone(message.get("Cc"))
        self.assertTrue(
            any(p.get("Content-ID") == f"<{BRAND_MARK_CID}>" for p in message.walk())
        )
        self.assertIn("持续跟进", message.get_body(("plain",)).get_content())
        self.assertEqual(self.get()["entry"]["mail"], "sent")

    def test_schedule_skips_weekends_holidays_and_missing_calendars(self):
        self.enable()
        for day in ("2026-12-26", "2027-01-01", "2027-02-09", "2028-01-04"):
            schedule.tick(datetime.fromisoformat(day + "T17:35:00+08:00"))
        self.assertIsNone(self.claim())
        self.assertEqual(
            self.get("/history?month=2027-01")["records"][0]["title"], "节假日"
        )
        self.assertEqual(
            self.get("/history?month=2028-01")["records"][0]["title"], "日历待核对"
        )
        cfg = forms.Config(**self.config).model_dump()
        self.assertEqual(calendar.skip_reason(date(2027, 1, 31), cfg), "周末")
        self.assertFalse(
            calendar.skip_reason(date(2027, 1, 31), dict(cfg, makeup=True))
        )
        self.assertEqual(calendar.skip_reason(date(2026, 10, 1), cfg), "节假日")

    def test_disable_during_ai_blocks_outbound_create(self):
        self.enable()
        schedule.tick(self.t)
        job = self.claim()
        self.send("/pause", {"revision": 3})
        with self.assertRaises(RuntimeError):
            daily_queue.update(self.rid, job["id"], job["token"], "writing", {}, "")
        self.assertNotEqual(self.get()["entry"]["state"], "writing")

    def test_changed_personal_credential_fails_closed_and_queues_email(self):
        self.enable()
        with db.transaction() as c:
            c.execute("DELETE FROM story_credentials")
        schedule.tick(self.t)
        self.assertIsNone(self.claim())
        current = self.get()["entry"]
        self.assertEqual(current["state"], "failed")
        self.assertEqual(current["mail"], "queued")
        self.assertNotIn("private-envelope", str(current))
        self.assertEqual(
            db.row("select count(*) n from daily_jobs where kind='auto'")["n"], 1
        )

    def test_manual_create_requires_review_and_confirmation_and_lost_receipt_is_not_replayed(
        self,
    ):
        self.prefs()
        d = self.entry()
        path = "/entries/" + d["id"]
        self.send(path + "/submit", {"revision": 1, "confirmed": True}, 409)
        self.send(path + "/review", {"revision": 1}, 202)
        self.update(self.claim(), {"review": self.review})
        self.send(path + "/submit", {"revision": 2}, 409)
        self.send(path + "/submit", {"revision": 2, "confirmed": True}, 202)
        self.send(path + "/submit", {"revision": 2, "confirmed": True}, 409)
        job = self.claim()
        self.update(job, {}, "writing")
        with self.assertRaises(RuntimeError):
            daily_queue.update(self.rid, job["id"], job["token"], "writing", {}, "")
        with db.transaction() as c:
            daily_queue.expire(c, datetime.now(UTC) + timedelta(minutes=10))
        entry = self.get(path)
        self.assertEqual(entry["state"], "uncertain")
        self.send(
            path + "/submit", {"revision": entry["revision"], "confirmed": True}, 409
        )
        self.send(path + "/verify", {"revision": entry["revision"]}, 202)
        self.update(
            self.claim(),
            {"state": "created", "item_id": 27, "item_url": "https://example.org/27"},
        )
        self.assertEqual(self.get(path)["item_id"], 27)
        self.assertIsNone(self.claim())

    def test_private_report_even_for_admin_and_claim_requires_token(self):
        self.prefs()
        entry = self.entry()
        job = self.send("/entries/" + entry["id"] + "/organize", {"revision": 1}, 202)
        self.assertEqual(self.client.post("/api/runner/daily/claim").status_code, 401)
        self.login(self.admin)
        self.assertEqual(self.get()["revision"], 0)
        self.assertFalse(self.get("/history?month=2026-12")["records"])
        for path in ("/jobs/" + job["id"], "/entries/" + entry["id"]):
            self.assertEqual(self.client.get("/api/daily" + path).status_code, 404)
        with self.assertRaises(PermissionError):
            daily_queue.update(self.rid, job["id"], "invalid", "completed", {}, "")

    def test_new_template_revokes_old_schedule_and_plan(self):
        self.enable()
        updated = self.send(
            "/template",
            {
                "revision": 3,
                "kind": "任务",
                "role": "项目经理",
                "confirmed": True,
                "template": {**FIXED, "title": "新标题"},
            },
            method="put",
        )
        self.assertFalse(updated["enabled"])
        self.assertEqual(updated["approval"], {})
        schedule.tick(self.t)
        self.assertIsNone(self.claim())

    def test_auto_writes_and_submits_once_without_any_daily_copy_or_records(self):
        self.enable(forms.default_template("项目经理", "任务").model_dump())
        schedule.tick(self.t)
        job = self.claim()
        self.assertEqual(job["kind"], "auto")
        self.assertFalse(job["payload"]["context"]["input"])
        self.assertFalse(job["payload"]["context"]["records"])
        client = Mock()
        client._request.return_value = {"id": 53}
        generated = {
            "summary": "项目沟通与待办跟进",
            "content": [
                "梳理项目沟通要点。",
                "计划核对待办范围。",
                "无",
                "跟进未决事项。",
            ],
        }
        with (
            patch(
                "app.services.intake_brain.stream",
                return_value={"content": json.dumps(generated)},
            ) as model,
            patch("app.services.intake_identity.personal_client", return_value=client),
            patch.object(DailyTfs, "identity", return_value=self.review["identity"]),
            patch.object(DailyTfs, "parent", return_value=self.review["parent"]),
            patch.object(DailyTfs, "activities", return_value=["需求"]),
            patch.object(DailyTfs, "task_iteration", return_value="Team\\日迭代"),
            patch.object(DailyTfs, "ids", return_value=[]),
        ):
            result = daily_runner.execute(
                job, self.project, lambda x: self.update(job, x, "writing")
            )
        model.assert_called_once()
        messages, tools, _ = model.call_args.args
        self.assertIsNone(tools)
        self.assertNotIn("private-envelope", str(messages))
        self.assertNotIn(self.pm["email"], str(messages))
        data = json.loads(messages[1]["content"])
        self.assertEqual(data["父级主题"], "项目沟通")
        self.assertEqual(data["项目"], self.project["name"])
        self.assertEqual(data["填报日期"], self.t.date().isoformat())
        self.assertEqual(data["工作身份"], "项目经理")
        self.assertEqual(data["栏目"], forms.ROLES["项目经理"])
        client._request.assert_called_once()
        self.assertEqual(client._request.call_args.args[0], "POST")
        fields = {
            p["path"]: p["value"] for p in client._request.call_args.kwargs["json"]
        }
        self.assertEqual(fields["/fields/System.Title"], generated["summary"])
        self.assertIn(
            "1、项目推进：梳理项目沟通要点。", fields["/fields/System.Description"]
        )
        self.assertTrue(fields["/relations/-"]["url"].endswith("/342"))
        self.update(job, result)
        schedule.tick(self.t + timedelta(minutes=10))
        self.assertIsNone(self.claim())
        entry = self.get()["entry"]
        self.assertEqual(entry["item_id"], 53)
        self.assertEqual(entry["state"], "created")
        self.assertEqual(entry["document"]["title"], generated["summary"])
        self.assertEqual(entry["mail"], "queued")

    def test_auto_uses_only_own_daily_records_for_empty_input_and_records_sections(
        self,
    ):
        self.enable(
            {
                **FIXED,
                "sections": [
                    {"name": "项目推进", "source": "input"},
                    {"name": "其他", "source": "input", "text": "按计划跟进"},
                    {"name": "风险", "source": "records"},
                    {"name": "说明", "source": "fixed", "text": "固定原文"},
                ],
            }
        )
        for wid, (user, label, when) in enumerate(
            [
                (self.pm, "本人的项目记录", self.t),
                (self.admin, "其他人员记录", self.t),
                (self.pm, "前一天记录", self.t - timedelta(days=1)),
            ],
            100,
        ):
            rid = db.create_delivery_request(
                self.project, user["id"], wid, self.project["delivery_mode"], []
            )
            db.update_request(
                rid, title=label, created_at=when.astimezone(UTC).isoformat()
            )
        schedule.tick(self.t)
        job = self.claim()
        data = job["payload"]
        with patch.object(
            forms, "ai_json", return_value={"content": ["跟进项目", "无"]}
        ) as ai:
            doc = forms.render_report(
                forms.Template.model_validate(data["template"]),
                data["context"],
                automatic=True,
            )
        ai.assert_called_once()
        sent = ai.call_args.args[1]
        self.assertEqual(sent["栏目"], ["项目推进", "风险"])
        self.assertIn("本人的项目记录", sent["资料"])
        self.assertNotIn("其他人员记录", sent["资料"])
        self.assertNotIn("前一天记录", sent["资料"])
        self.assertEqual(
            doc["body"],
            "1、项目推进：跟进项目\n\n2、其他：按计划跟进\n\n3、风险：无\n\n4、说明：固定原文",
        )

    def test_bad_ai_response_and_smtp_unknown_never_replay_submission(self):
        self.enable({**FIXED, "sections": [{"name": "进展", "source": "input"}]})
        schedule.tick(self.t)
        job = self.claim()
        authorize = Mock()
        with (
            patch.object(forms, "ai_json", return_value={"content": []}),
            self.assertRaisesRegex(ValueError, "AI 未按所选模板") as error,
        ):
            daily_runner.execute(job, self.project, authorize)
        authorize.assert_not_called()
        self.update(job, {}, "failed", str(error.exception))
        mailer = Mock()
        mailer.send.side_effect = TimeoutError()
        self.assertTrue(schedule.send_next(mailer))
        self.assertFalse(schedule.send_next(mailer))
        self.assertEqual(self.get()["entry"]["mail"], "uncertain")
        schedule.tick(self.t + timedelta(hours=1))
        self.assertIsNone(self.claim())

    def test_automatic_reuses_saved_input_and_never_duplicates_manual_item(self):
        self.enable({**FIXED, "sections": [{"name": "进展", "source": "input"}]})
        entry = self.entry()
        schedule.tick(self.t)
        job = self.claim()
        self.assertEqual(job["entry"]["id"], entry["id"])
        self.assertEqual(job["payload"]["context"]["input"], "确认了进度")
        self.assertNotIn("raw", job["entry"])
        self.assertNotIn("records", job["payload"]["context"])
        self.assertIsNone(self.claim())

    def test_already_submitted_manually_skips_automatic_creation(self):
        self.enable()
        entry = self.entry()
        with db.transaction() as c:
            c.execute(
                "UPDATE daily_entries SET state='created',item_id=32 WHERE id=?",
                (entry["id"],),
            )
        schedule.tick(self.t)
        self.assertIsNone(self.claim())
        self.assertEqual(self.get()["entry"]["item_id"], 32)
        self.assertEqual(self.get()["run"]["reason"], "当日已有填报")

    def test_automatic_day_ends_without_replaying_a_queued_job(self):
        self.enable()
        schedule.tick(self.t)
        with db.transaction() as c:
            daily_queue.expire(c, (self.t + timedelta(days=1)).astimezone(UTC))
        self.assertIsNone(self.claim())
        self.assertEqual(self.get()["entry"]["state"], "failed")
        self.assertIn("未跨日提交", self.get()["entry"]["message"])

    def test_own_records_exclude_other_accounts(self):
        self.prefs()
        e = self.entry()
        for owner, label in [(self.admin, "其他人的记录"), (self.pm, "自己的进展")]:
            rid = db.create_delivery_request(
                self.project,
                owner["id"],
                100 + owner["id"],
                self.project["delivery_mode"],
                [],
            )
            db.update_request(
                rid, title=label, created_at=self.t.astimezone(UTC).isoformat()
            )
        with db.transaction() as c:
            t = forms.Template.model_validate(
                {**FIXED, "sections": [{"name": "工作", "source": "records"}]}
            )
            data = daily_reports.material(c, self.pm["id"], e, self.project, t)
        self.assertIn("自己的进展", data["context"]["records"])
        self.assertNotIn("其他人的记录", str(data))
        self.assertNotIn("input", data["context"])


class DailyMailTests(unittest.TestCase):
    def setUp(self):
        self.entry = {
            "day": "2026-12-25",
            "state": "created",
            "item_id": 51,
            "item_url": "https://tfs.example/_workitems/edit/51",
            "options": {"role": "运维", "kind": "用户情景", "parent": 42, "hours": 7.5},
            "document": {
                "title": "列表 <script>",
                "body": "按日期筛选\n\n备注 <b>正文</b>",
                "checks": ["列表仅含当天记录", "导出 <图表>"],
            },
            "review": {
                "parent": {"id": 42, "type": "用户情景", "title": "报表 & 导出"},
                "area": "团队甲",
                "iteration": "本周迭代",
            },
            "message": "",
            "raw": "只应保存的原始输入",
            "updated_at": "2026-12-25T09:32:15Z",
        }

    def test_branded_story_body_and_checks_escape_html_with_plain_alternative(self):
        mail = daily_mail.build_mail(self.entry, "小陈 <运维>")
        for part in ("text_body", "html_body"):
            for text in (
                "7.5 小时",
                "08:30–17:00",
                "用户情景",
                "验收条件",
                "列表仅含当天记录",
                "团队甲",
                "本周迭代",
                "2026-12-25 17:32:15",
                "#42",
            ):
                self.assertIn(text, mail[part])
            self.assertNotIn(self.entry["raw"], mail[part])
        for markup in ("<script>", "<b>正文</b>", "<图表>", "<运维>"):
            self.assertNotIn(markup, mail["html_body"])
            self.assertIn(markup, mail["text_body"])
        self.assertIn("报表 &amp; 导出", mail["html_body"])
        self.assertNotIn("需求 / REQUIREMENT", mail["html_body"])

    def test_unconfirmed_and_failed_delivery_have_actionable_receipts(self):
        for state, hint in (
            ("failed", "自动填报未完成"),
            ("uncertain", "核对结果"),
            ("close_failed", "仅重试关闭"),
        ):
            entry = {
                **self.entry,
                "state": state,
                "message": "连接失败 <img> 口令=秘密",
                "item_url": "javascript:alert(1)",
            }
            if state != "close_failed":
                entry.update(item_id=None)
            mail = daily_mail.build_mail(entry, "小陈")
            for part in ("html_body", "text_body"):
                self.assertIn(hint, mail[part])
                self.assertIn("连接失败", mail[part])
                self.assertNotIn("秘密", mail[part])
                self.assertNotIn("javascript:", mail[part])
                if state == "failed":
                    self.assertNotIn("按日期筛选", mail[part])
            self.assertNotIn("<img>", mail["html_body"])
            self.assertNotIn("发布系统", mail["html_body"])


class TemplateTests(unittest.TestCase):
    def test_auto_rejects_an_all_placeholder_report_before_writing(self):
        template = forms.default_template("研发", "任务")
        context = dict(
            day="2026-12-25", project="示例", name="小陈", role="研发", kind="任务"
        )
        with (
            patch.object(
                forms, "ai_json", return_value={"content": ["无", "无。", "暂无", "无"]}
            ),
            self.assertRaisesRegex(ValueError, "没有实质内容"),
        ):
            forms.render_report(template, context, automatic=True)

    def test_explicit_fallback_is_preserved_even_if_other_records_exist(self):
        template = forms.Template.model_validate(
            {
                **FIXED,
                "sections": [
                    {"name": "跟进", "source": "input", "text": "核对{项目}待办"}
                ],
            }
        )
        context = dict(
            day="2026-12-25",
            project="示例",
            name="小陈",
            role="运维",
            kind="任务",
            records="其他工作",
        )
        with patch.object(forms, "ai_json") as ai:
            doc = forms.render_report(template, context, automatic=True)
        ai.assert_not_called()
        self.assertEqual(doc["body"], "1、跟进：核对示例待办")

    def test_auto_story_without_records_separates_acceptance_and_filters_context(self):
        t = forms.Template.model_validate(
            {
                "title": "{项目} {摘要}",
                "style": "lines",
                "sections": [
                    {"name": "需求背景", "source": "records"},
                    {"name": "验收条件", "source": "records", "acceptance": True},
                ],
            }
        )
        context = dict(
            day="2026-12-25",
            project="示例",
            name="小陈",
            role="研发",
            kind="用户情景",
            records="",
        )
        with patch.object(
            forms,
            "ai_json",
            return_value={
                "summary": "筛选待办",
                "content": ["按日期查看待办", "可选择日期\n结果只含所选日期"],
            },
        ) as ai:
            preview = forms.render_report(t, context, preview=True)
            ai.assert_not_called()
            self.assertIn("AI 编写", preview["body"])
            doc = forms.render_report(
                t, context, automatic=True, parent_title="待办管理 口令=敏感信息"
            )
        self.assertNotIn("敏感信息", str(ai.call_args))
        self.assertEqual(ai.call_args.args[1]["验收栏目"], ["验收条件"])
        self.assertEqual(
            doc,
            {
                "title": "示例 筛选待办",
                "body": "按日期查看待办",
                "checks": ["可选择日期", "结果只含所选日期"],
            },
        )

    def test_dynamic_sections_and_fixed_fallback(self):
        t = forms.Template.model_validate(
            {
                **FIXED,
                "sections": [
                    {"name": "巡检", "source": "input"},
                    {"name": "变更", "source": "records", "text": "无发版计划"},
                    {"name": "其他", "source": "fixed", "text": "固定原文"},
                ],
            }
        )
        context = dict(
            day="2026-12-25",
            project="示例",
            name="小陈",
            role="运维",
            kind="任务",
            input="检查了磁盘",
        )
        with patch(
            "app.services.intake_brain.stream",
            return_value={
                "content": json.dumps(
                    {"summary": "磁盘检查", "content": ["检查磁盘空间。"]}
                )
            },
        ) as model:
            result = forms.render_report(t, context)
        self.assertIn("检查磁盘空间", result["body"])
        self.assertIn("无发版计划", result["body"])
        self.assertIn("固定原文", result["body"])
        self.assertEqual(model.call_count, 1)
        with self.assertRaisesRegex(ValueError, "缺少"):
            forms.render_report(t, dict(context, input=""))

    def test_empty_fixed_and_story_without_separate_criteria_rejected(self):
        with self.assertRaises(ValueError):
            forms.Template.model_validate(FIXED).validate_for("用户情景")
        with self.assertRaises(ValueError):
            forms.Template.model_validate(
                {**FIXED, "sections": [{"name": "测试", "source": "fixed"}]}
            ).validate_for("任务")


class DailyTfsTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.project = dict(
            tfs_collection_url="https://tfs.example",
            tfs_project="TEAM",
            name="测试",
            project_key="example",
        )
        self.t = DailyTfs(self.project, self.client)
        self.t.identity = Mock(return_value={"id": "me", "name": "myself"})
        self.t.parent = Mock(return_value={"id": 100, "title": "上级", "area": "TEAM"})
        self.t.ids = Mock(return_value=[])
        self.t.activities = Mock(return_value=["需求", "开发"])
        self.entry = dict(
            id=str(uuid4()),
            day="2026-12-25",
            options=dict(
                kind="任务", parent=100, activity="开发", hours=8, close_task=True
            ),
            document={"title": "标题", "body": "第一行\n<script>", "checks": []},
        )

    def test_date_iteration_and_two_step_write(self):
        self.t.read = Mock(
            return_value={
                "children": [
                    {
                        "name": "迭代 A",
                        "attributes": {
                            "startDate": "2026-12-20",
                            "finishDate": "2026-12-26",
                        },
                    }
                ]
            }
        )
        info, fields = self.t.inspect(self.entry)
        self.assertEqual(info["iteration"], "TEAM\\迭代 A")
        self.assertIn("&lt;script&gt;", fields["System.Description"])
        self.assertEqual(
            fields["Microsoft.VSTS.Scheduling.StartDate"], "2026-12-25T08:30:00+08:00"
        )
        self.assertEqual(fields[SCHEDULE + "FinishDate"], "2026-12-25T17:30:00+08:00")
        self.assertEqual(
            fields[SCHEDULE + "TargetDate"], fields[SCHEDULE + "FinishDate"]
        )
        self.assertEqual(info["period"], "08:30–17:30")
        self.assertNotIn("System.State", fields)
        self.client._request.side_effect = [
            {"id": 555},
            {"fields": {"System.State": "已关闭"}},
        ]
        r = self.t.close(self.t.submit(self.entry, info, fields), self.entry["options"])
        self.assertEqual(r["state"], "closed")
        post, close = self.client._request.call_args_list
        self.assertTrue(post.kwargs["json"][-1]["value"]["url"].endswith("/100"))
        self.assertEqual(close.args[0], "PATCH")
        self.assertIn("/555?", close.args[1])
        self.assertFalse(any(p.get("value") == 0 for p in close.kwargs["json"]))

    def test_partial_and_overnight_task_hours_including_close(self):
        self.t.task_iteration = Mock(return_value="TEAM\\本周")
        self.project["tfs_area_path"] = "TEAM\\不应使用"
        for hours, end in (
            (4, "25T13:30"),
            (6.25, "25T15:45"),
            (7.5, "25T17:00"),
            (24, "26T09:30"),
        ):
            with self.subTest(hours=hours):
                self.entry["options"]["hours"] = hours
                info, fields = self.t.inspect(self.entry)
                self.assertEqual(info["area"], "TEAM")
                self.assertEqual(
                    fields[SCHEDULE + "StartDate"], "2026-12-25T08:30:00+08:00"
                )
                for key in ("TargetDate", "FinishDate"):
                    self.assertEqual(
                        fields[SCHEDULE + key], "2026-12-" + end + ":00+08:00"
                    )
                for key in ("OriginalEstimate", "RemainingWork"):
                    self.assertEqual(fields[SCHEDULE + key], hours)
                self.client._request.return_value = {
                    "fields": {"System.State": "已关闭"}
                }
                receipt = self.t.close(
                    {"item_id": 555, "state": "created"}, self.entry["options"]
                )
                self.assertEqual(receipt["state"], "closed")
                ops = {
                    v["path"]: v for v in self.client._request.call_args.kwargs["json"]
                }
                self.assertEqual(
                    ops["/fields/" + SCHEDULE + "CompletedWork"]["value"], hours
                )
                self.assertEqual(
                    ops["/fields/" + SCHEDULE + "RemainingWork"]["op"], "remove"
                )
        self.assertIn("次日", info["period"])

    def test_manual_and_plan_use_story_parent_team_area_and_hours(self):
        self.entry["options"].update(kind="用户情景", hours=6.5, close_task=False)
        self.entry["document"]["checks"] = ["按钮可见"]
        parent = {
            "id": 100,
            "fields": {
                "System.WorkItemType": "用户情景",
                "System.TeamProject": "用户组",
                "System.AreaPath": "用户组\\区域",
                "System.State": "已评审",
                "System.Title": "【父级系统】清单",
                "Custom.product": "父级产品",
            },
        }
        self.client._request.return_value = parent
        tfs = DailyTfs({**self.project, "tfs_area_path": "TEAM\\不应使用"}, self.client)
        tfs.identity, tfs.ids = self.t.identity, self.t.ids
        tfs.mapping = Mock(
            return_value={"情景任务工时": "Custom.hours", "产品名称": "Custom.product"}
        )
        tfs.story_fields = Mock(
            return_value={
                "fields": {
                    "迭代路径": "用户组\\A",
                    "区域路径": "旧区域",
                    "产品名称": "其他产品",
                    "开始日期": "2026-12-25",
                    "目标日期": "2027-01-31",
                }
            }
        )
        for plan in (True, False):
            info, fields = tfs.inspect(self.entry, activating=plan)
            self.assertEqual(info["parent"]["type"], "用户情景")
            self.assertEqual(info["title"], "【父级系统】标题")
            self.assertEqual(info["period"], "08:30–16:00")
            self.assertEqual(fields["System.AreaPath"], "用户组\\区域")
            self.assertEqual(fields["Custom.hours"], 6.5)
            self.assertEqual(fields["Custom.product"], "父级产品")
            self.assertEqual(
                fields[SCHEDULE + "StartDate"], "2026-12-25T08:30:00+08:00"
            )
            self.assertEqual(
                fields[SCHEDULE + "TargetDate"], "2026-12-25T16:00:00+08:00"
            )
            self.assertEqual(
                fields[SCHEDULE + "FinishDate"], fields[SCHEDULE + "TargetDate"]
            )
            self.assertNotIn(SCHEDULE + "RemainingWork", fields)
        self.client._request.return_value = {"id": 555}
        tfs.submit(self.entry, info, fields)
        call = self.client._request.call_args
        self.assertNotIn("/TEAM/", call.args[1])
        self.assertTrue(call.kwargs["json"][-1]["value"]["url"].endswith("/100"))

    def test_new_reports_reject_wrong_or_closed_parent(self):
        tfs = DailyTfs(self.project, self.client)
        for kind, state in (("任务", "新建"), ("特性", "新建"), ("用户情景", "已关闭")):
            self.client._request.return_value = {
                "id": 100,
                "fields": {
                    "System.WorkItemType": kind,
                    "System.TeamProject": "TEAM",
                    "System.State": state,
                },
            }
            for child in ("任务", "用户情景"):
                with self.assertRaises(IntakeError):
                    tfs.lookup(child, "#100")

    def test_unconfirmed_post_is_not_replayed_and_no_fallback_identity(self):
        with self.assertRaises(IntakeError):
            DailyTfs(self.project, None)
        self.client._request.side_effect = TimeoutError()
        with self.assertRaises(UnconfirmedWrite):
            self.t.submit(self.entry, {"parent": {"id": 100}}, {})
        self.client._request.assert_called_once()

    def test_story_uses_feature_and_keeps_checks_out_of_description(self):
        self.t.parent.return_value["type"] = "特性"
        self.entry["options"].update(kind="用户情景", close_task=False)
        self.entry["document"]["checks"] = ["按钮可见"]
        self.t.story_fields = Mock(
            return_value={"fields": {"迭代路径": "TEAM\\A", "区域路径": "TEAM"}}
        )
        self.t.mapping = Mock(return_value={"情景任务工时": "Custom.hours"})
        info, fields = self.t.inspect(self.entry)
        self.assertNotIn("按钮可见", fields["System.Description"])
        self.assertIn("按钮可见", fields["Microsoft.VSTS.Common.AcceptanceCriteria"])
        self.assertEqual(info["title"], "【测试】标题")
        self.assertEqual(fields["Custom.hours"], 8)
        self.assertNotIn("Microsoft.VSTS.Common.Activity", fields)
        self.t.mapping.return_value = {}
        with self.assertRaisesRegex(IntakeError, "工时字段"):
            self.t.inspect(self.entry)
