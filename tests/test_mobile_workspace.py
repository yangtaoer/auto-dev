from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class MobileWorkspaceTests(unittest.TestCase):
    def check(self, scenario: str) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = dict(
                os.environ, AUTODEV_DATA_DIR=directory, AUTODEV_WORKER_ENABLED="0",
                AUTODEV_ENV="development", AUTODEV_SECURE_COOKIES="0", AUTODEV_REDIS_URL="",
                AUTODEV_ALLOWED_HOSTS="testserver", AUTODEV_SEED_DEMO="1", PYTHONIOENCODING="utf-8",
                BOOTSTRAP_ADMIN_PASSWORD="mobile-fixture-admin", BOOTSTRAP_PM_PASSWORD="mobile-fixture-pm",
            )
            script = '''
from fastapi.testclient import TestClient
from app.main import app
from app import db

def check(response, status):
    assert response.status_code == status, response.text
    return response.json()
''' + textwrap.dedent(scenario)
            process = subprocess.run(
                [sys.executable, "-c", script], cwd=ROOT, env=env,
                capture_output=True, text=True, encoding="utf-8", timeout=35,
            )
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)

    def test_mobile_requests_require_a_session(self):
        self.check('''
            with TestClient(app) as client:
                landing = client.get("/mobile/")
                assert landing.status_code == 200 and "登录" in landing.text
                assert "frame-ancestors 'none'" in landing.headers["Content-Security-Policy"]
                for path in (
                    "session", "submission-options", "tasks",
                    "tasks/request/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    "tasks/intake/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                ):
                    anonymous = client.get("/api/mobile/" + path)
                    check(anonymous, 401)
                    assert anonymous.headers["Cache-Control"] == "no-store"
                check(client.post("/api/mobile/tasks", json={"work_item_id": 1972461}), 401)
                assert not db.rows("SELECT id FROM request_intakes")
        ''')

    def test_project_manager_can_submit_and_only_sees_authorized_tasks(self):
        self.check('''
            with TestClient(app) as admin, TestClient(app) as pm:
                check(admin.post("/api/mobile/login", json={
                    "username": "admin", "password": "mobile-fixture-admin",
                }), 200)
                login = pm.post("/api/mobile/login", json={
                    "username": "pm", "password": "mobile-fixture-pm",
                })
                assert check(login, 200)["user"]["role"] == "pm"
                assert "HttpOnly" in login.headers["set-cookie"]
                assert check(pm.get("/api/mobile/session"), 200)["user"]["username"] == "pm"
                check(pm.get("/api/users"), 403)

                options = check(pm.get("/api/mobile/submission-options"), 200)
                assert any(recipient["selected"] for recipient in options["recipients"])
                project = options["projects"][0]["id"]
                my_intake = check(pm.post("/api/mobile/tasks", json={"work_item_id": 1972451}), 201)
                my_request = check(pm.post("/api/mobile/tasks", json={
                    "work_item_id": 1972452, "project_id": project, "task_type": "analysis",
                }), 201)
                other_intake = check(admin.post("/api/mobile/tasks", json={"work_item_id": 1972453}), 201)
                other_request = check(admin.post("/api/mobile/tasks", json={
                    "work_item_id": 1972454, "project_id": project,
                }), 201)
                my_ids = {my_intake["id"], my_request["id"]}
                all_ids = my_ids | {other_intake["id"], other_request["id"]}
                assert {task["id"] for task in check(pm.get("/api/mobile/tasks"), 200)["tasks"]} == my_ids
                assert {task["id"] for task in check(admin.get("/api/mobile/tasks"), 200)["tasks"]} == all_ids
                for kind, own, other in (
                    ("intake", my_intake, other_intake),
                    ("request", my_request, other_request),
                ):
                    assert check(pm.get(f"/api/mobile/tasks/{kind}/" + own["id"]), 200)["task"]["id"] == own["id"]
                    check(pm.get(f"/api/mobile/tasks/{kind}/" + other["id"]), 403)
                    check(admin.get(f"/api/mobile/tasks/{kind}/" + own["id"]), 200)
                check(pm.get("/api/mobile/session"), 200)
                check(pm.post("/api/auth/logout"), 200)
                check(pm.get("/api/mobile/tasks"), 401)
        ''')

    def test_admin_routes_automatic_and_explicit_tasks_with_shared_status(self):
        self.check('''
            with TestClient(app) as client:
                login = client.post("/api/mobile/login", json={
                    "username": "admin", "password": "mobile-fixture-admin",
                })
                assert check(login, 200)["user"]["role"] == "admin"
                assert "HttpOnly" in login.headers["set-cookie"]
                options = check(client.get("/api/mobile/submission-options"), 200)
                project = options["projects"][0]
                payload = {"work_item_id": 1972461, "delivery_options": ["auto_release"]}
                automatic = check(client.post("/api/mobile/tasks", json=payload), 201)
                assert automatic["routing"] and automatic["status"] == "waiting_runner"
                check(client.post("/api/mobile/tasks", json=payload), 409)
                intake_path = "/api/mobile/tasks/intake/" + automatic["id"]
                intake = check(client.get(intake_path), 200)["task"]
                assert intake["work_item_id"] == 1972461 and intake["status"] == "waiting_runner"
                assert "离线" in intake["activity"]

                explicit = check(client.post("/api/mobile/tasks", json={
                    "work_item_id": 1972462, "project_id": project["id"], "task_type": "analysis",
                }), 201)
                db.update_request(explicit["id"], status="delivered", result_summary="分析已同步")
                board = check(client.get("/api/mobile/tasks"), 200)
                assert {task["id"] for task in board["tasks"]} == {automatic["id"], explicit["id"]}
                request_path = "/api/mobile/tasks/request/" + explicit["id"]
                task = check(client.get(request_path), 200)["task"]
                assert (task["status_label"], task["result"]) == ("分析完成", "分析已同步")
                assert task["steps"] and "repository_states" not in task
                check(client.post("/api/auth/logout"), 200)
                check(client.get(request_path), 401)
        ''')
