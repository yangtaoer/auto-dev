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
from urllib.parse import urlsplit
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
resume_reply = threading.Event()
PENDING = [
    "发送单位签收后、归档前，通过哪个菜单继续查看和填报统计任务？",
    "哪些操作需要按当前岗位的权限控制？",
    "交接班后是否随当前岗位变化？",
    "发送单位是否只能查阅本单位的填报内容？",
    "多次填报时，是否允许修改或删除此前保存的填报记录？",
    "合并依据相同但目标字段内容不同时，如何展示？",
    "截止日期按所选时间还是当天结束时归档？",
]
ANSWERS = [
    "统计填报菜单", "发布任务、填写数据、撤销归档", "是", "是", "否", "按分号拼接", "按所选时间归档",
]


def chat(messages, tools, progress, deep):
    body = json.loads(messages[-1]["content"])
    progress("正在核对项目规则")
    if "在线统计" in body["最初需求"]:
        first = not body["历史对话"]
        reply = "已整理在线统计的填报流程和导出规则，还有几处业务细节需要确认。"
        if first:
            progress("正在整理需求与验收", reply)
        else:
            assert not deep and not body["尚待确认"]
            assert body["本轮确认的问答"] == [
                {"question": text, "answer": answer} for text, answer in zip(PENDING, ANSWERS)
            ]
        cards = [
            {"text": PENDING[0], "options": ["待填报任务", "在线统计列表"], "multiple": False},
            {"text": PENDING[1], "options": ["发布任务", "填写数据", "导出报表"], "multiple": True},
            *PENDING[2:],
        ]
        result = dict(
            title="完善在线统计填报和导出",
            background="在线统计需要支持多次填报、查询历史记录和按条件导出。",
            scope="拟定、发布、签收、归档四个阶段的统计任务。",
            checks=[
                "发送单位签收任务后才可以填报，未签收时禁止填报。",
                "截止前可多次保存，保留每次填报的历史记录。",
                "导出统计数据时，仅导出符合筛选条件的记录。",
                "到达截止时间后自动归档，归档后禁止继续填报。",
            ],
            reply=reply if first else "已将七项确认结果合并到需求草稿。",
            pending=cards if first else [],
        )
        if not first:
            result["checks"].extend(["通过统计填报菜单进入任务。", "合并列的不同内容按分号拼接。"])
    elif "查询时段" in body["本轮输入"]:
        result = dict(
            DOC, reply="需要确认时段。", question="从几点到几点？", options=[]
        )
    elif not body["历史对话"]:
        result = dict(
            DOC,
            scope="当前项目",
            reply="已识别为个人提醒设置。",
            question="哪些人可以看到这个开关？",
            dimension="client",
        )
    elif len(body["历史对话"]) == 2:
        progress("正在整理需求与验收", "已确认开关只对四川省调的发令端用户可见。")
        if not resume_reply.wait(timeout=45):
            raise AssertionError("Waiting turn did not resume")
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


def review(self, doc, epic_fields):
    if "首次立项" in doc["scope"]:
        if not epic_fields:
            raise intake_runner.NeedProjectFields()
        assert epic_fields == {
            "项目编号": "P-987",
            "项目类型": "预实施项目",
            "项目名称": PROJECT["name"],
        }
    else:
        assert epic_fields is None and self.personal
    return {
        "identity": {"id": "test", "name": "演示用户", "personal": self.personal},
        "feature": {
            "id": 1234,
            "title": "【四川省调网络发令】自动研发平台需求",
            "epic": {
                "id": 765,
                "title": "调度业务功能完善",
                "url": "https://example.org/765",
            },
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


def check_app(browser, url, folder, session, secret):
    """Exercise the same top-level navigation boundary as all three native shells."""
    page = browser.new_page(
        viewport={"width": 390, "height": 844},
        has_touch=True,
        is_mobile=True,
        locale="zh-CN",
        user_agent=(
            f"Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 Mobile/15E148 AutoDevNative/{main.app.version}"
            if browser.browser_type.name == "webkit"
            else f"Mozilla/5.0 (Linux; Android 13; wv) AutoDevNative/{main.app.version} AutoDevUpdater/1"
        ),
    )
    page.set_default_timeout(14000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def intercept(route):
        req = route.request
        if req.is_navigation_request() and urlsplit(req.url).path != "/mobile/":
            errors.append("Outside mobile workspace: " + urlsplit(req.url).path)
            return route.abort()
        if not req.url.startswith(url + "/"):
            return route.abort()
        return route.continue_()

    page.route("**/*", intercept)
    page.add_init_script(
        """Object.defineProperty(crypto,'randomUUID',{value:undefined})"""
    )

    def shot(name):
        page.screenshot(path=folder / ("app-" + name + ".png"), animations="disabled")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), name
        assert page.evaluate("""() => {
          const bar=document.querySelector('.app-tabbar');
          if(!bar || !bar.offsetHeight) return true;
          return bar.getBoundingClientRect().bottom <= innerHeight+1 &&
            [...bar.querySelectorAll('a')].every(a=>a.offsetWidth>=44) &&
            [...document.querySelectorAll('#actions,#composer')].every(el=>!el.offsetHeight ||
              el.getBoundingClientRect().bottom<=bar.getBoundingClientRect().top+1);
        }"""), name

    try:
        page.goto(url + "/mobile/?view=intake")
        page.locator("#login-form:visible").wait_for()
        page.context.add_cookies(
            [{"name": "autodev_session", "value": session, "url": url}]
        )
        page.goto(url + "/mobile/#home")
        assert page.locator(".app-tabbar a").count() == 3
        page.locator("#entry-intake").wait_for()
        shot("home")
        page.locator("#entry-intake").click()
        page.locator("#query:enabled").wait_for()
        assert page.locator("#qa-review-toggle").count() == 0
        page.goto(url + "/mobile/#home")
        page.locator("#entry-all").click()
        page.locator("#entry-requirements").click()
        page.locator("#send:enabled").wait_for()
        assert page.locator("#workbench").is_visible()
        shot("start")
        page.set_viewport_size({"width": 320, "height": 620})
        shot("small")
        page.locator("#mobilePat").click()
        page.locator("#pat-input:enabled").wait_for()
        assert page.input_value("#pat-input") == ""
        page.fill("#pat-input", secret)
        page.locator("#save-pat").click()
        page.locator("#personal-pat").wait_for(state="hidden")
        page.set_viewport_size({"width": 390, "height": 844})
        page.fill("#query", "四川省调网络发令增加 AVC 投退申请语音开关")
        page.set_input_files(
            "#attachments",
            {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"AVC"},
        )
        page.locator("#send").click()
        page.locator(".choice input").first.wait_for()
        assert "view=intake" in page.url and "draft=" in page.url
        assert "notes.txt" in page.locator("#dialogue").inner_text()
        page.locator("#customMark").click()
        page.fill("#query", "仅发令端可见，受令端不显示。")
        page.set_viewport_size({"width": 390, "height": 456})
        page.locator("body.qa-keyboard").wait_for(state="attached")
        shot("keyboard")
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#send").click()
        page.get_by_text("保留上次设置", exact=True).click()
        assert page.locator("#freeAnswer textarea").is_visible()
        shot("choice")
        page.locator("#send").click()
        page.locator("#reviewStory:visible").wait_for()
        shot("ready")
        page.locator("#reviewStory").click()
        page.locator("#create:enabled").wait_for()
        assert "本人 PAT" in page.locator("#inputs").inner_text()
        assert "#1234" in page.locator("#inputs").inner_text()
        page.locator(".patAction").click()
        page.locator("#pat-input:enabled").wait_for()
        page.fill("#pat-input", secret)
        with page.expect_response(
            lambda r: r.url.endswith("/jobs") and r.request.method == "POST"
        ):
            page.locator("#save-pat").click()
        page.locator("#create:enabled").wait_for()
        assert "本人 PAT" in page.locator("#inputs").inner_text()
        page.locator("#create").scroll_into_view_if_needed()
        shot("review")
        page.locator("#create").click()
        page.locator("#develop:visible").wait_for()
        assert "已创建 TFS #12345" in page.locator("#doc").inner_text()
        shot("created")
        page.reload()
        page.locator("#develop").click()
        page.locator("#submit-button:enabled").wait_for()
        assert page.input_value("#work-item") == "12345"
        assert db.row("SELECT count(*) n FROM request_intakes")["n"] == 0
        shot("prefill")
        page.locator("#submit [data-back]").click()
        page.locator("#tab-account").click()
        page.locator("#account [data-pat-open]").click()
        page.locator("#pat-input:enabled").wait_for()
        assert not errors, errors
        print(
            "app-only navigation, attachment, choices, keyboard, PAT, review and mock TFS handoff OK"
        )
    except BaseException:
        page.screenshot(path=folder / "app-failed.png", animations="disabled")
        print(errors, page.locator("body").inner_text()[-440:])
        raise
    finally:
        page.context.close()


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
            page.evaluate("document.fonts.ready")
            page.screenshot(path=folder / (name + ".png"), animations="disabled")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (
                name
            )

        try:
            page.locator("#send:enabled").wait_for()
            assert page.locator("#privacy,#examples,#project,#manual").count() == 0
            assert page.locator("#workbench").is_visible()
            assert page.locator("#welcome").inner_text().strip() == "这次想改什么？"
            assert page.locator(".little-orange .orange-avatar").evaluate(
                "el=>getComputedStyle(el).animationName.includes('orange-float')"
            )
            shot("01-start")
            page.set_viewport_size({"width": 390, "height": 844})
            shot("01-mobile")
            page.set_viewport_size({"width": 1586, "height": 992})
            assert not page.locator(".qa-history").is_visible()
            page.locator("#rail").click()
            assert page.locator(".qa-history").is_visible()
            page.locator("#rail").click()
            page.locator("#workbench").click()
            page.locator("#profile-trigger").click()
            page.locator("#profile-menu [data-pat-open]").click()
            page.locator("#pat-input:enabled").wait_for()
            assert (
                page.locator("#pat-link")
                .get_attribute("href")
                .endswith("/_usersSettings/tokens")
            )
            assert page.locator("#pat-form li").count() == 3
            shot("04-personal")
            secret = uuid4().hex
            page.fill("#pat-input", secret)
            page.locator("#save-pat").click()
            page.locator("#personal-pat").wait_for(state="hidden")
            assert page.locator("#pat-input").input_value() == ""
            assert page.locator("#open-analysis").count() == 0
            assert page.locator("#open-intake").get_attribute("href") == "/requirements"
            shot("00-home")
            page.locator("#open-request").click()
            page.locator("#request-intake").wait_for()
            page.locator(".task-type-choice.analysis").click()
            assert page.locator("#analysis-mode-note").is_visible()
            assert page.locator("#request-delivery-block").is_hidden()
            assert page.locator("[name=work_item_id]").evaluate("el=>el.required")
            page.locator(".task-type-choice.development").click()
            page.locator("#request-delivery-block").wait_for()
            assert not page.locator("[name=work_item_id]").evaluate("el=>el.required")
            shot("00-new")
            page.locator("#request-submit-button").click()
            page.wait_for_url("**/requirements")
            page.locator("#send:enabled").wait_for()
            page.fill("#query", "增加 AVC 投退申请语音开关")
            page.locator("#send").click()
            page.locator("#projectQuestion").wait_for()
            assert db.row("SELECT count(*) n FROM story_drafts")["n"] == 0
            shot("01-ask-project")
            page.fill("#query", "四川省调网络发令")
            page.locator("#send").click()
            page.get_by_text("哪些人可以看到这个开关？", exact=True).wait_for()
            assert (
                "增加 AVC 投退申请语音开关"
                in page.locator("#dialogue .userText").first.inner_text()
            )
            choices = page.locator('#answers input[type="radio"]')
            assert choices.count() == 3
            assert page.locator(".choice input:checked").count() == 0
            assert page.locator("#send").is_disabled()
            page.get_by_text("发令端", exact=True).click()
            page.get_by_text("受令端", exact=True).click()
            assert page.locator(".choice input:checked").count() == 1
            assert page.locator(".choice input:checked").input_value() == "受令端"
            page.locator("#customMark").click()
            assert page.input_value("#query") == ""
            assert page.locator("#query").evaluate("el=>el===document.activeElement")
            answer = "只给四川省调的发令端用户，受令端不显示。"
            page.fill("#query", answer)
            page.get_by_text("受令端", exact=True).click()
            page.locator("#customMark").click()
            assert page.input_value("#query") == answer
            page.locator("#query").press("Shift+Enter")
            assert page.input_value("#query").endswith("\n")
            page.locator("#query").press("Enter")
            page.locator("#partial:visible").wait_for()
            page.locator("#elapsed:not(:empty)").wait_for()
            assert page.locator("#live").inner_text() == "正在整理需求与验收"
            assert page.locator(".typingDots i").count() == 3
            assert page.locator("#stop").is_visible()
            assert page.locator("#query").is_disabled()
            assert page.locator("#dialogue .userText").last.inner_text() == answer
            shot("02-waiting")
            page.emulate_media(reduced_motion="reduce")
            assert page.locator(".typingDots i").first.evaluate(
                "el=>getComputedStyle(el).animationName==='none'"
            )
            page.emulate_media(reduced_motion="no-preference")
            page.reload()
            page.locator("#partial:visible").wait_for()
            assert page.locator("#dialogue .userText").last.inner_text() == answer
            resume_reply.set()
            page.get_by_text("保留上次设置", exact=True).click()
            assert page.locator("#live").count() == 0
            assert page.locator("#dialogue .userText").last.inner_text() == answer
            assert page.locator(".choice input:checked").input_value() == "保留上次设置"
            page.fill("#query", "自定义临时内容")
            assert page.locator("#customAnswer").is_checked()
            page.get_by_text("保留上次设置", exact=True).click()
            assert page.locator(".choice input:checked").input_value() == "保留上次设置"
            assert page.locator("#preview").is_disabled()
            shot("02-chat")
            assert not page.locator(".qa-history").is_visible()
            page.wait_for_function("!!window.AutoDevAppearance")
            page.locator("#open-appearance").click()
            page.locator(".appearance-dialog[open]").wait_for()
            assert page.locator("#currentQuestion").evaluate(
                "el=>getComputedStyle(el).fontSize==='16px'"
            )
            page.locator('label:has(input[name="font_size"][value="large"])').click()
            assert page.locator("#currentQuestion").evaluate(
                "el=>getComputedStyle(el).fontSize==='18px'"
            )
            page.locator('label:has(input[name="font_size"][value="normal"])').click()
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
                """document.querySelector('#sendForm').getBoundingClientRect().bottom<=innerHeight+1"""
            )
            shot("02-mobile")
            page.locator("#draftTab").click()
            shot("02-mobile-draft")
            page.locator("#chatTab").click()
            page.set_viewport_size({"width": 1366, "height": 768})
            page.route(
                "**/api/stories/*/jobs",
                lambda route: route.fulfill(status=409, json={"detail": "请重试"}),
                times=1,
            )
            page.get_by_role("button", name="确认", exact=True).click()
            page.locator("#notice:visible").wait_for()
            assert page.locator(".choice input:checked").input_value() == "保留上次设置"
            assert page.locator(".choice input").first.is_checked()
            assert page.locator("#live").count() == 0
            page.get_by_role("button", name="确认", exact=True).click()
            page.locator("#preview:enabled").wait_for()
            assert (
                page.locator("#dialogue .userText").last.inner_text() == "保留上次设置"
            )
            assert page.locator("#doc li").count() == 5
            page.locator("#edit").click()
            page.locator("#scope").fill(DOC["scope"] + " 其他声音不变。")
            page.get_by_text("保存修改").click()
            page.locator("#editor").wait_for(state="hidden")
            page.reload()
            page.get_by_text("其他声音不变。", exact=False).first.wait_for()
            page.locator("#preview").click()
            assert page.locator("#featureForm").count() == 0
            page.locator("#create:enabled").wait_for()
            assert "本人 PAT" in page.locator("#inputs").inner_text()
            assert "#1234" in page.locator("#inputs").inner_text()
            assert "#765" in page.locator("#inputs").inner_text()
            shot("03-review")
            page.set_viewport_size({"width": 390, "height": 844})
            shot("03-mobile")
            page.on("dialog", lambda d: d.accept())
            page.locator("#create").click()
            page.get_by_text("已创建 TFS #12345", exact=False).first.wait_for()
            created_url = page.url
            page.set_viewport_size({"width": 1366, "height": 768})
            page.locator("#develop").click()
            page.locator("#request-modal:visible").wait_for()
            assert page.locator("[name=work_item_id]").input_value() == "12345"
            assert page.locator("[name=task_type][value=development]").is_checked()
            assert db.row("SELECT count(*) n FROM request_intakes")["n"] == 0
            shot("03-develop")
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(url + "/mobile/#submit")
            page.locator("#submit-button:enabled").wait_for()
            page.locator("#submit-button").click()
            page.wait_for_url("**/mobile/?view=intake")
            page.goto(created_url + "&mobile=1")
            page.wait_for_url("**/mobile/?view=intake&draft=*")
            page.locator("#develop").click()
            page.locator("#submit-button:enabled").wait_for()
            assert page.input_value("#work-item") == "12345"
            assert db.row("SELECT count(*) n FROM request_intakes")["n"] == 0
            shot("03-mobile-develop")
            check_app(browser, url, folder, session, secret)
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
            page.locator("#pat-input:enabled").wait_for()
            assert "未配置" in page.locator("#pat-status").inner_text()
            page.locator("#pat-form footer [data-pat-close]").click()
            page.get_by_text("平台管理", exact=True).click()
            page.locator('button[data-view="users"]').click()
            page.locator("#users-table .edit-user").first.wait_for()
            assert secret not in page.locator("#users-table").inner_text()
            assert secret[-4:] in page.locator("#users-table").inner_text()
            shot("05-admin")
            page.fill("#user-search", "pm")
            assert page.locator("#users-table .edit-user").count() == 1
            page.select_option("#user-pat-filter", "false")
            assert page.locator("#users-table .edit-user").count() == 0
            page.locator("#clear-user-filters").click()
            assert page.locator("#users-table .edit-user").count() == 2
            if not page.locator('a.nav-item[href="/requirements"]').is_visible():
                page.get_by_text("研发交付", exact=True).click()
            page.locator('a.nav-item[href="/requirements"]').click()
            page.wait_for_url("**/requirements")
            page.locator("#query:enabled").wait_for()
            page.fill("#query", "管理员未提交的输入")
            page.locator("#qa-review-toggle").click()
            page.locator("#qa-review-turns .response").first.wait_for()
            assert page.locator("#work").is_hidden()
            assert page.locator("#qa-review #send,#qa-review #edit,#qa-review #create").count() == 0
            assert page.locator(".qa-review-readonly").is_visible()
            page.locator("#qa-review-search").fill("不存在的会话")
            page.get_by_text("没有匹配的会话。").wait_for()
            page.locator("#qa-review-search").fill("AVC")
            page.locator("#qa-review-turns .response").first.wait_for()
            page.locator("#qa-review-user").select_option(index=1)
            page.locator(".reviewSummary summary").first.click()
            shot("05-story-review")
            page.locator("#qa-review-toggle").click()
            assert page.input_value("#query") == "管理员未提交的输入"
            page.goto(url + "/project-qa")
            page.locator("#qa-review-toggle").click()
            page.get_by_text("暂无其他用户的问答记录。").wait_for()
            page.locator("#qa-review-toggle").click()
            assert page.locator("#qa-chat").is_visible()
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(url + "/mobile/#home")
            page.locator("#entry-intake").wait_for()
            shot("05-admin-home")
            page.locator("#entry-intake").click()
            page.locator("#query:enabled").wait_for()
            page.set_viewport_size({"width": 320, "height": 640})
            shot("05-admin-small")
            assert page.locator(".qa-top").evaluate("el => el.scrollWidth <= el.clientWidth")
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(url + "/mobile/#home")
            page.locator("#entry-all").click()
            page.locator("#entry-story-review").click()
            page.locator(".qa-review-item").first.wait_for()
            shot("05-review-list")
            page.locator(".qa-review-item").first.click()
            page.locator("#qa-review-turns .response").first.wait_for()
            shot("05-review-detail")
            page.locator("#qa-review-back").click()
            assert page.locator(".qa-review-item").first.is_visible()
            page.set_viewport_size({"width": 1366, "height": 768})
            page.goto(url + "/")
            page.locator("#open-intake").click()
            page.locator("#query:enabled").wait_for()
            page.fill("#query", "四川省调网络发令增加 AVC 投退申请语音开关")
            page.locator("#send").click()
            page.get_by_text("哪些人可以看到这个开关？", exact=True).wait_for()
            assert not page.locator("#projectQuestion").is_visible()
            resume_reply.clear()
            page.get_by_text("发令端", exact=True).click()
            page.locator("#send").click()
            page.locator("#partial:visible").wait_for()
            page.locator("#stop").click()
            page.locator("#query:enabled").wait_for()
            assert page.locator("#live").count() == 0
            assert page.locator(".choice input:checked").input_value() == "发令端"
            assert page.locator(".choice input").first.is_checked()
            resume_reply.set()
            page.locator("#quickNew").click()
            page.set_viewport_size({"width": 360, "height": 740})
            page.fill("#query", "四川省调网络发令调整查询时段")
            page.locator("#send").click()
            page.get_by_text("从几点到几点？", exact=True).wait_for()
            assert not page.locator(".choice").count()
            page.fill("#query", "上午八点至下午六点")
            page.locator("#send").click()
            page.locator(".choice input").first.wait_for()
            assert (
                page.locator("#dialogue .userText").last.inner_text()
                == "上午八点至下午六点"
            )
            assert page.locator("#preview").is_disabled()
            assert page.locator("#sendForm .bar button:visible").all_inner_texts() == ["确认"]
            page.locator("#draftTab").click()
            page.locator("#edit").click()
            page.fill("#scope", "首次立项，重新登录后保留上次设置。")
            page.locator("#resolved").check()
            page.get_by_text("保存修改").click()
            page.locator("#preview:enabled").click()
            page.locator("#epicDialog[open]").wait_for()
            page.locator('#epicForm [name="项目编号"]').fill("P-987")
            page.locator('#epicForm [name="项目类型"]').fill("预实施项目")
            page.locator('#epicForm [type="submit"]').click()
            page.locator("#create:enabled").wait_for()
            assert "#1234" in page.locator("#inputs").inner_text()
            page.set_viewport_size({"width": 1440, "height": 900})
            page.locator("#quickNew").click()
            page.fill(
                "#query", "四川省调网络发令在线统计需要支持填报、查看和合并导出。"
            )
            page.locator("#send").click()
            page.get_by_text(PENDING[0], exact=True).wait_for()
            assert page.locator("#badge").inner_text() == "7 项待确认"
            assert page.locator(".pendingItem").count() == 7
            assert page.locator("#composer").get_attribute("data-depth") == "3"
            assert page.locator("#remaining").inner_text() == "剩余 7 张待确认"
            assert page.locator("#prevCard").is_disabled()
            assert page.locator(".singleTag").inner_text() == "单选"
            assert page.locator("#customAnswer").get_attribute("type") == "radio"
            page.fill("#query", "已签收任务菜单")
            count = db.row("SELECT count(*) n FROM story_jobs")["n"]
            assert page.locator("#sendForm .bar button:visible").all_inner_texts() == ["确认"]
            page.locator("#send").click()
            assert page.locator("#remaining").inner_text() == "剩余 6 张待确认"
            assert page.locator("#badge").inner_text() == "6 项待确认"
            assert page.locator("#cardProgress").get_attribute("aria-valuenow") == "1"
            assert page.locator("#send").is_disabled()
            assert page.locator("#currentQuestion").inner_text() == PENDING[1]
            assert page.input_value("#query") == ""
            assert page.locator(".singleTag").inner_text() == "多选"
            assert page.locator('#answers input[type="checkbox"]').count() == 4
            page.locator("#presets label").nth(0).click()
            page.locator("#presets label").nth(1).click()
            page.locator("#query").fill("撤销归档")
            assert page.locator("#answers input:checked").count() == 3
            assert not page.locator("#attach").is_visible()
            assert not page.locator("#research").is_visible()
            assert not page.locator("#files").is_visible()
            page.wait_for_timeout(300)
            shot("07-multiple")
            width = page.locator("#chat").bounding_box()["width"]
            page.locator("#collapsePaper").click()
            assert not page.locator("#paper").is_visible()
            assert page.locator("#chat").bounding_box()["width"] > width + 200
            shot("07-wide")
            assert page.evaluate("""() => {
                document.getElementById('nextCard').click();
                return document.getElementById('cardBody').getAnimations().length>0;
            }""")
            assert page.locator("#currentQuestion").inner_text() == PENDING[2]
            page.wait_for_timeout(320)
            page.emulate_media(reduced_motion="reduce")
            page.locator("#prevCard").click()
            assert page.locator("#cardBody").evaluate("el=>el.getAnimations().length===0")
            page.emulate_media(reduced_motion="no-preference")
            assert page.locator("#query").input_value() == "撤销归档"
            assert page.locator("#answers input:checked").count() == 3
            assert db.row("SELECT count(*) n FROM story_jobs")["n"] == count
            page.reload()
            page.locator(".showPending").wait_for()
            assert page.locator("#currentQuestion").inner_text() == PENDING[1]
            assert page.locator("#answers input:checked").count() == 3
            assert page.locator("#draftTab").text_content() == "需求草稿 (6)"
            assert page.locator("#expandPaper").is_visible()
            page.locator("#expandPaper").click()
            assert page.locator("#paper").is_visible()
            page.locator("#collapsePaper").click()
            page.locator(".showPending").click()
            assert page.locator("#paper").is_visible()
            page.locator("#badge").click()
            page.locator(".pendingItem").first.click()
            assert page.input_value("#query") == "已签收任务菜单"
            page.fill("#query", ANSWERS[0])
            assert page.locator("#remaining").inner_text() == "剩余 7 张待确认"
            page.locator("#send").click()
            assert page.locator("#answers input:checked").count() == 3
            page.locator(".pendingItem").nth(3).click()
            assert page.locator("#currentQuestion").inner_text() == PENDING[3]
            page.locator(".choice input").first.click()
            shot("07-pending")
            page.locator("#send").click()
            assert page.locator("#currentQuestion").inner_text() == PENDING[4]
            assert page.locator("#badge").inner_text() == "5 项待确认"
            assert page.locator("#preview").is_disabled()
            assert page.locator("#cardProgress").get_attribute("aria-valuenow") == "2"
            assert page.locator("#cardProgress").get_attribute("aria-valuemax") == "7"
            assert db.row("SELECT count(*) n FROM story_jobs")["n"] == count
            page.locator("#edit").click()
            page.locator("#editReference summary").click()
            assert ANSWERS[0] in page.locator("#editReference").inner_text()
            assert page.locator("#checkLines div").count() == 4
            page.fill("#title", "【四川省调网络发令】新增在线统计模块，支持动态表单、任务签收、多次填报、统计导出及自动归档")
            page.fill("#background", "参照现有调度通知功能，新增在线统计模块，满足调度业务中的统计任务拟定、发布、签收、持续填报、数据汇总导出及到期自动归档的需求。")
            page.fill("#scope", "适用于现有网络发令系统，包含自定义指标存储、编号生成、菜单与权限、任务发布、单位填报、历史记录修改与删除、数据查询、筛选导出及自动归档。支持主网和配网独立统计。")
            criteria = [
                "创建任务时沿用已有编号规则，业务编号前缀使用“在线统计”。",
                "通过“拟定中”菜单进入任务拟定页面，支持新建、编辑和保存草稿。",
                "拟定时先确定统计对象、起止时间及接收单位，校验通过后允许发布。",
                "统计字段可设置名称、类型、是否必填及默认值，支持调整展示顺序。",
                "对发布前已删除的统计字段不展示、不填报、不导出，保留已发布历史任务的原字段。",
                "任务发布后向发送单位显示待签收提醒。",
                "发送单位签收后，通过统计填报菜单继续查看和填报。",
                "同一统计任务允许多次填报，系统保留每次独立的填报记录。",
                "按当前岗位限制发布、填报和导出操作。",
                "交接班后按新岗位的业务范围重新加载任务列表。",
                "查询支持按日期、任务状态和发送单位进行筛选。",
                "导出时只显示符合筛选条件的记录，包括其他分页中的匹配项。",
                "多个字段作为合并依据时，只有所有选中字段的值均相同，才允许合并为一条记录。",
                "合并后去掉相同内容，剩余内容按分号拼接。",
                "到达所选截止时间时自动归档，已归档任务仅可查阅，不再接受新增填报。",
            ]
            page.fill("#checks", "\n".join(criteria))
            assert page.locator("#checksCount").inner_text() == "15 / 40 项"
            page.locator("#editReference summary").click()
            page.locator("#checks").evaluate("el=>el.scrollTop=0")
            assert page.locator("#editor").bounding_box()["width"] > 1150
            assert page.locator("#checks").bounding_box()["height"] > 460
            shot("08-editor")
            page.locator("#expandEditor").click()
            assert page.locator("#editor").bounding_box()["width"] >= 1439
            assert page.locator("#checks").input_value() == "\n".join(criteria)
            page.locator("#editReference summary").click()
            shot("08-editor-full")
            page.locator("#expandEditor").click()
            page.set_viewport_size({"width": 390, "height": 844})
            page.locator("#editReference summary").click()
            page.locator("#editBody").evaluate("el=>el.scrollTop=0")
            shot("08-editor-mobile")
            page.locator("#checks").scroll_into_view_if_needed()
            shot("08-editor-mobile-checks")
            page.locator("#editor .editorFooter [data-close]").click()
            assert page.locator("#cardProgress").get_attribute("aria-valuenow") == "2"
            page.set_viewport_size({"width": 390, "height": 844})
            page.locator(".showPending").click()
            page.locator(".pendingItem").nth(1).click()
            assert page.locator("#answers input:checked").count() == 3
            page.wait_for_timeout(300)
            shot("07-mobile-multiple")
            page.set_viewport_size({"width": 320, "height": 580})
            assert page.locator("#cardProgress").bounding_box()["width"] > 50
            page.locator("#freeAnswer").scroll_into_view_if_needed()
            shot("07-small-multiple")
            page.set_viewport_size({"width": 390, "height": 844})
            page.locator("#send").click()
            assert page.locator("#remaining").inner_text() == "剩余 4 张待确认"
            page.locator("#presets label").first.click()
            page.locator("#send").click()
            assert page.locator("#currentQuestion").inner_text() == PENDING[4]
            page.locator("#presets label").last.click()
            page.locator("#send").click()
            page.fill("#query", ANSWERS[5])
            page.locator("#send").click()
            page.locator(".showPending").click()
            shot("07-mobile-list")
            page.locator(".pendingItem").last.click()
            assert page.locator("#currentQuestion").inner_text() == PENDING[-1]
            assert page.locator("#nextCard").is_disabled()
            shot("07-mobile-answer")
            assert db.row("SELECT count(*) n FROM story_jobs")["n"] == count
            assert page.locator("#remaining").inner_text() == "剩余 1 张待确认"
            page.fill("#query", ANSWERS[-1])
            with page.expect_request("**/api/stories/*/jobs") as sent:
                page.locator("#send").click()
            payload = sent.value.post_data_json
            assert payload["kind"] == "ask" and "pending_index" not in payload
            assert payload["pending_answers"] == [
                {"index": i, "answer": value} for i, value in enumerate(ANSWERS)
            ]
            page.get_by_text("已将七项确认结果合并到需求草稿。", exact=True).wait_for()
            assert db.row("SELECT count(*) n FROM story_jobs")["n"] == count + 1
            assert not page.locator("#cardHead").is_visible()
            page.locator(".batchAnswers summary").click()
            assert ANSWERS[1] in page.locator(".batchAnswers").inner_text()
            assert page.locator("#research").is_visible()
            page.get_by_role("button", name="深入核实").press("Space")
            assert page.locator("#research").get_attribute("aria-pressed") == "true"
            page.locator("#draftTab").click()
            assert "按分号拼接" in page.locator("#doc").inner_text()
            assert page.locator("#preview").is_enabled()
            assert not errors, errors
            print(
                "cards, single/multiple choices, free text, collapse, animation, waiting, stop, reload, font sizes, desktop and mobile, SSE, runner, mock creation OK"
            )
        except BaseException:
            shot("failed")
            print(errors, page.locator("body").inner_text()[-650:])
            raise
        finally:
            resume_reply.set()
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
                intake_runner.StoryParents, "ensure", return_value={"id": 1234}
            ),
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
