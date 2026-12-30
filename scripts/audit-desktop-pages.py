"""Native screen inventory and paired browser captures. Only a loopback fixture is accepted.
Use with the same Windows environment as check-windows-workspace.py, plus Playwright.
Starts a disposable controller with no workers, mail server or external accounts.
"""

from pathlib import Path
from uuid import uuid4
import argparse
import ctypes
from ctypes.wintypes import RECT
import json
import os
import runpy
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
suite = runpy.run_path(str(ROOT / "scripts/check-windows-workspace.py"))
launch, server, wait = [suite[k] for k in ("launch", "server", "wait")]
BASE = "http://127.0.0.1:28941"


# Each key is an actual navigation target, including both roles of shared renderers.
# Keep the coverage check independent from the screenshot filenames on disk.
SCREENS = {
    "任务总览": "home",
    "交付记录": "records",
    "识别项目": "intake",
    "任务详情": "task",
    "验收反馈": "accept",
    "系统发版": "release",
    "发版详情": "release-detail",
    "需求助手": "story-list",
    "需求草稿": "story",
    "需求审阅": "story-review",
    "审阅草稿": "story-review-detail",
    "系统问答": "qa",
    "项目会话": "chat",
    "问答审阅": "qa-review",
    "每日填报": "daily",
    "技能共享": "skills",
    "填报历史": "history",
    "创意工坊": "workshop",
    "主题外观": "themes",
    "主题排行": "rank",
    "作品详情": "design",
    "自主项目": "projects",
    "项目信息": "project",
    "项目经验": "experience",
    "经验详情": "experience-detail",
    "统计看板": "analytics",
    "账号管理": "users",
    "研发设置": "models",
    "语音音色": "voice-settings",
    "个人 PAT": "pat",
    "实时输出": "watch",
    "下载中心": "downloads",
    "桌面设置": "settings",
}
VARIANTS = {
    "login",
    "upgrade",
    "preview",
    "image",
    "admin-home",
    "admin-records",
    "support",
    "support-project",
    "qa-review-detail",
    "delivered",
    "follow",  # The follow-up conversation is a section of the task detail view.
    "daily-new",
    "job",
    "daily-template",
    "trend-day",
}


def seed(db, main):
    with db.transaction() as c:
        c.execute("UPDATE projects SET runner_id='DEMO'")
    project = db.row("SELECT * FROM projects ORDER BY id LIMIT 1")
    uid = db.row("SELECT id FROM users WHERE role='pm'")["id"]
    rid = project["runner_id"]
    now = db.utc_now()
    chat = str(uuid4())
    release = str(uuid4())
    tasks = {}
    for no, title, state, pct in [
        (2044, "补充日志检索条件", "failed", 25),
        (2045, "新增批量导入校验", "delivered", 100),
        (2046, "导出清单按项目归档", "delivered", 100),
        (2047, "修复审批单附件预览", "waiting_input", 65),
        (2048, "调整工单查询和导出字段", "developing", 41),
    ]:
        tasks[no] = db.create_delivery_request(project, uid, no, "local_package", [])
        with db.transaction() as c:
            c.execute(
                "UPDATE delivery_requests SET title=?,status=?,progress=? WHERE id=?",
                (title, state, pct, tasks[no]),
            )
    main.project_learning.ensure_acceptance(
        tasks[2046], ["导出按项目分组", "清单可按编号查找"]
    )
    with db.transaction() as c:
        c.execute("UPDATE users SET display_name='陈明' WHERE role='pm'")
        c.execute("UPDATE users SET display_name='林舟' WHERE role='admin'")
        c.execute(
            "INSERT INTO runners(runner_id,hostname,version,last_seen_at) VALUES(?,?,?,?)",
            (rid, "DEMO", main.app.version, now),
        )
        current = main.model_settings.current()
        available = {
            "model": current["model"],
            "efforts": [current["effort"], "medium"],
            "service_tiers": ["default", "priority"],
        }
        c.execute(
            "UPDATE runners SET detail=?",
            (json.dumps({"codex_usage": {"models": [available]}}),),
        )
        c.execute(
            """INSERT INTO system_releases(id,project_id,project_name,requester_id,runner_id,
                  simulation_mode,plan,status,stage,created_at,completed_at,output)
                  VALUES(?,?,?,?,?,1,?,'succeeded',?,?,?,?)""",
            (
                release,
                project["id"],
                "示例系统构建",
                uid,
                rid,
                json.dumps(
                    dict(
                        branches=["dev"],
                        test_definitions=[],
                        tfs_auto_deploy=False,
                        component="前端",
                        pipeline_name="交付构建",
                    )
                ),
                "构建完成",
                now,
                now,
                json.dumps([dict(message="示例构建已完成", created_at=now)]),
            ),
        )
        c.execute(
            """INSERT OR REPLACE INTO project_experiences(request_id,project_id,work_item_id,title,
                  status,scope_summary,implementation_summary,content,search_text,created_at,updated_at)
                  VALUES(?,?,2046,'清单归档规则','verified','按项目交付',
                  '核对清单与目标目录','{}','清单归档规则',?,?)""",
            (tasks[2046], project["id"], now, now),
        )
        c.execute(
            """INSERT INTO request_followups(id,request_id,actor_id,runner_id,question,answer,
                  status,idempotency_key,model_config,created_at,updated_at)
                  VALUES(?,?,?,?,'如何核对清单？','先核对项目，再核对编号及文件名。','completed',?,'{}',?,?)""",
            (str(uuid4()), tasks[2046], uid, rid, str(uuid4()), now, now),
        )
        c.execute(
            """INSERT INTO project_qa_conversations(id,owner_id,title,project_key,created_at,updated_at)
                  VALUES(?,?,'交付文件说明',?,?,?)""",
            (chat, uid, project["project_key"], now, now),
        )
        c.execute(
            """INSERT INTO project_qa_turns(id,conversation_id,runner_id,question,mode,status,answer,
                  model_config,created_at,updated_at) VALUES(?,?,?,'项目交付需要哪些步骤？','answer',
                  'completed','先确认范围，再完成代码审查与构建。最后核对交付清单。','{}',?,?)""",
            (str(uuid4()), chat, rid, now, now),
        )
        c.execute(
            "UPDATE delivery_requests SET supplement_requests=? WHERE id=?",
            (
                json.dumps([{"id": "sample", "question": "哪些附件需要提供预览？"}]),
                tasks[2047],
            ),
        )
    image = main.settings.delivery_dir / "example.png"
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes((ROOT / "app/static/brand/autodev-mark.png").read_bytes())
    db.add_artifact(tasks[2046], "business_logic_diagram", image.name, str(image))
    doc = main.settings.delivery_dir / "checklist.txt"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(
        "交付清单\n2046    按项目归档\n2048    查询与导出字段", encoding="utf8"
    )
    db.add_artifact(tasks[2046], "analysis_report", doc.name, str(doc))
    return dict(
        project=project["name"],
        task=tasks[2048],
        done=tasks[2046],
        release=release,
        chat=chat,
    )


def responsive_shots(ui, key):
    """Capture real resizes of a live Slint window. Restore it before the next action."""
    if key not in set(SCREENS.values()) | {
        "login", "admin-home", "submit", "admin-filters", "daily-profile",
        "daily-template", "user-new", "upgrade", "qa-review-detail", "skills-new",
    }:
        return
    from PIL import ImageGrab

    hwnd = ctypes.c_void_p(ui.handle)
    win = suite["win"]
    standard = ImageGrab.grab(window=ui.handle).size
    rect = RECT()
    assert win.GetWindowRect(hwnd, ctypes.byref(rect))
    border = rect.right - rect.left - standard[0], rect.bottom - rect.top - standard[1]

    def resize(w, h):
        assert win.SetWindowPos(hwnd, 0, 0, 0, w + border[0], h + border[1], 0x16)
        wait(lambda: ImageGrab.grab(window=ui.handle).size == (w, h))
        time.sleep(0.28)

    try:
        for name, width, height in (("small", 820, 560), ("wide", 1600, 960)):
            resize(width, height)
            target = ui.folder / name
            target.mkdir(exist_ok=True)
            image = ImageGrab.grab(window=ui.handle)
            assert image.size == (width, height)
            assert image.getcolors(maxcolors=24) is None
            image.save(target / (key + ".png"))
    finally:
        resize(*standard)

def review(ui, role, password, ids, db, captured):
    def shot(key, marker=None):
        if marker:
            ui.expect(marker)
        time.sleep(0.28)
        assert not ui.has("请求失败") and not ui.has("无法读取页面"), key
        assert not ui.read_tree(lambda nodes: any(node.ControlTypeName=="TabItemControl" for node in nodes)), key
        ui.shot(key)
        if args.layouts:
            responsive_shots(ui, key)
        captured.add(key)
        print("  native", key, flush=True)

    def visit(key, entry, marker=None):
        ui.click(entry)
        shot(key, marker)

    def preview(key, entry, marker="取消"):
        visit(key, entry, marker)
        ui.press_last("取消")

    if role == "pm":
        shot("login", "在此电脑保持登录")
    ui.enter(0, role)
    ui.enter(1, password)
    ui.click("进入工作台")
    ui.expect("调整工单查询和导出字段")
    shot("home" if role == "pm" else "admin-home")
    if role == "admin":
        visit("admin-records", "交付记录", "查询全部记录")
        preview("admin-filters", "查询全部记录", "发起人")
        visit("projects", "自主项目", "已启用项目")
        visit("project", ids["project"])
        visit("experience", "项目经验", "筛选经验")
        preview("experience-filter", "筛选经验")
        visit("experience-detail", "清单归档规则", "调整状态")
        preview("experience-state", "调整状态")
        visit("analytics", "统计看板", "按日趋势")
        bars = [
            node
            for node in ui.nodes()
            if node.ControlTypeName == "ButtonControl"
            and " 新增 " in node.Name
            and " 失败 " in node.Name
        ]
        assert len(bars) == 14, len(bars)
        bars[0].GetInvokePattern().Invoke()
        shot("trend-day", bars[0].Name.split()[0])
        visit("users", "账号管理", "新增账号")
        preview("user-filter", "筛选账号")
        preview("user-new", "新增账号")
        preview("user-edit", "陈明")
        visit("models", "研发设置", "当前配置")
        from app import main

        preview("model-options", main.model_settings.current()["model"])
        visit("voice-settings", "语音音色", "于小云")
        visit("admin-stories", "需求助手", "审阅对话")
        visit("story-review", "审阅对话", "管理员只读审阅")
        preview("story-filter", "筛选")
        visit("story-review-detail", "【", "只读")
        assert (
            not ui.find("发送") and not ui.find("添加附件") and not ui.find("编辑草稿")
        )
        visit("admin-qa", "系统问答", "审阅对话")
        visit("qa-review", "审阅对话", "管理员只读审阅")
        preview("qa-filter", "筛选")
        visit("qa-review-detail", "交付文件说明", "管理员只读审阅")
        assert (
            not ui.find("发送")
            and not ui.find("上传附件")
            and not ui.find("重命名与分组")
        )
        return
    visit("runners", "执行器", "执行器状态")
    ui.press_last("关闭")
    visit("recent", "最近任务", "导出清单按项目归档")
    visit("task", "#2048", "验收反馈")
    visit("watch", "实时输出", "离开本页")
    visit("records", "交付记录", "查询全部记录")
    preview("filters", "查询全部记录")
    ui.click("#2047")
    ui.expect("补充信息")
    preview("supplement", "补充信息")
    ui.click("交付记录")
    visit("delivered", "#2046", "需求追问")
    ui.click("交付结果")
    visit("preview", "checklist.txt")
    ui.press_last("关闭")
    visit("image", "example.png", "关闭预览")
    ui.click("关闭预览")
    visit("follow", "需求追问", "先核对项目")
    ui.click("交付记录")
    ui.click("#2046")
    visit("accept", "验收反馈", "当前状态")
    preview("accept-form", "整体验收")
    preview("accept-preview", "分析反馈")
    visit("release", "系统发版", "示例系统构建")
    visit("release-detail", "示例系统构建", "构建完成")
    ui.click("发起任务")
    shot("submit", "前往需求助手")
    ui.press_last("问题分析")
    shot("analysis", "问题分析报告")
    ui.press_last("自主研发")
    ui.enter(-1, "330291")
    visit("intake", "提交任务", "项目识别  #330291")
    ui.click("发起任务")
    visit("story-list", "前往需求助手", "新建需求")
    preview("story-identify", "识别项目")
    visit("story-new", "新建需求", "创建草稿")
    ui.click("创建草稿")
    visit("story-edit", "编辑草稿", "保存")
    for i, value in enumerate(
        ["导出字段核对", "导出清单需要按栏目显示", "项目交付列表", "列名显示正确"], 1
    ):
        ui.enter(i - 5, value)
    ui.press_last("保存")
    wait(
        lambda: db.row("SELECT id FROM story_drafts WHERE title LIKE '%导出字段核对%'")
    )
    shot("story", "导出字段核对")
    assert not any(node.ControlTypeName=="TabItemControl" for node in ui.nodes())
    ui.expect("返回上一页")
    editor = next(e for e in ui.edits() if "需求描述或补充内容" in e.Name)
    editor.GetValuePattern().SetValue("还需要补充自动化验收条件")
    shot("story-dialog", "调研")
    preview("story-import", "导入 TFS")
    preview("story-check", "核对创建")
    visit("qa", "系统问答", "交付文件说明")
    preview("qa-group", "新建分组")
    preview("qa-new", "新建会话")
    preview("qa-search", "搜索会话")
    visit("chat", "交付文件说明", "上传附件")
    editor = next(e for e in ui.edits() if "问题或绘图描述" in e.Name)
    editor.GetValuePattern().SetValue("还有哪些注意事项？")
    shot("question", "生成图片")
    preview("qa-edit", "重命名与分组")
    visit("daily-new", "每日填报", "设置工作身份")
    shot("daily-profile", "工时")
    ui.click("保存设置")
    ui.expect("今日工作内容")
    editor=next(e for e in ui.edits() if "原始工作记录" in e.Name)
    editor.GetValuePattern().SetValue("完成交付字段与测试记录核对")
    ui.click("保存草稿")
    shot("daily","已保存")
    shot("daily-edit","整理结果")
    visit("history", "填报记录", "筛选记录")
    preview("month", "筛选记录")
    ui.click("每日填报")
    visit("daily-template","我的模板","AI 解析模板")
    editor=next(e for e in ui.edits() if "模板调整要求" in e.Name)
    editor.GetValuePattern().SetValue("将记录分为进度和明日计划两栏")
    visit("job", "发送调整", "刷新进度")
    visit("skills","技能共享","分享技能")
    preview("skills-new","分享技能","生成预览")
    visit("workshop", "创意工坊", "新建作品")
    shot("workshop-mail","接收公开壁纸推荐邮件")
    visit("rank","使用排行","启用次数")
    visit("usage-history","我的记录","接收公开壁纸推荐邮件")
    visit("public-themes","公共壁纸","接收公开壁纸推荐邮件")
    ui.click("个人设计")
    visit("workshop-new","新建作品","作品名称")
    next(e for e in ui.edits() if e.Name=="作品名称").GetValuePattern().SetValue("春日工作台")
    ui.press_last("保存草稿")
    shot("design","设计对话")
    next(e for e in ui.edits() if e.Name=="设计或制作意见").GetValuePattern().SetValue("保留浅绿色的花园与水光，给待处理任务增加暖色提示。")
    shot("design-prompt","发送意见")
    visit("themes","系统自带","薄荷花园")
    visit("theme-edit","月下庭院","恢复原样")
    ui.click("恢复原样")
    visit("settings", "设置", "声音与提醒")
    visit("upgrade", "在线升级", "关闭升级窗口")
    ui.press_last("关闭升级窗口")
    visit("keys", "快捷键")
    ui.press_last("关闭")
    visit("pat", "个人 TFS 凭据", "执行器公钥")
    visit("downloads", "下载", "本次启动")
    ui.click("任务总览")
    visit("support", "支持项目", "已启用项目")
    visit("support-project", ids["project"])
    ui.click("个人账户")
    visit("logout", "退出登录", "取消")
    ui.press_last("取消")


def browser_audit(creds, ids, db, out, main):
    from playwright.sync_api import sync_playwright
    from urllib.parse import urlparse

    checked = []
    errors = []

    def shot(name, marker=None):
        if marker:
            page.locator(marker).first.wait_for(state="visible", timeout=6000)
        page.wait_for_timeout(450)
        assert page.url.startswith(BASE)
        assert not page.locator(".motion-horizon,[data-ribbon]").count()
        assert not page.evaluate("""() => document.getAnimations()
          .some(a=> /ribbon|horizon|wave/i.test(a.animationName || ''))""")
        page.screenshot(path=out / ("web-" + name + ".png"))
        assert name not in checked, name
        checked.append(name)
        print("  web", name, flush=True)

    def go(path="/"):
        page.goto(BASE + path, wait_until="domcontentloaded")
        page.wait_for_timeout(330)

    def tap(selector):
        page.locator(selector).first.click(timeout=4500)

    def nav(name, view, marker=None):
        target = page.locator(f'.nav-item[data-view="{view}"]').first
        if not target.is_visible():
            target.evaluate(
                "n=>{if(n.closest('details'))n.closest('details').open=true}"
            )
        target.click()
        shot(name, marker or "#view-" + view + ".active")

    def attempt(name, callback):
        try:
            callback()
        except Exception as exc:
            print("  CHECK", name, str(exc)[:140], flush=True)
            errors.append(name)
            page.screenshot(path=out / f"check-{name}.png")

    def enter(who):
        go("/login")
        if who == "pm":
            shot("login", "#login-password")
        page.locator("input[name=username]").fill(who)
        page.locator("#login-password").fill(creds[who])
        tap("#login-form button[type=submit]")
        page.locator("#open-request").wait_for(timeout=10000)
        shot("home" if who == "pm" else "admin-home", "#active-pipeline")
        assert page.locator(".nav-item[data-view=users]").count() == int(who == "admin")

    def qa():
        go("/project-qa")
        shot("qa", "#qa-question")
        tap("#qa-toggle-history")
        tap("[data-qa-history-key='" + ids["chat"] + "']")
        shot("chat", "#qa-turns")

    def story():
        go("/requirements")
        shot("story-list", "#query")
        tap("#rail")
        page.locator("#history").get_by_text("导出字段核对", exact=False).first.click()
        shot("story", "#paper")
        tap("#edit")
        shot("story-edit", "#editor")

    def dashboard():
        tap("#dashboard-recent summary")
        shot("recent")
        tap("#open-request")
        shot("submit", "#request-modal")
        tap("#request-modal .task-type-choice.analysis")
        shot("analysis")
        tap("#request-modal .modal-close")

    def detail():
        go()
        page.evaluate("id=>openDetail(id)", ids["task"])
        shot("task", "#detail-drawer.open")
        page.evaluate("closeDetail()")
        page.evaluate("id=>openDetail(id,'delivery')", ids["done"])
        shot("delivered", "#detail-drawer.open")
        tap("#detail-drawer .artifact-text-preview-trigger")
        shot("preview", "#text-artifact-preview")
        tap("#close-text-artifact-preview")
        tap("#detail-drawer .artifact-diagram-link")
        shot("image", "#artifact-preview")
        tap("#close-artifact-preview")
        tap("#task-tab-followup")
        shot("follow", "#task-followup-mount")
        tap("#task-tab-acceptance")
        shot("accept", "#task-acceptance-mount")

    def intake():
        go()
        i = db.row("SELECT id FROM request_intakes WHERE work_item_id=330291")
        page.evaluate("id=>{openRoutingDetail(id,330291);}", i["id"])
        shot("intake", "#detail-drawer.open")

    def watch():
        go()
        page.evaluate("id=>openDetail(id)", ids["task"])
        page.evaluate("id=>{openDevCoreStream(id,2048);}", ids["task"])
        shot("watch", "#devcore-stream-panel.open")

    def releases():
        go()
        nav("records", "requests", "#record-filters")
        nav("release", "system-releases", "[data-release-row]")
        tap("[data-release-action=detail]")
        shot("release-detail", "#system-release-detail")

    def daily():
        go()
        nav("daily", "daily", "#dy-day")
        tap("[data-dtab=history]")
        shot("history")
        tap("[data-dtab=today]")
        tap("#dy-settings")
        shot("daily-profile", "#dy-task-settings")
        tap("#dy-setup-template")
        shot("daily-template", "#dy-template")

    def skills():
        go()
        nav("skills","skills","#skill-add")
        tap(".rail-toggle")
        shot("icons","body.rail-small")
        tap(".rail-toggle")

    def workshop():
        go()
        nav("workshop", "workshop", "[data-studio-create]")
        tap("[data-design]")
        shot("design", ".studio-content")
        tap("[data-studio-tab=ranking]")
        shot("rank", ".studio-content")
        tap("[data-studio-create]")
        shot("workshop-new")

    def personal():
        go()
        tap("#open-appearance")
        shot("themes")
        go()
        tap("#profile-trigger")
        tap("#profile-menu [data-pat-open]")
        shot("pat", "#personal-pat")
        go()
        page.locator("#project-guide").hover()
        shot("support", "#project-guide-panel")

    def admin():
        go()
        nav("projects", "projects", "[data-project-detail]")
        tap("[data-project-detail]")
        shot("project", "#project-detail-content")
        nav("experience", "experiences", "[data-experience-id]")
        tap(".experience-card:has-text('清单归档规则') [data-experience-id]")
        shot("experience-detail", "#experience-modal")
        tap("#close-experience")
        nav("analytics", "analytics", "#analytics-projects")
        nav("users", "users", "#users-table")
        tap("#new-user")
        shot("user-new", "#user-modal")
        tap("#user-modal .modal-close")
        tap("#users-table .edit-user")
        shot("user-edit", "#user-modal")
        tap("#user-modal .modal-close")
        nav("models", "models", "#model-settings-form")
        tap("#voice-manage")
        shot("voice-settings", "#voice-choices input:checked")
        tap("#voice-close")

    def review_list(path, key):
        go(path)
        tap("#qa-review-toggle")
        shot(key, "[data-review-id]")
        tap("[data-review-id]")
        shot(key + "-detail", "#qa-review")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
        for who in ("pm", "admin"):
            ctx = browser.new_context(
                viewport={"width": 1440, "height": 900}, device_scale_factor=1
            )
            ctx.route(
                "**/*",
                lambda r: r.continue_()
                if urlparse(r.request.url).netloc == "127.0.0.1:28941"
                else r.abort(),
            )
            page = ctx.new_page()
            page.set_default_timeout(5000)
            page.on("pageerror", lambda exc: errors.append(str(exc)[:120]))
            enter(who)
            if who == "pm":
                for flow in [
                    dashboard,
                    detail,
                    watch,
                    intake,
                    releases,
                    daily,
                    skills,
                    workshop,
                    personal,
                    story,
                    qa,
                ]:
                    attempt(flow.__name__, flow)
            else:
                attempt("admin", admin)
                for path, label in [
                    ("/requirements", "story-review"),
                    ("/project-qa", "qa-review"),
                ]:
                    attempt(label, lambda: review_list(path, label))

            page.set_viewport_size({"width": 390, "height": 844})
            response = ctx.request.post(
                BASE + "/api/mobile/login",
                data={"username": who, "password": creds[who]},
            )
            assert response.ok, response.status
            paths = [
                "#home",
                "#all",
                "#board",
                "#records",
                "#submit",
                "#submit/analysis",
                "#account",
                "#inbox",
                "#capacity",
                "#projects",
                "#search",
                "?view=qa",
                "?view=release",
                "?view=intake",
            ]
            paths += ["?view=" + v for v in sorted(main.MOBILE_SHARED_VIEWS)]
            if who == "admin":
                paths += ["?view=" + v for v in sorted(main.MOBILE_ADMIN_VIEWS)]
            for route in paths:
                url = "/mobile/" + route
                if route == "?view=task":
                    url += "&request=" + ids["task"]
                go(url)
                if route.startswith("#"):
                    key = route[1:].split("/")[0]
                    view = {"records": "board", "search": "all"}.get(key, key)
                    page.locator(f"body[data-view={view}]").wait_for()
                shot(
                    "mobile-"
                    + who
                    + "-"
                    + ("module-" if route.startswith("?") else "")
                    + route.split("=")[-1].lstrip("#").replace("/", "-")
                )
            for stage in ("acceptance", "followup"):
                go("/mobile/?view=task&request=" + ids["done"] + "&stage=" + stage)
                shot("mobile-" + who + "-" + stage, f'section[data-panel="{stage}"]')
            ctx.close()
        browser.close()
    (out / "web.json").write_text(
        json.dumps(dict(pages=checked, errors=errors), ensure_ascii=False),
        encoding="utf8",
    )
    assert not errors, errors


def audit(root, exe, out):
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    creds = {k: uuid4().hex for k in ("pm", "admin")}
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

    assert main.settings.data_dir == root / "db"
    traffic = []
    captured = set()

    @main.app.middleware("http")
    async def record(request, call):
        response = await call(request)
        traffic.append((request.method, request.url.path, response.status_code))
        return response

    with server(main.app):
        ids = seed(db, main)
        for role in ("pm", "admin"):
            ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
            with launch(root, exe, out) as ui:
                review(ui, role, creds[role], ids, db, captured)
        missing = (set(SCREENS.values()) | VARIANTS) - captured
        assert not missing, missing
        (out / "inventory.json").write_text(
            json.dumps(
                {"routes": SCREENS, "screens": sorted(captured)}, ensure_ascii=False
            ),
            encoding="utf8",
        )
        (out / "native.json").write_text(json.dumps(traffic), encoding="utf8")
        assert all(
            path.startswith("/api/") and code < 400 for _, path, code in traffic
        ), [t for t in traffic if t[2] >= 400]
        if args.browser:
            browser_audit(creds, ids, db, out, main)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--layouts", action="store_true", help="Also capture narrow and wide native screens")
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            audit(Path(tmp), args.exe.resolve(strict=True), args.out.resolve())
    finally:
        ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
