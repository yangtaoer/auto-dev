"""Role menu policies compose with individual restrictions and survive login."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def scenario():
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from app import main, db

    def check(res, status=200):
        assert res.status_code == status, (
            res.request.url,
            res.status_code,
            "login" if res.request.url.path.endswith("/login") else res.text[:205],
        )
        return res.json()

    def login(client, name, path="/api/auth/login", password=None):
        return check(
            client.post(
                path,
                json={
                    **({"remember": True} if path == "/api/desktop/login" else {}),
                    "username": name,
                    "password": password
                    or os.environ[f"BOOTSTRAP_{name.upper()}_PASSWORD"],
                },
            )
        )

    def describe(client, role):
        return check(client.get(f"/api/admin/roles/{role}/menus"))

    def update(client, role, keys, revision, status=200):
        return check(
            client.put(
                f"/api/admin/roles/{role}/menus",
                json={"disabled": keys, "revision": revision},
            ),
            status,
        )

    def person(client, uid, keys, revision, status=200):
        return check(
            client.put(
                f"/api/users/{uid}/permissions",
                json={"disabled": keys, "revision": revision},
            ),
            status,
        )

    with (
        TestClient(main.app) as root,
        TestClient(main.app) as pm,
        TestClient(main.app) as phone,
        TestClient(main.app) as pc,
        TestClient(main.app) as fresh,
    ):
        check(pm.get("/api/admin/roles/pm/menus"), 401)
        admin = login(root, "admin")["user"]
        manager = login(pm, "pm")["user"]
        login(phone, "pm", "/api/mobile/login")
        login(pc, "pm", "/api/desktop/login")
        assert admin["can_manage_role_menus"] and not manager["can_manage_role_menus"]
        assert all(i["enabled"] for i in describe(root, "pm")["items"])
        assert {i["key"] for i in describe(root, "admin")["items"] if i["locked"]} == {
            "users"
        }
        check(pm.get("/api/admin/roles/pm/menus"), 403)
        update(pm, "admin", ["dashboard"], 0, 403)
        check(root.get("/api/admin/roles/missing/menus"), 404)
        for invalid in [
            ["users"],
            ["models"],
            ["daily", "daily"],
            ["nonexistent"],
            ["skill-share"],
        ]:
            update(root, "pm", invalid, 0, 422)
        update(root, "admin", ["users"], 0, 422)
        assert not db.row("SELECT * FROM role_menus")
        uid = manager["id"]
        person(root, uid, ["requests", "skill-share"], 0)
        with db.transaction() as c:
            c.execute(
                "INSERT INTO daily_profiles(owner_id,config,templates,enabled,approval,revision,updated_at) VALUES(?,'{}','{}',1,'{}',1,?)",
                (uid, db.utc_now()),
            )
        hidden = [
            "requirements",
            "project-qa",
            "skills",
            "daily",
            "workshop",
            "dashboard",
            "submit",
        ]
        v = update(root, "pm", hidden, 0)
        assert v["count"] >= 1 and v["revision"] == 1
        assert update(root, "pm", hidden, 1)["revision"] == 1
        update(root, "pm", [], 0, 409)
        person(root, uid, [], 1, 409)
        assert (
            db.row("SELECT enabled FROM daily_profiles WHERE owner_id=?", (uid,))[
                "enabled"
            ]
            == 0
        )
        for c in (pm, phone, pc):
            u = check(c.get("/api/me"))["user"]
            assert u["permission_revision"] == 2
            assert not any(
                u["permissions"][k]
                for k in hidden + ["requests", "design", "skill-share"]
            )
            for url in (
                "/api/dashboard",
                "/api/daily",
                "/api/shared-skills",
                "/api/stories",
                "/api/project-qa/conversations",
                "/api/workshop",
                "/api/mobile/submission-options",
            ):
                check(c.get(url), 403)
        assert not check(pc.get("/api/desktop/pulse"))["permissions"]["skills"]
        assert not check(phone.get("/api/mobile/session"))["user"]["permissions"][
            "daily"
        ]
        assert (
            phone.get("/mobile/?view=daily", follow_redirects=False).status_code == 303
        )
        assert pm.get("/requirements").status_code == 403
        assert (
            'data-view="skills"'
            not in pm.get("/").text.split('aria-label="工作台">')[1].split("</nav>")[0]
        )
        assert check(root.get("/api/me"))["user"]["permissions"]["daily"]
        policy = check(root.get(f"/api/users/{uid}/permissions"))
        assert {i["key"] for i in policy["items"] if i["inherited"]} >= {
            "skills",
            "skill-share",
            "design",
            "daily",
        }
        # A legacy editor resubmitting locked checkboxes must not turn them
        # into individual denials that remain after the role is restored.
        person(root, uid, hidden + ["requests"], 2)
        assert set(
            db.json_value(
                db.row("SELECT disabled_features FROM users WHERE id=?", (uid,))[
                    "disabled_features"
                ],
                [],
            )
        ) == {"requests", "skill-share"}
        password = uuid4().hex
        payload = dict(
            username="later",
            display_name="Later",
            role="pm",
            emails=["later@example.invalid"],
            active=True,
        )
        created = check(
            root.post("/api/users", json={**payload, "password": password})
        )["user"]
        assert not created["permissions"]["daily"]
        assert not login(fresh, "later", password=password)["user"]["permissions"][
            "skills"
        ]
        u = check(
            root.put(f"/api/users/{created['id']}", json={**payload, "role": "admin"})
        )["user"]
        assert u["permissions"]["daily"] and u["permissions"]["skills"]
        check(fresh.get("/api/daily"))
        update(root, "pm", [], 1)
        flags = check(pm.get("/api/me"))["user"]["permissions"]
        assert (
            flags["daily"]
            and flags["skills"]
            and not flags["skill-share"]
            and not flags["requests"]
        )
        assert (
            db.row("SELECT enabled FROM daily_profiles WHERE owner_id=?", (uid,))[
                "enabled"
            ]
            == 0
        )
        update(root, "admin", ["models", "analytics", "requirements"], 0)
        check(root.get("/api/admin/analytics"), 403)
        check(root.get("/api/stories/review"), 403)
        check(root.get("/api/users"))
        update(root, "admin", [], 1)
        check(root.get("/api/admin/analytics"))
        person(root, created["id"], ["models"], u["permission_revision"] + 2)
        check(fresh.get("/api/admin/roles/pm/menus"), 403)
        update(fresh, "pm", ["skills"], 2, 403)
        assert (
            db.row("SELECT count(*) n FROM audit_logs WHERE action='role.menus'")["n"]
            == 4
        )


class MenuPolicyTest(unittest.TestCase):
    def test_role_policy_through_admin_web_mobile_and_desktop_apis(self):
        from uuid import uuid4

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            env = dict(
                os.environ,
                AUTODEV_DATA_DIR=directory,
                AUTODEV_ENV_FILE=directory + "/none",
                AUTODEV_SEED_DEMO="1",
                AUTODEV_ENV="development",
                AUTODEV_SECURE_COOKIES="0",
                AUTODEV_WORKER_ENABLED="0",
                AUTODEV_REDIS_URL="",
                AUTODEV_ALLOWED_HOSTS="testserver",
                BOOTSTRAP_ADMIN_PASSWORD=uuid4().hex,
                BOOTSTRAP_PM_PASSWORD=uuid4().hex,
                SMTP_HOST="",
                PYTHONIOENCODING="utf8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import runpy;runpy.run_path('tests/test_role_menus.py')['scenario']()",
                ],
                cwd=Path(__file__).resolve().parents[1],
                env=env,
                capture_output=True,
                encoding="utf8",
                timeout=90,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
