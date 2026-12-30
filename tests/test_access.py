"""Account restrictions must survive fresh and existing sessions on every surface."""

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest


class Permissions(unittest.TestCase):
    def test_cross_client_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            env = dict(
                os.environ,
                AUTODEV_DATA_DIR=temp,
                AUTODEV_ENV_FILE=temp + "/none",
                AUTODEV_SEED_DEMO="1",
                AUTODEV_ENV="development",
                AUTODEV_SECURE_COOKIES="0",
                AUTODEV_WORKER_ENABLED="0",
                AUTODEV_REDIS_URL="",
                AUTODEV_ALLOWED_HOSTS="testserver",
                PYTHONIOENCODING="utf-8",
                BOOTSTRAP_ADMIN_PASSWORD="admin-fixture-136",
                BOOTSTRAP_PM_PASSWORD="pm-fixture-136",
                SMTP_HOST="",
            )
            test = """
            import json
            from fastapi.testclient import TestClient
            from app import db,main
            from uuid import uuid4

            def check(res,status=200):
                assert res.status_code==status,(res.request.url,res.status_code,res.text[:120])
                return res.json()
            with TestClient(main.app) as root,TestClient(main.app) as pm, TestClient(main.app) as phone,TestClient(main.app) as pc,TestClient(main.app) as delegated:
                admin=check(root.post("/api/auth/login",json=dict(username="admin",password="admin-fixture-136")))["user"]
                key=dict(username="pm",password="pm-fixture-136")
                manager=check(pm.post("/api/auth/login",json=key))["user"]
                for client,grouped in ((root,True),(pm,False)):
                    for path in ('/', '/requirements', '/project-qa'):
                        body=client.get(path).text
                        nav=body.split('aria-label="工作台">',1)[1].split('</nav>',1)[0]
                        assert nav.count('<span>技能共享</span>')==1
                        if grouped:
                            assert nav.count('<details')==3
                            group=nav.split('<summary>平台管理</summary>',1)[1].split('</details>',1)[0]
                            assert '<span>技能共享</span>' in group
                        else:
                            assert '<details' not in nav and '<summary' not in nav
                        assert 'class="desktop-download" href="/official/#download"' in body
                assert 'id="download"' in root.get('/official/').text
                assert 'id="client-windows"' in root.get('/official/').text
                check(phone.post("/api/mobile/login",json=key))
                check(pc.post("/api/desktop/login",json=dict(**key,remember=True)))
                summary=check(pc.get("/api/desktop/pulse"))["summary"]
                assert summary["project_count"]==len(check(pc.get("/api/projects"))["projects"])
                assert isinstance(summary["runner_online"],bool) and not summary["runners"]
                url="/api/users/"+str(manager["id"])+"/permissions"
                check(pm.get(url),403)
                check(pm.put(url,json=dict(disabled=[],revision=0)),403)
                check(root.put("/api/users/"+str(admin["id"])+"/permissions",json=dict(disabled=["users"],revision=0)),409)
                assert manager["permissions"]["skills"] and not manager["permissions"]["analytics"]
                catalog=check(root.get(url))
                assert not any(x["key"]=="users" for x in catalog["items"])
                check(root.put(url,json=dict(disabled=["users"],revision=0)),422)
                check(root.put(url,json=dict(disabled=["fake"],revision=0)),422)
                check(root.put(url,json=dict(disabled=["daily","daily"],revision=0)),422)
                settings=dict(theme_id="moon-courtyard",density="compact",motion="full",font_size="normal")
                check(pc.put("/api/me/appearance",json=settings))
                with db.transaction() as c:
                    c.execute("INSERT INTO daily_profiles(owner_id,config,templates,enabled,approval,revision,updated_at) VALUES(?, '{}','{}',1,'{}',1,?)",(manager["id"],db.utc_now()))
                off=["daily","wallpaper","workshop","skills","requirements","project-qa","system-releases","requests","submit","projects"]
                request=dict(disabled=off,revision=0)
                saved=check(root.put(url,json=request))
                check(root.put(url,json=request),409)
                assert saved["revision"]==1
                assert db.row("SELECT enabled FROM daily_profiles WHERE owner_id=?",(manager["id"],))["enabled"]==0
                assert db.row("SELECT COUNT(*) n FROM audit_logs WHERE action='user.permissions'")["n"]==1
                for client in (pm,phone,pc):
                    u=check(client.get("/api/me"))["user"]
                    assert u["permission_revision"]==1
                    assert all(not u["permissions"][k] for k in off+["skill-share","design","share"])
                    assert u["appearance"]["theme_id"]=="mint-garden"
                    for route in ("/api/daily","/api/shared-skills","/api/workshop","/api/workshop/usage","/api/project-qa/conversations","/api/stories","/api/projects","/api/mobile/projects","/api/delivery-records","/api/system-releases","/api/mobile/submission-options"):
                        check(client.get(route),403)
                    check(client.put("/api/me/appearance",json=settings),403)
                    check(client.post("/api/shared-skills",json={"url":"https://github.com/example/demo"}),403)
                    assert client.get("/requirements").status_code==403
                    assert client.get("/project-qa").status_code==403
                pulse=check(pc.get("/api/desktop/pulse"))
                assert not pulse["permissions"]["skills"] and "project_count" not in pulse["summary"]
                mobile=phone.get("/mobile/").text
                for view in ("daily","workshop","qa","release","intake"):
                    assert phone.get("/mobile/?view="+view,follow_redirects=False).status_code==303
                assert 'id="entry-reports"' not in mobile
                assert 'id="entry-studio"' not in mobile
                home=pm.get("/").text.split('aria-label="工作台">')[1].split("</nav>")[0]
                assert 'data-view="daily"' not in home and 'data-view="skills"' not in home
                check(root.put(url,json=dict(revision=1,disabled=["share","design","recommend","publish","skill-share"])))
                check(pm.get("/api/workshop"))
                check(pm.get("/api/shared-skills"))
                assert check(pm.get("/api/me/appearance"))["appearance"]["theme_id"]=="moon-courtyard"
                check(pm.post("/api/shared-skills",json={"url":"https://github.com/example/demo"}),403)
                check(pm.post("/api/workshop",json=dict(name="测试",base_theme_id="mint-garden",idempotency_key=str(uuid4()))),403)
                for action in ["share","recommend","publish","approve_design"]:
                    check(pm.post("/api/workshop/designs/missing/actions",json=dict(action=action,revision_id="revision",idempotency_key=str(uuid4()))),403)
                assert db.row("SELECT enabled FROM daily_profiles WHERE owner_id=?",(manager["id"],))["enabled"]==0
                check(root.put(url,json=dict(revision=2,disabled=[])))
                payload=dict(username="secondary",password=uuid4().hex,display_name="授权管理员",emails=["admin@example.invalid"],role="admin")
                created=check(root.post("/api/users",json=payload))["user"]
                check(delegated.post("/api/auth/login",json=dict(username="secondary",password=payload["password"])))
                check(root.put("/api/users/"+str(created["id"])+"/permissions",json=dict(disabled=["analytics","experiences","models","users","qa-review","story-review","dashboard"],revision=0)))
                for path in ["/api/users","/api/admin/analytics","/api/admin/project-experiences","/api/admin/model-settings","/api/project-qa/review/conversations","/api/stories/review/conversations","/api/dashboard","/api/mobile/tasks"]:
                    check(delegated.get(path),403)
                summary=check(delegated.get("/api/dashboard?statistics_only=true"))
                assert "active" not in summary and "recent" not in summary
                assert not check(delegated.get("/api/desktop/pulse"))["tasks"]
                assert 'data-view="users"' not in delegated.get("/").text.split('aria-label="工作台">')[1].split("</nav>")[0]
                assert delegated.get("/mobile/?view=users",follow_redirects=False).status_code==303
                check(root.get("/api/admin/analytics"))
            """
            res = subprocess.run(
                [sys.executable, "-c", textwrap.dedent(test)],
                cwd=Path(__file__).resolve().parents[1],
                env=env,
                capture_output=True,
                encoding="utf8",
                timeout=75,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_no_document_tabs_or_menu_indices(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("index", "workspace-rail"):
            self.assertNotIn(
                "nav-index", (root / f"app/templates/{name}.html").read_text("utf8")
            )
        ui = (root / "desktop/ui/workspace.slint").read_text("utf8")
        rust = (root / "desktop/src/main.rs").read_text("utf8")
        for x in ("switch-tab", "close-tab", "root.tabs", "AccessibleRole.tab"):
            self.assertNotIn(x, ui)
        self.assertNotIn("Action::Tab(", rust)
        self.assertNotIn("tabs: Vec<Page>", rust)
        self.assertNotIn(
            'i < 9 ? "0"', (root / "desktop/ui/chrome.slint").read_text("utf8")
        )
