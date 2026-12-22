"""Run the three workspace screens with an isolated console, worker and fake TFS/LLM.

Usage: python scripts/check-intake.py <screenshots output directory>
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import threading
from pathlib import Path
from unittest.mock import patch
import socket
import json
from uuid import uuid4

import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import db, main  # noqa: E402
from app.services import intake_brain, intake_runner  # noqa: E402
from app.store import RemoteStore  # noqa: E402

PROJECT = {
    "project_key": "sample",
    "runner_id": "yangtao-pc",
    "name": "四川省调网络发令",
    "enabled": True,
    "tfs_project": "test",
    "tfs_collection_url": "https://example.org",
}
DOC = {
    "title": "新增 AVC 投退申请语音开关",
    "background": "调度人员希望单独关闭 AVC 投退申请语音，不影响其他业务提醒。",
    "scope": "仅四川省调发令端用户可见，受令端和其他单位不显示。",
    "checks": [
        "在个人菜单中可开启或关闭 AVC 投退申请语音。",
        "关闭后，仅本人不再收到该语音提醒。",
        "其他用户和其他业务提醒保持不变。",
    ],
}


def chat(messages, tools, progress, deep):
    progress("正在核对规则", "整理中")
    body = json.loads(messages[-1]["content"])
    if not body["历史对话"]:
        result = dict(
            DOC,
            scope="当前项目",
            reply="已识别为个人提醒设置。",
            question="哪些人可以看到这个开关？",
            dimension="client",
        )
    elif len(body["历史对话"]) == 2:
        result = dict(
            DOC,
            reply="已更新适用范围。",
            question="重新登录后，语音开关要保留上次的设置吗？",
            options=["保留上次设置", "每次登录默认开启"],
        )
    else:
        result = dict(
            DOC,
            reply="已整理完成。",
            checks=DOC["checks"][:2]
            + [
                "重新开启后，新申请恢复语音提醒。",
                "退出并重新登录后，保留上次的开关设置。",
                DOC["checks"][2],
            ],
        )
    return {"content": json.dumps(result, ensure_ascii=False)}


def review(self, doc, feature_id):
    assert feature_id == 1234 and self.personal
    return {
        "identity": {"id": "test", "name": "演示用户", "personal": True},
        "feature": {
            "id": 1234,
            "title": "调度业务功能完善",
            "state": "新建",
            "area": "四川省区团队",
            "url": "https://example.org/1234",
        },
        "fields": {
            "区域路径": "四川省区团队",
            "迭代路径": "当前迭代",
            "产品名称": "主配网调度运行指挥系统",
            "开始日期": "2026-12-23",
        },
        "choices": {"迭代路径": ["当前迭代"], "区域路径": ["四川省区团队"]},
        "duplicates": [],
        "dates": {"当前迭代": ["2026-12-21", "2026-12-25"]},
    }


def check(url, folder):
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1586, "height": 992}, locale="zh-CN")
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(14000)
        session, _ = db.create_session(
            db.row("SELECT id FROM users WHERE role='pm'")["id"]
        )
        page.context.add_cookies(
            [{"name": "autodev_session", "value": session, "url": url}]
        )
        page.route(
            "**/*",
            lambda route: route.continue_()
            if route.request.url.startswith(url)
            else route.abort(),
        )
        page.goto(url + "/requirements")

        def shot(name):
            page.screenshot(path=folder / (name + ".png"))
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (
                name
            )

        try:
            page.wait_for_function(
                "document.getElementById('privacy').textContent.includes('glm-5.4')"
            )
            shot("01-start")
            assert not page.locator(".qa-history").is_visible()
            page.locator("#rail").click()
            assert page.locator(".qa-history").is_visible()
            page.goto(url + "/#my-tfs")
            page.locator("#pat-input:enabled").wait_for()
            page.fill("#pat-input", uuid4().hex)
            page.locator("#save-pat").click()
            page.get_by_text(
                "个人 PAT 已加密保存。下一次核对 TFS 时验证身份。", exact=True
            ).wait_for()
            assert page.locator("#pat-input").input_value() == ""
            shot("04-personal")
            page.goto(url + "/requirements")
            page.wait_for_function(
                "document.getElementById('privacy').textContent.includes('glm-5.4')"
            )
            page.locator(".example").first.click()
            page.locator("#send").click()
            page.get_by_text("哪些人可以看到这个开关？", exact=True).wait_for()
            page.fill("#query", "只给四川省调的发令端用户，受令端不显示。")
            page.locator("#send").click()
            page.get_by_text("保留上次设置", exact=True).click()
            assert page.locator("#preview").is_disabled()
            shot("02-chat")
            assert not page.locator(".qa-history").is_visible()
            page.wait_for_function("!!window.AutoDevAppearance")
            page.locator("#open-appearance").click()
            page.locator(".appearance-dialog[open]").wait_for()
            choices = page.locator("button[data-theme-choice]")
            count = choices.count()
            assert count >= 10, count
            for pos in range(count):
                choices.nth(pos).click()
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.locator('[data-theme-choice="moon-courtyard"]').click()
            page.locator("#appearance-save").click()
            page.locator(".appearance-dialog").wait_for(state="hidden")
            page.wait_for_function(
                'document.documentElement.dataset.theme==="moon-courtyard"'
            )
            shot("02-moon")
            page.evaluate("""() => window.AutoDevAppearance.previewTheme({
              ...window.__THEME__,id:'workshop-intake-test',is_custom:true,name:'自定义深色',
              tokens:{...window.__THEME__.tokens,'skin-surface':'#243049','skin-bg':'#1e2534'}
            })""")
            assert page.locator("html").get_attribute("data-theme") == "workshop-custom"
            assert (
                page.locator("#paper").evaluate(
                    "el=>getComputedStyle(el).backgroundColor"
                )
                == "rgb(36, 48, 73)"
            )
            shot("02-custom")
            page.evaluate("() => window.AutoDevAppearance.restore()")
            assert page.locator(".choice input").first.is_checked()
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_function(
                """document.querySelector('.choose').getBoundingClientRect().bottom<=document.querySelector('#composer').getBoundingClientRect().top"""
            )
            shot("02-mobile")
            page.locator("#draftTab").click()
            shot("02-mobile-draft")
            page.locator("#chatTab").click()
            page.set_viewport_size({"width": 1366, "height": 768})
            page.get_by_text("确认答案 →").click()
            page.locator("#preview:enabled").wait_for()
            assert page.locator("#doc li").count() == 5
            page.locator("#edit").click()
            page.locator("#scope").fill(DOC["scope"] + " 其他声音不变。")
            page.get_by_text("保存修改").click()
            page.locator("#editor").wait_for(state="hidden")
            page.reload()
            page.get_by_text("其他声音不变。", exact=False).first.wait_for()
            page.locator("#preview").click()
            page.locator("#featureForm button[type=submit]").click()
            assert page.locator("#feature:invalid").is_visible()
            page.fill("#feature", "1234")
            page.locator("#featureForm button[type=submit]").click()
            page.locator("#create:enabled").wait_for()
            assert "本人 PAT" in page.locator("#inputs").inner_text()
            assert "#1234" in page.locator("#inputs").inner_text()
            shot("03-review")
            page.set_viewport_size({"width": 390, "height": 844})
            shot("03-mobile")
            page.on("dialog", lambda d: d.accept())
            page.locator("#create").click()
            page.get_by_text("已创建 TFS #12345", exact=False).first.wait_for()
            page.set_viewport_size({"width": 1366, "height": 768})
            page.goto(url + "/project-qa")
            assert not page.locator("#qa-history").is_visible()
            page.locator("#qa-toggle-history").click()
            assert page.locator("#qa-history").is_visible()
            admin = db.row("SELECT id FROM users WHERE role='admin'")["id"]
            page.context.add_cookies(
                [
                    {
                        "name": "autodev_session",
                        "value": db.create_session(admin)[0],
                        "url": url,
                    }
                ]
            )
            page.goto(url + "/#my-tfs")
            page.locator("#view-users #pat-input:enabled").wait_for()
            assert "尚未配置" in page.locator("#pat-status").inner_text()
            assert page.locator("#users-table").is_visible()
            shot("05-admin")
            assert not errors, errors
            print("desktop and mobile, SSE, runner, mock creation OK")
        except BaseException:
            shot("failed")
            print(errors, page.locator("body").inner_text()[-650:])
            raise
        finally:
            browser.close()


def main_check(folder):
    folder.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        token = uuid4().hex
        for key, value in dict(
            data_dir=root,
            worker_enabled=False,
            runner_token=token,
            cloud_url=url,
            seed_demo=True,
            redis_url="",
            environment="development",
            project_preset_dir=root / "project-presets",
            runner_id=PROJECT["runner_id"],
        ).items():
            object.__setattr__(main.settings, key, value)
        (root / "intake-knowledge").mkdir()
        (root / "intake-knowledge" / "sample.json").write_text(
            json.dumps(
                {
                    "dictionary": {"client": ["发令端", "受令端"]},
                    "facts": [
                        {"name": "项目权限规则", "text": "语音开关需确认端别和岗位"}
                    ],
                }
            )
        )
        (root / "project-presets").mkdir()
        (root / "project-presets" / "sample.json").write_text(json.dumps(PROJECT))
        db.init_db()
        with db.transaction() as conn:
            conn.execute(
                "UPDATE projects SET project_key=?,name=?,simulation_mode=0,tfs_collection_url=?",
                (
                    PROJECT["project_key"],
                    PROJECT["name"],
                    PROJECT["tfs_collection_url"],
                ),
            )
        stop = threading.Event()
        server = uvicorn.Server(
            uvicorn.Config(
                main.app,
                host="127.0.0.1",
                port=port,
                log_level="error",
                timeout_graceful_shutdown=1,
            )
        )
        server_loop = asyncio.new_event_loop()
        thread = threading.Thread(
            target=lambda: server_loop.run_until_complete(server.serve()), daemon=True
        )
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
        store = RemoteStore(url, token, PROJECT["runner_id"])
        with (
            patch.object(intake_brain, "stream", chat),
            patch.object(
                intake_brain,
                "configuration",
                return_value=("glm", "", "glm-5.4", "stub"),
            ),
            patch.object(intake_runner.StoryTfs, "review", review),
            patch.object(
                intake_runner.StoryTfs,
                "create_confirmed",
                return_value={"id": 12345, "url": "https://example.org/12345"},
            ),
        ):
            try:
                store.heartbeat()
                intake_runner.start(store, stop)
                check(url, folder)
            finally:
                stop.set()
                from app.intake_api import wakeups

                for event in list(wakeups.get(store.runner_id, ())):
                    server_loop.call_soon_threadsafe(event.set)
                server.should_exit = True
                thread.join(timeout=4)
                store.close()


if __name__ == "__main__":
    main_check(Path(sys.argv[1]))
