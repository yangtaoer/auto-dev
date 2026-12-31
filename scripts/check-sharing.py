"""Exercise the native editor, navigation and cross-client sharing against disposable data."""

import argparse
import ctypes
import json
import os
from pathlib import Path
import runpy
import tempfile
import time
from unittest.mock import patch
from urllib.parse import urlparse
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "scripts/audit-desktop-pages.py"))
wait = audit["wait"]
BASE = audit["BASE"]
GITHUB = "https://github.com/example/skills/tree/main/release-notes"
SAMPLE = dict(
    name="交付清单整理",
    description="根据项目变更和验收记录，生成按模块归类的交付清单。",
    usage="1. 提供本次迭代的变更记录。\n2. 标记交付范围，核对待验证项。\n\n示例提问\n请按模块汇总本周交付清单，单独列出尚未验收的内容。",
    source=GITHUB.replace("tree", "blob") + "/SKILL.md",
    engine="文档提炼",
)


def edit(ui, label, value):
    def find():
        return next((e for e in ui.edits() if label in e.Name), None)

    wait(find).GetValuePattern().SetValue(value)
    time.sleep(0.18)


def web(out, creds):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
        for who in ("pm", "admin"):
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx.route(
                "**/*",
                lambda r: (
                    r.continue_()
                    if urlparse(r.request.url).netloc == "127.0.0.1:28941"
                    else r.abort()
                ),
            )
            p = ctx.new_page()
            errors = []
            p.on("pageerror", lambda e: errors.append(str(e)[:100]))
            p.set_default_timeout(15000)

            def shot(name):
                p.wait_for_timeout(450)
                p.screenshot(path=out / f"web-{who}-{name}.png")

            try:
                p.goto(BASE + "/login")
                p.locator("input[name=username]").fill(who)
                p.locator("#login-password").fill(creds[who])
                p.locator("#login-form button[type=submit]").click()
                p.locator("#open-request").wait_for()
                p.locator(".rail-toggle").click()
                p.locator("body.rail-small").wait_for()
                p.reload()
                p.locator("body.rail-small .nav-item[data-view=skills]").click()
                p.locator("#skill-add").wait_for()
                assert p.locator(".nav-item:visible").count() == (
                    8 if who == "pm" else 13
                )
                assert p.locator(".rail-small .nav-item span:visible").count() == 0
                if who == "pm":
                    p.locator("#skill-add input").fill(GITHUB)
                    p.locator("#skill-add button").click()
                    p.locator("#skill-staging .skill-main").click()
                    assert (
                        p.locator("#skill-form textarea[name=usage]").input_value()
                        == SAMPLE["usage"]
                    )
                    shot("review")
                    p.locator("#skill-form [type=submit]").click()
                p.locator(".skill-card").wait_for()
                shot("shared")
                p.locator("#skill-search").fill("不会匹配")
                assert not p.locator(".skill-card").count()
                p.locator("#skill-search").fill("验收")
                p.locator(".skill-card").click()
                assert p.locator("#skill-form [type=submit]").is_visible() == (
                    who == "pm"
                )
                p.locator("[data-dismiss]").click()
                p.locator(".rail-toggle").click()
                p.locator("body:not(.rail-small)").wait_for()
                shot("expanded")
                for key in ("requirements", "project-qa"):
                    p.goto(BASE + "/" + key, wait_until="domcontentloaded")
                    p.locator("body.rail-small .chat-rail").wait_for()
                    shot(key)
                    p.locator(".rail-toggle").click()
                    p.locator(
                        "body:not(.rail-small) .chat-rail a[href='/?view=skills']"
                    ).click()
                    p.locator(
                        "body:not(.rail-small) #view-skills.active .skill-card"
                    ).wait_for()
                for view in ("task", "intake", "qa"):
                    mobile = ctx.request.get(BASE + "/mobile/?view=" + view)
                    assert mobile.ok
                    assert all(
                        x not in mobile.text()
                        for x in ("rail-toggle", "view-skills", "chat-rail")
                    )
                assert not errors, errors
                print("browser", who, "OK", flush=True)
            except Exception:
                shot("failure")
                raise
            finally:
                ctx.close()
        browser.close()


def native(ui, db, pw):
    from app.services import daily_queue

    def finish(kind, data):
        job = wait(
            lambda: db.row(
                "SELECT * FROM daily_jobs WHERE status='queued' AND kind=?", (kind,)
            )
        )
        with db.transaction() as c:
            daily_queue.finish(c, job, data)
        return json.loads(job["payload"])

    ui.enter(0, "pm")
    ui.enter(1, pw)
    ui.click("进入工作台")
    ui.expect("调整工单查询和导出字段")
    ui.click("收起菜单")
    ui.expect("展开菜单")
    ui.shot("icons")
    ui.click("展开菜单")
    for label in ("系统问答", "需求助手"):
        ui.click(label)
        ui.expect("展开菜单")
        ui.shot(label)
        ui.click("展开菜单")
        ui.expect("收起菜单")
    ui.click("每日填报")
    ui.expect("收起菜单")
    ui.expect("设置工作身份")
    ui.shot("prefs")
    ui.click("预览日历")
    ui.expect("下次预计")
    ui.click("查找用户情景")
    finish(
        "lookup",
        dict(
            parents=[dict(id=2048, title="调整工单查询和导出字段", state="Active")],
            activities=["开发"],
        ),
    )
    ui.expect("使用所选父级")
    ui.press_last("使用所选父级")
    assert not ui.has("所属项目")
    edit(ui, "工时", "7.5")
    ui.click("保存设置")
    ui.expect("今日工作内容")
    ui.shot("today")
    config = json.loads(db.row("SELECT config FROM daily_profiles LIMIT 1")["config"])
    assert config["parent"] == 2048 and config["hours"] == 7.5
    raw = "完成工单导出与字段校验，补充覆盖空值和分页的测试。"
    edit(ui, "原始工作记录", raw)
    wait(lambda: db.row("SELECT * FROM daily_entries WHERE raw=?", (raw,)))
    ui.expect("已保存")
    ui.click("整理工作内容")
    doc = dict(
        title="工单导出与校验",
        body="一、功能开发\n完成工单导出与字段校验。\n\n二、测试\n覆盖空值与分页场景。",
        checks=[],
    )
    finish("organize", {"document": doc})
    wait(lambda: any(e.GetValuePattern().Value == doc["title"] for e in ui.edits()))
    ui.shot("daily")
    hwnd = ctypes.c_void_p(ui.handle)
    win = audit["suite"]["win"]
    win.SetWindowPos(hwnd, 0, 0, 0, 836, 610, 0x16)
    ui.shot("daily-narrow")
    win.SetWindowPos(hwnd, 0, 0, 0, 1296, 849, 0x16)
    ui.click("核对并创建")
    finish(
        "review",
        {
            "review": {
                "title": doc["title"],
                "parent": {"type": "用户情景", "id": 2048, "title": "工单导出"},
                "identity": {"name": "项目经理"},
                "area": "交付",
                "iteration": "本周",
            }
        },
    )
    ui.expect("确认写入 TFS")
    ui.shot("review")
    assert not db.row("SELECT * FROM daily_jobs WHERE kind='submit'")
    ui.press_last("取消")
    ui.click("用户情景")
    ui.expect("验收条件")
    edit(ui, "工时", "6.5")
    wait(
        lambda: db.row(
            "SELECT id FROM daily_entries WHERE json_extract(options, '$.kind')='用户情景' AND json_extract(options, '$.hours')=6.5 AND json_extract(options,'$.parent')=2048"
        )
    )
    ui.shot("story-entry")
    ui.press_last("任务")
    ui.click("我的模板")
    ui.expect("AI 解析模板")
    ui.shot("format")
    for i in (1, 2):
        edit(ui, "模板调整要求", "将第一个栏目改为研发进度" + str(i))
        ui.click("发送调整")
        job = wait(
            lambda: db.row(
                "SELECT * FROM daily_jobs WHERE status='queued' AND kind='parse'"
            )
        )
        payload = json.loads(job["payload"])
        assert len(payload["messages"]) == i
        template = payload["template"]
        template["sections"][0]["name"] = "研发进度" + str(i)
        finish("parse", dict(template=template, reply="已调整首栏，其余栏目保持不变。"))
        ui.expect("研发进度" + str(i))
    ui.shot("format-chat")
    assert (
        next(e for e in ui.edits() if "模板调整要求" in e.Name).GetValuePattern().Value
        == ""
    )
    ui.click("添加栏目")
    ui.enter(-2, "补充事项")
    ui.press_last("应用")
    ui.expect("补充事项")
    ui.shot("format-added")
    ui.click("预览并确认")
    ui.expect("确认保存")
    ui.press_last("确认保存")
    ui.expect("今日工作内容")
    ui.click("自动填报")
    ui.click("核对自动计划")
    finish(
        "plan",
        dict(
            review=dict(
                title=doc["title"],
                parent=dict(id=2048, title="工单导出", type="用户情景"),
                identity=dict(name="项目经理"),
                area="交付",
                iteration="本周",
            ),
            document=doc,
            email="pm@example.invalid",
        ),
    )
    ui.expect("确认启用")
    ui.shot("schedule")
    assert not db.row("SELECT * FROM daily_profiles WHERE enabled=1")
    ui.press_last("确认启用")
    wait(lambda: db.row("SELECT * FROM daily_profiles WHERE enabled=1"))
    ui.expect("已开启自动填报")
    ui.shot("daily-enabled")
    ui.click("自动填报")
    ui.expect("暂停自动填报")
    assert ui.find("核对自动计划") is None
    ui.click("暂停自动填报")
    ui.press_last("确认暂停")
    wait(lambda: db.row("SELECT * FROM daily_profiles WHERE enabled=0"))
    ui.expect("今日工作内容")
    ui.click("填报记录")
    ui.expect("工单导出与校验")
    ui.shot("history")
    ui.click("技能共享")
    ui.expect("交付清单整理")
    ui.shot("skills")
    ui.click("交付清单整理")
    ui.expect("使用方法")
    ui.shot("skill-detail")
    ui.press_last("取消")
    ui.click("分享技能")
    ui.enter(-1, "https://github.com/example/skills/tree/main/notes")
    ui.press_last("生成预览")
    ui.expect("核对并分享")
    ui.shot("skill-preview")
    first = next(
        x
        for x in ui.nodes()
        if x.ControlTypeName == "ButtonControl" and x.Name.startswith("交付清单整理")
    )
    first.GetInvokePattern().Invoke()
    ui.expect("确认并执行")
    ui.press_last("确认并执行")
    wait(
        lambda: (
            db.row("SELECT count(*) n FROM shared_skills WHERE state='shared'")["n"]
            == 2
        )
    )
    assert not db.row("SELECT * FROM daily_jobs WHERE kind='submit'")
    print("native OK", flush=True)


def run(root, exe, out, only):
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    creds = {k: uuid4().hex for k in ("admin", "pm")}
    os.environ.update(
        AUTODEV_ENV="development",
        AUTODEV_ENV_FILE=str(root / "none"),
        AUTODEV_DATA_DIR=str(root / "db"),
        AUTODEV_WORKER_ENABLED="0",
        AUTODEV_REDIS_URL="",
        AUTODEV_SEED_DEMO="1",
        AUTODEV_ALLOWED_HOSTS="127.0.0.1",
        BOOTSTRAP_ADMIN_PASSWORD=creds["admin"],
        BOOTSTRAP_PM_PASSWORD=creds["pm"],
        SMTP_HOST="",
    )
    from app import db, main
    from app.services import shared_skills

    assert main.settings.data_dir == root / "db"

    def sample(url):
        return {**SAMPLE, "source": url.replace("/tree/", "/blob/") + "/SKILL.md"}

    with (
        audit["server"](main.app),
        patch.object(shared_skills, "result", side_effect=sample),
        patch("app.daily_api.Mailer.configured", return_value=True),
    ):
        audit["seed"](db, main)
        with db.transaction() as c:
            c.execute("UPDATE projects SET simulation_mode=0")
            c.execute(
                "INSERT OR REPLACE INTO story_credentials SELECT id,'DEMO','1','key','fixture',?,'test' FROM users WHERE role='pm'",
                (db.utc_now(),),
            )
        if only != "native":
            web(out, creds)
        else:
            import httpx

            with httpx.Client(base_url=BASE) as client:
                client.post(
                    "/api/auth/login", json=dict(username="pm", password=creds["pm"])
                ).raise_for_status()
                key = client.post("/api/shared-skills", json=dict(url=GITHUB)).json()[
                    "id"
                ]
                wait(
                    lambda: db.row("SELECT id FROM shared_skills WHERE state='preview'")
                )
                client.put(
                    "/api/shared-skills/" + key,
                    json={k: SAMPLE[k] for k in ("name", "description", "usage")},
                ).raise_for_status()
        if only != "web":
            with audit["launch"](root, exe, out) as ui:
                native(ui, db, creds["pm"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--only", choices=["web", "native"])
    opts = parser.parse_args()
    opts.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        run(Path(temp), opts.exe.resolve(), opts.out.resolve(), opts.only)
