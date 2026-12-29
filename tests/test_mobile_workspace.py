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

    def test_account_links_to_product_release_and_shows_the_installed_app_version(self):
        self.check('''
            with TestClient(app) as client:
                assert 'id="installed-app-version">' + app.version + '</strong>' in client.get("/mobile/").text
                for version in ("1.0-Beta.63", "1.0.63"):
                    page = client.get("/mobile/", headers={"User-Agent": f"Mozilla/5.0 AutoDevNative/{version}"})
                    assert f'id="installed-app-version">{version}</strong>' in page.text
                    assert f'name="autodev-version" content="{app.version}"' in page.text
                    assert "App 版本" in page.text and 'href="/official/#download"' in page.text
                official = client.get("/official/").text
                assert 'id="download"' in official
                from app import main
                import json
                manifest = json.loads((main.OFFICIAL_SITE / "oss.json").read_text("utf8"))
                catalog = main._official_catalog
                windows = catalog["windows_install"]["files"]["zip"]["url"]
                assert f'id="client-windows" href="{windows}" download' in official
                assert f'id="download-apk" href="./downloads/AutoDev-{app.version}-Android-debug.apk" download' in official
                assert 'id="open-web" href="/"' in official
                # The remaining bundles are distributed by the mirror, outside the landing page.
                for package in ("HarmonyOS-unsigned.hap", "iOS-Source.zip"):
                    filename = f"AutoDev-{app.version}-{package}"
                    assert manifest["files"]["downloads/" + filename] == catalog["packages"][filename]["sha256"]
        ''')

    def test_mobile_login_persists_and_authenticates_the_shared_workspaces(self):
        self.check('''
            from unittest.mock import patch
            from uuid import uuid4

            with TestClient(app) as mobile, TestClient(app) as desktop, TestClient(app) as legacy:
                for view in ("qa", "release", "intake"):
                    page = mobile.get("/mobile/", params={"view": view})
                    assert f'data-mobile-target="{view}"' in page.text
                    assert 'id="sendForm"' not in page.text
                    assert 'id="login-form"' in page.text and 'id="system-release-form"' not in page.text
                payload = {"username": "pm", "password": "mobile-fixture-pm"}
                signed_in = mobile.post("/api/mobile/login", json=payload)
                assert check(signed_in, 200)["expires_at"] is None
                assert "Max-Age=34560000" in signed_in.headers["set-cookie"]
                assert "HttpOnly" in signed_in.headers["set-cookie"]
                web_login = desktop.post("/api/auth/login", json=payload)
                assert check(web_login, 200)["expires_at"] and "Max-Age=43200" in web_login.headers["set-cookie"]
                check(legacy.post("/api/auth/login", json=payload), 200)
                upgraded = legacy.get("/api/mobile/session")
                assert upgraded.status_code == 200 and "Max-Age=34560000" in upgraded.headers["set-cookie"]
                with patch.object(db, "utc_now", return_value="2090-01-01T00:00:00+00:00"):
                    check(desktop.get("/api/mobile/session"), 401)
                    check(legacy.get("/api/mobile/session"), 200)
                    assert check(mobile.get("/api/mobile/session"), 200)["user"]["role"] == "pm"
                    qa = mobile.get("/mobile/?view=qa")
                    assert 'id="qa-form"' in qa.text and 'data-base-url="/mobile/?view=qa"' in qa.text
                    assert 'id="qa-imagegen"' in qa.text and 'id="qa-file-input"' in qa.text
                    release = mobile.get("/mobile/?view=release")
                    assert 'id="system-release-form"' in release.text and 'id="system-release-history"' in release.text
                    assert qa.headers["cache-control"] == release.headers["cache-control"] == "no-store"
                    intake = mobile.get("/mobile/?view=intake")
                    home = mobile.get("/mobile/").text
                    assert 'id="entry-intake" href="/mobile/?view=intake"' in home
                    assert home.count('id="tab-') == 3
                    for tab in ("home", "board", "account"):
                        assert f'id="tab-{tab}" href="/mobile/#{tab}"' in home
                    for screen in [qa, release, intake]:
                        assert 'class="app-tabbar"' not in screen.text
                        assert 'data-workspace-back' in screen.text
                        assert '/requirements?mobile' not in screen.text
                    assert 'id="sendForm"' in intake.text and 'id="create"' in intake.text
                    assert 'id="personal-pat"' in intake.text and 'id="profile-menu"' not in intake.text
                    assert 'href="/mobile/" aria-label="返回工作台"' in intake.text
                    assert 'id="entry-develop" href="#submit"' in home
                    assert intake.headers["cache-control"] == "no-store"
                    assert "frame-ancestors 'none'" in intake.headers["content-security-policy"]
                    assert "'nonce-" in intake.headers["content-security-policy"]
                    assert "Max-Age" in intake.headers["set-cookie"]
                    draft = "12345678-1234-1234-1234-123456789abc"
                    legacy_story = mobile.get(f"/requirements?mobile=1&draft={draft}", follow_redirects=False)
                    assert legacy_story.headers["location"] == f"/mobile/?view=intake&draft={draft}"
                    check(mobile.get("/api/stories"), 200)
                    conversation = str(uuid4())
                    qa_api = "/api/project-qa/conversations"
                    check(mobile.post(qa_api, json={"id": conversation}), 201)
                    check(mobile.get(f"{qa_api}/{conversation}"), 200)
                    check(mobile.get("/api/system-releases"), 200)
                    token = mobile.cookies.get("autodev_session")
                    check(mobile.post("/api/auth/logout"), 200)
                    mobile.cookies.set("autodev_session", token)
                    for path in ("/api/mobile/session", qa_api, "/api/system-releases", "/api/stories"):
                        check(mobile.get(path), 401)
                previous = db.row("SELECT * FROM users WHERE username='pm'")
                with TestClient(app) as admin:
                    check(admin.post("/api/auth/login", json={
                        "username": "admin", "password": "mobile-fixture-admin",
                    }), 200)
                    check(admin.put(f"/api/users/{previous['id']}", json={
                        "username": "pm", "display_name": previous["display_name"],
                        "email": previous["email"], "role": "pm", "active": True,
                        "password": "mobile-fixture-reset",
                    }), 200)
                check(legacy.get("/api/mobile/session"), 401)
                try:
                    db.create_session(previous["id"], persistent=True, authenticated_hash=previous["password_hash"])
                except PermissionError:
                    pass
                else:
                    raise AssertionError("An old password created a session after reset")
        ''')

    def test_mobile_requests_require_a_session(self):
        self.check('''
            with TestClient(app) as client:
                landing = client.get("/mobile/")
                assert landing.status_code == 200 and "登录" in landing.text
                assert "frame-ancestors 'none'" in landing.headers["Content-Security-Policy"]
                for path in (
                    "session", "submission-options", "projects", "tasks",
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
                guide = check(pm.get("/api/mobile/projects"), 200)["projects"]
                assert guide and all(set(p) == {"name","project_key","routing_title_keywords","delivery_mode"} for p in guide)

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

    def test_role_catalog_and_mobile_modules(self):
        self.check('''
            with TestClient(app) as admin, TestClient(app) as pm:
                for client, name in [(pm, "pm"), (admin, "admin")]:
                    check(client.post("/api/mobile/login", json={"username": name,
                          "password": "mobile-fixture-" + name}), 200)
                    home = client.get("/mobile/").text
                    assert ('id="entry-users"' in home) == (name == "admin")
                    assert ('id="entry-review"' in home) == (name == "admin")
                    assert ('id="entry-people"' in home) == (name == "admin")
                    assert f'/static/mobile-v2/{name}.webp' in home
                    assert 'id="entry-history"' in home and 'id="entry-studio"' in home
                    for view in ("task","workshop","projects","experiences","models","users","analytics"):
                        page = client.get("/mobile/?view=" + view, follow_redirects=False)
                        if name == "pm" and view not in ("task", "workshop"):
                            assert page.status_code == 303 and page.headers["location"] == "/mobile/#home"
                        else:
                            assert page.status_code == 200 and f'data-phone-view="{view}"' in page.text
                            assert page.headers["cache-control"] == "no-store"
                            assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
                            assert "/static/mobile-modules.js" in page.text
                            assert page.text.index("/static/workshop-ui.css") < page.text.index("/static/mobile-modules.css")
                    assert "/static/mobile-modules.css" not in client.get("/").text
                for path in ("/api/users","/api/admin/model-settings","/api/admin/project-experiences","/api/admin/analytics"):
                    check(pm.get(path), 403)
        ''')

    def test_mobile_inbox_is_scoped_independently_of_recent_history(self):
        self.check('''
            from app.services import project_learning
            with TestClient(app) as admin, TestClient(app) as pm:
                for client, name in [(pm, "pm"), (admin, "admin")]:
                    check(client.post("/api/mobile/login", json={"username": name,
                          "password": "mobile-fixture-" + name}), 200)
                user = check(pm.get("/api/mobile/session"), 200)["user"]
                project = db.row("SELECT * FROM projects WHERE enabled=1 LIMIT 1")
                def task(client, n, status):
                    identifier = check(client.post("/api/mobile/tasks",json={
                        "work_item_id": n, "project_id": project["id"]}),201)["id"]
                    db.update_request(identifier,status=status,title=f"工作项 {n}")
                    return identifier
                pending = task(pm,1001,'waiting_input')
                blocked = task(pm,1002,'waiting_approval')
                assigned = task(admin,1003,'delivered')
                own = task(pm,1004,'delivered')
                private = task(admin,1005,'delivered')
                check(admin.put(f"/api/requests/{assigned}/acceptance/assignee",json={"user_id":user["id"]}),200)
                for n in range(40):
                    identifier = db.create_delivery_request(project,user["id"],2000+n,project["delivery_mode"],[],[])
                    db.update_request(identifier,status="cancelled")
                def inbox(client):
                    return {item["id"]:item["action"] for item in check(client.get('/api/mobile/tasks'),200)["inbox"]}
                assert own not in {t["id"] for t in check(pm.get("/api/mobile/tasks"),200)["tasks"]}
                assert inbox(pm) == {pending:"supplement",assigned:"accept",own:"accept"}
                assert inbox(admin) == {blocked:"approve"}
                assert not check(pm.get('/api/requests/'+assigned),200)['request']['can_manage_request']
                check(pm.get('/api/requests/'+private),403)
                check(pm.post('/api/requests/'+blocked+'/continue',json={"prompt":"test"}),403)
                for identifier,verdict in [(own,"passed"),(assigned,"failed")]:
                    project_learning.get_acceptance(identifier)
                    project_learning.submit_feedback(identifier,user,[],overall_status=verdict,
                        idempotency_key='mobile-test-'+identifier,expected_latest_feedback_id=0)
                assert inbox(pm) == {pending:"supplement",assigned:"repair"}
                ledger = check(pm.get('/api/delivery-records?compact=1&status=delivered'),200)
                assert {t['id'] for t in ledger['items']} == {own,assigned}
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
