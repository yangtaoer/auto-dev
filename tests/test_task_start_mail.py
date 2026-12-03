from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.services import task_start_mail
from app.services.delivery import Mailer


class TaskStartMailTests(unittest.TestCase):
    def setUp(self) -> None:
        config = replace(
            db.settings, data_dir=Path(self.enterContext(TemporaryDirectory())),
            environment="development", seed_demo=True, worker_enabled=False,
            bootstrap_admin_password="admin123", bootstrap_pm_password="pm123456",
            runner_token="task-start-runner-token", public_base_url="https://console.example.test",
            smtp_host="", task_admin_email="owner@example.test; OWNER@example.test",
        )
        self.enterContext(patch.object(db, "settings", config))
        self.enterContext(patch("app.main.settings", config))
        self.enterContext(patch("app.services.delivery.settings", config))
        self.config = config
        self.client = self.enterContext(TestClient(app))
        self._login("pm", "pm123456")
        self.project = db.row("SELECT * FROM projects WHERE project_key='demo-sichuan'")

    def _login(self, username: str, password: str) -> None:
        result = self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(result.status_code, 200, result.text)

    def _submit(self, work_item: int, *, project=True, task_type="development") -> str:
        payload = {"work_item_id": work_item, "task_type": task_type}
        if project:
            payload["project_id"] = self.project["id"]
        result = self.client.post("/api/requests", json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()["id"]

    def _state(self, target_id: str) -> dict:
        return db.row("SELECT * FROM task_start_emails WHERE target_id=?", (target_id,))

    def test_development_launch_sends_one_branded_email_to_admin(self) -> None:
        identifier = self._submit(980201)
        analysis = self._submit(980202, task_type="analysis")
        self._submit(980203, project=False, task_type="analysis")
        self.assertIsNone(self._state(analysis))
        duplicate = self.client.post("/api/requests", json={"work_item_id": 980201, "project_id": self.project["id"]})
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(len(db.rows("SELECT target_id FROM task_start_emails")), 1)
        db.update_request(identifier, title="需求 <试验>\n校验")
        smtp_config = replace(self.config, smtp_host="smtp.example.test", smtp_port=2525, smtp_protocol="smtp",
                              smtp_starttls=False, smtp_username="")
        with patch("app.services.delivery.settings", smtp_config), patch("app.services.delivery.smtplib.SMTP") as smtp:
            transport = smtp.return_value.__enter__.return_value
            transport.send_message.return_value = {}
            mailer = Mailer()
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda _: task_start_mail.send_next(mailer, mailer.admin_copy_recipients([])), range(2)))
        transport.send_message.assert_called_once()
        message = transport.send_message.call_args.args[0]
        self.assertEqual(str(message["To"]), "owner@example.test")
        self.assertIsNone(message["Cc"])
        self.assertEqual(str(message["Subject"]), "【AutoDev · 研发已发起】TFS #980201｜需求 <试验> 校验")
        mail_html = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn('data-mail-theme="mint-editorial"', mail_html)
        self.assertIn("需求 &lt;试验&gt; 校验", mail_html)
        self.assertIn("项目经理", mail_html)
        self.assertIn("UTC+8", mail_html)
        self.assertIn(f"https://console.example.test/?request={identifier}", mail_html)
        self.assertFalse(any(part.get_content_disposition() == "attachment" for part in message.walk()))
        self.assertTrue(any(part["Content-ID"] == "<autodev-brand-mark>" for part in message.walk()))
        self.assertEqual(self._state(identifier)["status"], "sent")
        self.assertIsNone(db.request_detail(identifier)["email_sent_at"])

    def test_auto_routing_notifies_before_runner_and_only_once_for_joint_children(self) -> None:
        intake_id = self._submit(980204, project=False)
        self.assertEqual(self._state(intake_id)["target_kind"], "intake")
        self.assertEqual(db.request_intake_detail(intake_id)["status"], "queued")
        mailer = Mailer()
        with patch.object(mailer, "send") as sender:
            self.assertTrue(task_start_mail.send_next(mailer, mailer.admin_copy_recipients([])))
        sender.assert_called_once()
        self.assertIn(f"?intake={intake_id}", sender.call_args.kwargs["html_body"])
        redirect = TestClient(app).get(f"/?intake={intake_id}", follow_redirects=False)
        self.assertEqual(redirect.headers["location"], f"/login?intake={intake_id}")

        second_project = {key: value for key, value in self.project.items() if key != "id"}
        second_project.update(project_key="demo-partner", name="联合测试项目")
        with db.transaction() as conn:
            conn.execute(f"INSERT INTO projects({','.join(second_project)}) VALUES({','.join('?' for _ in second_project)})",
                         tuple(second_project.values()))
        headers = {"Authorization": "Bearer task-start-runner-token"}
        runner_id = self.project["runner_id"]
        claimed = self.client.post("/api/runner/intakes/claim", json={"runner_id": runner_id}, headers=headers)
        self.assertEqual(claimed.json()["intake"]["id"], intake_id)
        route = {"runner_id": runner_id, "project_keys": ["demo-sichuan", "demo-partner"]}
        path = f"/api/runner/intakes/{intake_id}/route"
        routed = self.client.post(path, json=route, headers=headers)
        self.assertEqual(routed.status_code, 200, routed.text)
        self.assertEqual(len(routed.json()["request_ids"]), 2)
        repeated = self.client.post(path, json=route, headers=headers)
        self.assertEqual(repeated.json()["request_ids"], routed.json()["request_ids"])
        self.assertEqual(db.rows("SELECT target_id,status FROM task_start_emails"), [{"target_id": intake_id, "status": "sent"}])

    def test_manual_retry_records_the_user_who_started_it(self) -> None:
        pm = db.row("SELECT id FROM users WHERE username='pm'")
        original = db.create_delivery_request(self.project, pm["id"], 980205, self.project["delivery_mode"], [])
        db.update_request(original, status="failed")
        self._login("admin", "admin123")
        response = self.client.post(f"/api/requests/{original}/retry")
        self.assertEqual(response.status_code, 200, response.text)
        new_id = response.json()["id"]
        admin = db.row("SELECT id FROM users WHERE username='admin'")
        self.assertEqual(self._state(new_id)["actor_id"], admin["id"])
        self.assertEqual(db.request_detail(new_id)["requester_id"], pm["id"])

    def test_retry_uses_definite_connection_failure_and_respects_an_unknown_outcome(self) -> None:
        identifier = self._submit(980206)
        mailer = Mailer()
        recipients = mailer.admin_copy_recipients([])
        with patch.object(mailer, "send", side_effect=[ConnectionRefusedError(), TimeoutError()]) as sender:
            self.assertTrue(task_start_mail.send_next(mailer, recipients))
            self.assertEqual(self._state(identifier)["status"], "queued")
            self.assertFalse(task_start_mail.send_next(mailer, recipients))
            with db.transaction() as conn:
                conn.execute("UPDATE task_start_emails SET next_attempt_at=created_at WHERE target_id=?", (identifier,))
            self.assertTrue(task_start_mail.send_next(mailer, recipients))
            self.assertEqual(self._state(identifier)["status"], "uncertain")
            self.assertFalse(task_start_mail.send_next(mailer, recipients))
        self.assertEqual(sender.call_count, 2)
        self.assertEqual(db.request_detail(identifier)["status"], "queued")
