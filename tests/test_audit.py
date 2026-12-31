"""End-to-end audit coverage against an isolated, migrated SQLite database."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4


def scenario():
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient
    from app import main, db

    db.init_db()
    admin, pm, anon = (TestClient(main.app) for _ in range(3))
    url = "/api/admin/audit"
    secret = uuid4().hex

    def get(path="", **params):
        response = admin.get(url + path, params=params)
        assert response.status_code == 200, response.status_code
        assert "no-store" in response.headers["cache-control"]
        assert secret not in response.text
        return response.json()

    def login(client, name, route="/api/auth/login"):
        r = client.post(
            route,
            json=dict(
                username=name,
                password=os.environ["BOOTSTRAP_" + name.upper() + "_PASSWORD"],
                remember=False,
            ),
        )
        assert r.status_code == 200
        return r.json()["user"]

    assert anon.get(url).status_code == 401
    root = login(admin, "admin", "/api/desktop/login")
    owner = login(pm, "pm", "/api/mobile/login")
    uid = owner["id"]
    assert root["permissions"]["audit"] and not owner["permissions"]["audit"]
    assert 'data-view="audit"' in admin.get("/").text
    assert 'id="view-audit"' not in pm.get("/").text
    assert pm.get("/mobile/?view=audit", follow_redirects=False).status_code == 303
    assert pm.get(url).status_code == pm.get(url + "/1").status_code == 403
    assert pm.post(url + "/review", json={"ids": [1]}).status_code == 403
    assert (
        anon.post(
            "/api/auth/login", json=dict(username="pm", password=secret)
        ).status_code
        == 401
    )
    assert (
        anon.post(
            "/api/auth/login", json=dict(username=secret, password=secret)
        ).status_code
        == 401
    )
    assert (
        pm.get("/api/delivery-records", params={"keyword": secret}).status_code == 200
    )
    assert pm.post("/api/requests", json={"password": secret}).status_code == 422
    assert pm.get("/api/artifacts/12345?preview=true").status_code == 404
    assert pm.get("/api/artifacts/12345").status_code == 404
    assert (
        pm.post(
            "/api/me/workspace-event", json={"view": "requests", "operation": "search"}
        ).status_code
        == 200
    )
    assert (
        pm.post(
            "/api/me/workspace-event", json={"view": "audit", "operation": "search"}
        ).status_code
        == 403
    )
    with db.transaction() as c:
        c.execute(
            """INSERT INTO daily_profiles(owner_id,config,templates,enabled,approval,revision,updated_at)
          VALUES(?,'{}','{}',1,'{}',1,?)""",
            (uid, db.utc_now()),
        )
        old = c.execute(
            """INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at)
                       VALUES(?,'user.update','user',?,?,?)""",
            (uid, str(uid), json.dumps({"token": secret}), db.utc_now()),
        ).lastrowid
    db.init_db()
    assert get("/" + str(old))["item"]["result"] == "recorded"
    permissions = f"/api/users/{uid}/permissions"
    assert (
        admin.put(permissions, json=dict(disabled=["daily"], revision=0)).status_code
        == 200
    )
    assert pm.get("/api/daily").status_code == 403
    assert admin.put(permissions, json=dict(disabled=[], revision=1)).status_code == 200
    assert admin.put(permissions, json=dict(disabled=[], revision=1)).status_code == 409
    items = get(target_type="user", target_id=uid)["items"]
    changes = [e for e in items if e["action"] == "user.permissions"]
    assert len(changes) == 2 and changes[1]["changes"] == [
        dict(label="每日填报", before="允许使用", after="禁止使用")
    ]
    assert "仍处于暂停状态" in changes[0]["effect"]
    assert any(
        e["actor_id"] is None and e["action"] == "daily.auto_paused" for e in items
    )
    assert any(
        e["actor_id"] == uid and e["result"] == "denied" and e["module"] == "每日填报"
        for e in items
    )
    assert any(e["actor_id"] is None and e["focus"] == "登录失败" for e in items)
    assert (
        db.row("SELECT enabled FROM daily_profiles WHERE owner_id=?", (uid,))["enabled"]
        == 0
    )
    ids = [e["id"] for e in changes]
    assert not any(e["reviewed"] for e in changes)
    assert admin.post(url + "/review", json={"ids": ids}).status_code == 200
    assert all(get("/" + str(i))["item"]["reviewed"] for i in ids)
    assert not set(ids).intersection(
        e["id"] for e in get(mode="focus", unread=True)["items"]
    )
    assert admin.post(url + "/review", json={"ids": [99999999]}).status_code == 404
    assert admin.get(url, params={"day": "wrong"}).status_code == 422
    assert admin.get(url, params={"target_type": "user"}).status_code == 422
    assert get(client="桌面端")["total"] and get(client="移动端")["total"]
    first = get(actor_id=uid, limit=3)
    second = get(actor_id=uid, before=first["next"], limit=3)
    assert len({e["id"] for e in first["items"] + second["items"]}) == 6
    assert sum(first["histogram"]) == first["total"] == sum(first["quarters"])
    assert all(e["actor_id"] == uid for e in first["items"] + second["items"])
    assert any(e["code"] == 422 for e in get(kind="failed")["items"])
    assert get(q="搜索交付记录")["total"] >= 1
    assert any(e["title"] == "预览交付物" for e in get(q="12345")["items"])
    assert any(e["title"] == "下载交付物" for e in get(q="12345")["items"])
    assert get(kind="sync")["total"] >= 1
    assert secret not in str(db.rows("SELECT * FROM audit_evidence"))
    assert secret not in str(db.rows("SELECT * FROM audit_logs WHERE id<>?", (old,)))
    with ThreadPoolExecutor(4) as pool:
        tasks = [
            pool.submit(client.get, "/api/artifacts/" + str(n))
            for n, client in enumerate([admin, pm] * 3, 10000)
        ]
        assert all(f.result().status_code == 404 for f in tasks)
    for n in range(10000, 10006):
        assert get(target_type="artifact", target_id=str(n))["items"][0][
            "actor_id"
        ] == (uid if n % 2 else root["id"])
    assert pm.post("/api/auth/logout").status_code == 200
    assert get(actor_id=uid)["items"][0]["action"] == "auth.logout"
    with db.transaction() as c:
        c.execute(
            "UPDATE users SET disabled_features=? WHERE id=?", ('["audit"]', root["id"])
        )
    assert admin.get(url).status_code == 403
    assert 'id="view-audit"' not in admin.get("/").text


class AuditTests(unittest.TestCase):
    def test_permissions_timelines_privacy_and_concurrency(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            env = dict(
                os.environ,
                AUTODEV_DATA_DIR=d,
                AUTODEV_ENV_FILE=d + "/none",
                AUTODEV_SEED_DEMO="1",
                AUTODEV_ENV="development",
                AUTODEV_SECURE_COOKIES="0",
                AUTODEV_WORKER_ENABLED="0",
                AUTODEV_REDIS_URL="",
                AUTODEV_ALLOWED_HOSTS="testserver",
                BOOTSTRAP_ADMIN_PASSWORD=uuid4().hex,
                BOOTSTRAP_PM_PASSWORD=uuid4().hex,
                SMTP_HOST="",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import runpy;runpy.run_path('tests/test_audit.py')['scenario']()",
                ],
                cwd=Path(__file__).resolve().parents[1],
                env=env,
                capture_output=True,
                timeout=100,
            )
            self.assertEqual(
                result.returncode, 0, result.stderr.decode("utf8", "replace")[-1500:]
            )
