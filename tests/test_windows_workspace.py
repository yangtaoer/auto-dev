from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class WindowsWorkspaceTests(unittest.TestCase):
    def test_session_lifetime_role_scope_and_revocation(self):
        # Don't share the application singleton, user table or credentials with other suites.
        scenario = """
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.main import app
from app import db

pulse = "/api/desktop/pulse"
login = "/api/desktop/login"
base = "https://testserver"
with TestClient(app, base_url=base) as pm, TestClient(app, base_url=base) as admin:
    assert pm.get(pulse).status_code == 401
    payload = {"username": "pm", "password": "windows-fixture-pm", "remember": True}
    assert pm.post(login, json={**payload, "password":"invalid"}).status_code == 401
    signed = pm.post(login, json=payload)
    assert signed.status_code == 200 and signed.json()["expires_at"] is None
    assert signed.headers["cache-control"] == "no-store"
    cookie = signed.headers.get_list("set-cookie")[0]
    assert all(attr in cookie for attr in ("HttpOnly", "SameSite=strict", "Secure", "Max-Age=34560000"))
    manager = signed.json()["user"]
    assert manager["role"] == "pm"
    assert pm.get("/api/users").status_code == 403
    assert 'data-view="users"' not in pm.get("/").text
    result = admin.post(login, json={"username":"admin","password":"windows-fixture-admin","remember":False})
    assert result.json()["expires_at"] and "Max-Age" not in result.headers.get_list("set-cookie")[0]
    assert admin.get("/api/users").status_code == 200 and 'data-view="users"' in admin.get("/").text
    assert "set-cookie" not in admin.get(pulse + "?renew=true").headers
    project = db.row("SELECT * FROM projects LIMIT 1")
    own = db.create_delivery_request(project, manager["id"], 42121, "local_package", [])
    private = db.create_delivery_request(project, result.json()["user"]["id"], 42122, "local_package", [])
    assert {t["id"] for t in admin.get(pulse).json()["tasks"]} == {own, private}
    assert pm.get("/api/requests/" + private).status_code == 403
    with patch.object(db, "utc_now", return_value="2090-01-01T00:00:00+00:00"):
        assert admin.get(pulse).status_code == 401
        kept = pm.get(pulse + "?renew=true")
        assert kept.json()["tasks"] == [{"id":own, "status":"queued"}]
        assert kept.headers["cache-control"] == "no-store"
        assert "Max-Age=34560000" in kept.headers["set-cookie"]
    token = pm.cookies.get("autodev_session")
    assert pm.post("/api/auth/logout").status_code == 200
    assert db.get_session_user(token) is None and pm.get(pulse).status_code == 401
    for change in ({"password": "reset-fixture-password"}, {"active": False}):
        assert pm.post(login, json=payload).status_code == 200
        updated = {key:manager[key] for key in ("username","display_name","role","email","active")}
        assert admin.put("/api/users/" + str(manager["id"]), json={**updated, **change}).status_code == 200
        assert pm.get(pulse).status_code == 401
        payload["password"] = "reset-fixture-password"
    assert pm.post(login, json=payload).status_code == 401
"""
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                [sys.executable, "-c", scenario], cwd=Path(__file__).resolve().parents[1],
                env=dict(os.environ, AUTODEV_DATA_DIR=folder, AUTODEV_WORKER_ENABLED="0",
                         AUTODEV_REDIS_URL="", AUTODEV_ENV="development", AUTODEV_SEED_DEMO="1",
                         AUTODEV_ALLOWED_HOSTS="testserver", AUTODEV_SECURE_COOKIES="1", SMTP_HOST="",
                         BOOTSTRAP_PM_PASSWORD="windows-fixture-pm", BOOTSTRAP_ADMIN_PASSWORD="windows-fixture-admin",
                         PYTHONIOENCODING="utf-8"),
                capture_output=True, text=True, encoding="utf-8", timeout=40,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
