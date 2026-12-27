"""Public documentation extraction and permission boundaries for shared skills."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

import httpx

from app.services import shared_skills as skills

LINK = "https://github.com/example/planning"
DOC = """---
name: plan-review
description: >
  用于核对项目计划的进展
  和交付物清单
---
# 项目计划

## 使用方法
先上传计划，再填写对应的交付日期。

~~~sh
do-not-copy
~~~
## 其他
其他信息
"""


class SkillTests(unittest.TestCase):
    def test_direct_and_directory(self):
        def doc(req):
            self.assertEqual(
                str(req.url),
                "https://raw.githubusercontent.com/example/planning/main/skills/plan/SKILL.md",
            )
            self.assertNotIn("authorization", req.headers)
            return httpx.Response(200, text=DOC)

        for path in (
            LINK + "/tree/main/skills/plan",
            LINK + "/blob/main/skills/plan/SKILL.md?plain=1#L1",
            "https://raw.githubusercontent.com/example/planning/main/skills/plan/SKILL.md",
        ):
            result = skills.produce(path, transport=httpx.MockTransport(doc))
            self.assertEqual(result["name"], "plan-review")
            self.assertIn("交付物", result["description"])
            self.assertEqual(result["source"], LINK + "/blob/main/skills/plan/SKILL.md")
            self.assertIn("填写对应", result["usage"])
            self.assertNotIn("do-not-copy", result["usage"])
            self.assertNotIn("其他信息", result["usage"])

    def test_multiple_and_readme(self):
        def index(request):
            if request.url.host == "api.github.com":
                return httpx.Response(
                    200,
                    json={
                        "tree": [
                            {"type": "blob", "path": x + "/SKILL.md"}
                            for x in ("a", "b", "../x")
                        ]
                    },
                )
            return httpx.Response(404)

        r = skills.produce(LINK, transport=httpx.MockTransport(index))
        self.assertEqual(
            [x["name"] for x in r["candidates"]], ["a/SKILL.md", "b/SKILL.md"]
        )

        def only_readme(request):
            if request.url.path.endswith("/README.md"):
                return httpx.Response(
                    200, text="# Review\n\nCompare summary and development plan."
                )
            return httpx.Response(404)

        r = skills.produce(LINK, transport=httpx.MockTransport(only_readme))
        self.assertTrue(r["source"].endswith("/HEAD/README.md"))
        self.assertIn("Review", r["usage"])

    def test_untrusted_document_constraints(self):
        for invalid in (
            "http://github.com/a/b",
            LINK + "/blob/main/file.exe",
            LINK + "/tree/main/%2e%2e",
            LINK + "/tree/main/a%2fb",
            "https://github.com@localhost/a/b",
            "https://github.com.evil.invalid/a/b",
            "https://github.com:443/a/b",
            "file:///tmp/abc",
        ):
            with self.assertRaises(ValueError, msg=invalid):
                skills.parse(invalid)
        for response in (
            httpx.Response(302, headers={"location": "https://example.invalid/"}),
            httpx.Response(200, content=b"0" * (skills.MAX_DOC + 1)),
            httpx.Response(200, content=b"\x00x"),
        ):
            with self.assertRaises(ValueError):
                skills.produce(
                    LINK, transport=httpx.MockTransport(lambda req: response)
                )

    def test_ai_and_fallback(self):
        source = skills.parse(LINK)
        with patch(
            "app.services.intake_brain.configuration", return_value=("", "", "", "test")
        ):
            with patch(
                "app.services.daily_template.ai_json",
                return_value={
                    "usage": "1. 上传清单并比对，再核对计划中遗漏的项目。",
                    "description": "检查开发周期内的里程碑与验收要求是否一致。",
                },
            ):
                self.assertEqual(
                    skills.generate(source, "SKILL.md", DOC, True)["engine"], "AI 整理"
                )
            with patch(
                "app.services.daily_template.ai_json", side_effect=ValueError("invalid")
            ):
                self.assertEqual(
                    skills.generate(source, "SKILL.md", DOC, True)["engine"], "文档提炼"
                )

    def test_two_actors_and_runner(self):
        scenario = """
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        from app import main,db
        from app.services import shared_skills as skills
        base="/api/shared-skills"
        github="https://github.com/example/planning"
        result=dict(name="计划",description="核对计划",usage="上传清单",source=github+"/blob/main/SKILL.md")
        publish={k:result[k] for k in ("name","description","usage")}
        with TestClient(main.app) as owner, TestClient(main.app) as admin:
            assert owner.get(base).status_code==401
            for role,client in (("pm",owner),("admin",admin)):
                assert client.post("/api/auth/login",json={"username":role,"password":"fixture-"+role+"-2026"}).status_code==200
                for path in ("/","/project-qa","/requirements"):
                    page=client.get(path)
                    assert page.status_code==200 and 'Skills 共享' in page.text and "rail-toggle" in page.text, path
                for path in ("/mobile/","/mobile/?view=intake","/mobile/?view=qa","/mobile/?view=task"):
                    page=client.get(path)
                    assert page.status_code==200 and "Skills 共享" not in page.text and "rail-toggle" not in page.text, path
            assert owner.post(base,json={"url":"http://localhost/example"}).status_code==422
            with patch.object(skills,"result",return_value=result):
                response=owner.post(base,json={"url":github})
                assert response.status_code==202, response.text
                item=base+"/"+response.json()["id"]
            assert owner.get(base).json()["items"][0]["state"]=="preview"
            assert admin.get(base).json()["items"]==[]
            assert admin.delete(item).status_code==404
            assert admin.put(item,json=publish).status_code==404
            assert owner.put(item,json=publish).status_code==200
            assert admin.get(base).json()["items"][0]["can_remove"]
            assert admin.post(base,json={"url":github}).status_code==409
            assert admin.delete(item).status_code==200
            name=main.settings.runner_id
            with db.transaction() as c:
                c.execute("INSERT OR REPLACE INTO runners(runner_id,last_seen_at,version) VALUES(?,?,?)",(name,db.utc_now(),main.app.version))
            key=owner.post(base,json={"url":github}).json()
            assert key["state"]=="queued",key
            runner="/api/runner/shared-skills/"
            headers={"Authorization":"Bearer fixture-runner","X-AutoDev-Runner-Id":name,"X-AutoDev-Execution-Session":"fixture"}
            assert admin.post(runner+"claim").status_code==401
            job=admin.post(runner+"claim",headers=headers).json()["job"]
            assert job["id"]==key["id"]
            assert not admin.post(runner+"claim",headers=headers).json()["job"]
            report={"result":result,"lease":"expired"}
            def finish():
                return admin.post(runner+job["id"],headers=headers,json=report).json()["accepted"]
            assert not finish()
            report["lease"]=job["lease"]
            assert finish() and not finish()
            assert owner.get(base).json()["items"][0]["state"]=="preview"
            assert owner.delete(base+"/"+job["id"]).status_code==200
        """
        with tempfile.TemporaryDirectory() as d:
            env = dict(
                os.environ,
                AUTODEV_ENV="development",
                AUTODEV_ENV_FILE=d + "/none",
                AUTODEV_ALLOWED_HOSTS="testserver",
                AUTODEV_DATA_DIR=d,
                AUTODEV_WORKER_ENABLED="0",
                AUTODEV_REDIS_URL="",
                AUTODEV_SEED_DEMO="1",
                AUTODEV_RUNNER_TOKEN="fixture-runner",
                BOOTSTRAP_PM_PASSWORD="fixture-pm-2026",
                BOOTSTRAP_ADMIN_PASSWORD="fixture-admin-2026",
                PYTHONIOENCODING="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, "-c", textwrap.dedent(scenario)],
                cwd=Path(__file__).resolve().parents[1],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf8",
                timeout=45,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
