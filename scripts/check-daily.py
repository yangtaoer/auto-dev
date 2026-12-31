"""Daily report UI, real local HTTP queue, no live TFS, SMTP or model calls."""

import json
import os
import socket
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def model(messages, tools, progress):
    if "模板助手" in messages[0]["content"]:
        return {
            "content": json.dumps(
                {
                    "reply": "已按要求改为两栏固定文案，请确认。",
                    "template": {
                        "title": "{日期} {项目} 巡检日报",
                        "style": "numbered",
                        "sections": [
                            {
                                "name": "例行检查",
                                "source": "fixed",
                                "text": "执行日常运行检查。",
                            },
                            {
                                "name": "待办事项",
                                "source": "fixed",
                                "text": "持续跟进告警与待办。",
                            },
                        ],
                    },
                }
            )
        }
    return {
        "content": json.dumps(
            {
                "summary": "断面服务巡检与磁盘告警处理",
                "content": [
                    "完成断面服务日常巡检。",
                    "清理旧日志后，磁盘使用率从 92% 降至 68%。",
                    "今日未发版。",
                    "明天复查备份结果。",
                ],
            }
        )
    }


def check_initial_load(page, url):
    # The menu can be active before the deferred daily script registers its handler.
    scripts = []
    page.route("**/static/daily.js*", lambda route: scripts.append(route), times=1)
    page.goto(url + "/", wait_until="commit")
    page.wait_for_function("typeof workspaceLoaded !== 'undefined' && workspaceLoaded")
    page.locator('.nav-item[data-view="daily"]').click()
    page.locator("#view-daily.active").wait_for()

    # Delay the dashboard, then exercise both entry points without a usable profile.
    pending = []
    page.route("**/api/daily*", lambda route: pending.append(route), times=1)
    with page.expect_request("**/api/daily*"):
        scripts[0].continue_()
    page.locator("#view-daily .dy-wrap[inert]").wait_for()
    page.locator("#dy-settings").evaluate("button => button.click()")
    assert not page.locator("#dy-dialog").is_visible()
    pending[0].fulfill(status=503, json={"detail": "暂时无法获取连接"})
    notice = page.locator("#dy-notice")
    notice.filter(has_text="暂时无法获取连接").wait_for()

    page.route("**/api/daily*", lambda route: route.fulfill(json={}), times=1)
    page.click("#dy-settings")
    notice.filter(has_text="填报信息不完整").wait_for()
    assert not page.locator("#dy-dialog").is_visible()

    def no_connection(route):
        dashboard = route.fetch().json()
        route.fulfill(json={**dashboard, "connection": None})

    page.route("**/api/daily*", no_connection, times=1)
    page.click("#dy-templates")
    notice.filter(has_text="没有可用的填报执行器").wait_for()
    assert not page.locator("#dy-dialog").is_visible()
    notice.get_by_role("button", name="重新加载").click()
    page.locator(".dy-pick").wait_for()
    assert page.locator("#dy-yes").is_disabled()
    for entry in ("settings", "templates"):
        page.click("#dy-cancel")
        page.click("#dy-" + entry)
        page.locator(".dy-pick").wait_for()


def check_role_retry(page):
    page.locator(".dy-pick button").first.click()
    page.route(
        "**/api/daily/profile",
        lambda route: route.fulfill(status=503, json={"detail": "暂时无法保存身份"}),
        times=1,
    )
    with page.expect_request("**/api/daily/profile") as write:
        page.click("#dy-yes")
    page.locator("#dy-dialog-error").filter(has_text="暂时无法保存身份").wait_for()
    assert "project_key" not in write.value.post_data_json["config"]
    assert write.value.post_data_json["config"]["role"] == "研发"
    assert page.locator("#dy-yes").is_enabled()
    page.click("#dy-yes")
    page.locator("#dy-raw").wait_for()
    assert page.input_value("#dy-role") == "研发"
    assert not page.locator("#dy-project,#dy-pref-project").count()
    assert page.locator("#dy-settings").inner_text() == "自动填报"
    assert not page.locator("#dy-notice").is_visible()


def check(out):
    out.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        raw = stack.enter_context(tempfile.TemporaryDirectory())
        token = uuid4().hex
        os.environ.update(
            AUTODEV_DATA_DIR=raw,
            AUTODEV_SEED_DEMO="1",
            AUTODEV_WORKER_ENABLED="0",
            AUTODEV_ENV="development",
            AUTODEV_REDIS_URL="",
            AUTODEV_SECURE_COOKIES="0",
            AUTODEV_RUNNER_TOKEN=token,
            BOOTSTRAP_ADMIN_PASSWORD=uuid4().hex,
            BOOTSTRAP_PM_PASSWORD=uuid4().hex,
        )
        from app import db, main
        from app import daily_api
        from app.services import (
            daily_runner,
            daily_scheduler,
            intake_brain,
            intake_identity,
            task_start_mail,
        )
        from app.services.daily_tfs import DailyTfs
        from app.store import RemoteStore

        assert main.settings.data_dir == Path(raw)
        db.init_db()
        project = db.row("SELECT * FROM projects LIMIT 1")
        project.update(
            simulation_mode=False,
            tfs_project="Demo",
            tfs_collection_url="https://example.invalid",
            name="天府断面",
        )
        actor = db.row("SELECT * FROM users WHERE role='pm'")
        with db.transaction() as c:
            c.execute("UPDATE projects SET enabled=0")
            c.execute(
                "UPDATE projects SET enabled=1,simulation_mode=0,name=? WHERE id=?",
                (project["name"], project["id"]),
            )
            c.execute(
                "INSERT INTO story_credentials VALUES(?,?,?,?,?,?,?)",
                (
                    actor["id"],
                    project["runner_id"],
                    1,
                    "key",
                    "fixture-only",
                    "1234",
                    db.utc_now(),
                ),
            )
        info = {
            "identity": {"id": "me", "name": "林悦"},
            "parent": {
                "id": 1785120,
                "title": "断面日常运维",
                "area": "Demo",
                "type": "用户情景",
            },
            "area": "Demo",
            "iteration": "Demo\\本周迭代",
            "title": "断面服务巡检与磁盘告警处理",
        }
        stack.enter_context(patch.object(task_start_mail, "dispatching", nullcontext))
        stack.enter_context(patch.object(daily_scheduler, "dispatching", nullcontext))
        stack.enter_context(
            patch.object(daily_api.Mailer, "configured", return_value=True)
        )
        stack.enter_context(
            patch.object(daily_runner, "load_project_presets", return_value=[project])
        )
        stack.enter_context(patch.object(intake_brain, "stream", side_effect=model))
        stack.enter_context(
            patch.object(intake_identity, "personal_client", return_value=Mock())
        )
        stack.enter_context(
            patch.object(DailyTfs, "identity", return_value=info["identity"])
        )
        stack.enter_context(
            patch.object(DailyTfs, "parent", return_value=info["parent"])
        )
        stack.enter_context(
            patch.object(DailyTfs, "task_iteration", return_value=info["iteration"])
        )
        stack.enter_context(patch.object(DailyTfs, "ids", return_value=[]))
        stack.enter_context(patch.object(DailyTfs, "find_created", return_value=None))
        stack.enter_context(
            patch.object(
                DailyTfs, "lookup", return_value=[{**info["parent"], "state": "已评审"}]
            )
        )
        stack.enter_context(
            patch.object(DailyTfs, "activities", return_value=["部署", "开发", "需求"])
        )
        submit = stack.enter_context(
            patch.object(
                DailyTfs,
                "submit",
                return_value={
                    "state": "created",
                    "item_id": 999,
                    "item_url": "https://example.invalid/999",
                },
            )
        )
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="error")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{port}"
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
        store = RemoteStore(url, token, project["runner_id"])
        stop, signal = threading.Event(), threading.Event()
        stack.enter_context(
            patch.object(daily_api, "wake_runner", side_effect=lambda rid: signal.set())
        )
        worker = threading.Thread(
            target=daily_runner.serve, args=(store, stop, signal), daemon=True
        )
        worker.start()
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1586, "height": 992}, locale="zh-CN")
        page.set_default_timeout(9000)
        page.route(
            "**/*",
            lambda route: route.continue_()
            if route.request.url.startswith(url)
            else route.abort(),
        )
        page.context.add_cookies(
            [
                {
                    "name": "autodev_session",
                    "value": db.create_session(actor["id"])[0],
                    "url": url,
                }
            ]
        )
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        def shot(name):
            page.screenshot(path=out / (name + ".png"), animations="disabled")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (
                name
            )

        try:
            check_initial_load(page, url)
            shot("pick")
            check_role_retry(page)
            assert "08:30–17:30" in page.inner_text("#dy-period")
            page.select_option("#dy-role", label="运维")
            page.fill(
                "#dy-raw",
                "早上巡检断面服务，清理磁盘日志从92%降到68%。今天没发版，明天复查备份。",
            )
            page.fill("#dy-parent", "1785120")
            page.locator('[name="dy-kind"][value="用户情景"] + span').click()
            assert page.input_value("#dy-parent") == "1785120"
            page.fill("#dy-hours", "7.5")
            assert "08:30–17:00" in page.inner_text("#dy-period")
            assert page.locator("#dy-activity").is_hidden()
            page.locator('[name="dy-kind"][value="任务"] + span').click()
            page.locator("#dy-organize").click()
            page.locator("#dy-document").get_by_text(
                "断面服务巡检与磁盘告警处理"
            ).wait_for()
            shot("report")
            page.locator("#dy-settings").click()
            page.locator('[name="dy-pref-kind"][value="用户情景"] + span').click()
            page.fill("#dy-pref-hours", "6.25")
            assert "08:30–15:45" in page.inner_text("#dy-pref-period")
            page.locator('[name="dy-pref-kind"][value="任务"] + span').click()
            page.fill("#dy-pref-parent", "1785120")
            page.locator('[data-find="pref-parent"]').click()
            page.locator("#dy-pref-parent-choices button").first.click()
            page.locator("#dy-setup-template").click()
            page.fill("#dy-instruction", "改成两栏固定文案")
            page.click("#dy-parse")
            page.locator("#dy-chat").get_by_text(
                "已按要求改为两栏固定文案，请确认。"
            ).wait_for()
            shot("template")
            page.click("#dy-template-preview")
            page.locator("#dy-yes").click()
            page.locator("#dy-plan:enabled").wait_for()
            shot("settings")
            page.click("#dy-plan")
            page.get_by_text("确认启用自动创建", exact=True).wait_for()
            assert "6.25 小时 · 08:30–15:45" in page.inner_text("#dy-dialog-body")
            shot("auto")
            page.click("#dy-yes")
            page.locator("#dy-mode").filter(has_text="已开启自动填报").wait_for()
            assert "下次执行" in page.inner_text("#dy-mode")
            shot("enabled")
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(url + "/mobile/?view=daily")
            page.locator("#dy-mode").filter(has_text="已开启自动填报").wait_for()
            shot("mobile-enabled")
            page.set_viewport_size({"width": 1586, "height": 992})
            page.goto(url + "/?view=daily")
            page.locator("#dy-mode").wait_for()
            page.click("#dy-settings")
            page.get_by_text("暂停自动填报", exact=True).wait_for()
            assert page.locator("#dy-plan").is_hidden()
            shot("settings-enabled")
            assert submit.call_count == 0
            page.click("#dy-pause")
            page.locator("#dy-pause").wait_for(state="hidden")
            assert page.locator("#dy-mode").is_hidden()
            page.click("#dy-prefs [data-dback]")
            page.click("#dy-review")
            page.get_by_text("确认创建 1 条任务", exact=True).wait_for()
            assert "7.5 小时 · 08:30–17:00" in page.inner_text("#dy-dialog-body")
            shot("review")
            page.click("#dy-yes")
            page.locator("#dy-receipt a").wait_for()
            assert submit.call_count == 1
            assert submit.call_args.args[2][
                "Microsoft.VSTS.Scheduling.TargetDate"
            ].endswith("T17:00:00+08:00")
            page.click('[data-dtab="history"]')
            page.locator("#dy-records a").first.wait_for()
            shot("history")
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(url + "/mobile/")
            page.locator("#entry-daily").click()
            page.locator("#dy-receipt a").wait_for()
            shot("mobile")
            page.click("#dy-settings")
            page.locator("#dy-prefs").wait_for()
            shot("mobile-settings")
            page.set_viewport_size({"width": 320, "height": 638})
            page.click("#dy-setup-template")
            page.locator("#dy-template").wait_for()
            shot("mobile-template")
            assert not errors, errors
            print(
                "Identity, AI, preview, enable/pause, manual creation, receipts and mobile OK"
            )
        except Exception:
            print("errors", errors, "visible", page.locator("body").inner_text()[-550:])
            shot("failure")
            raise
        finally:
            browser.close()
            stop.set()
            signal.set()
            worker.join(4)
            store.close()
            server.should_exit = True
            thread.join(4)


if __name__ == "__main__":
    check(Path(sys.argv[1]))
