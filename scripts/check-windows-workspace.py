"""Interactive Windows smoke test for a dedicated QA desktop. It opens and resizes windows.
Run after cargo build --release --locked --features local-fixture.
Uses a loopback-only client, a disposable SQLite database and an isolated Windows credential target.
Requires the Python server dependencies, Pillow and uiautomation.
"""

from __future__ import annotations

import argparse
from _ctypes import COMError
import ctypes
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import winreg
from uuid import uuid4

from PIL import ImageGrab
import uiautomation as auto
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
win = ctypes.windll.user32
win.FindWindowW.restype = ctypes.c_void_p
TITLE = "AutoDev QA · 研发工作台"
PORT = 28941


def wait(fn, timeout=14):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = fn()
        except COMError as err:
            # A conversation poll can replace an automation node mid-read.
            if err.hresult != -2147220991:
                raise
            result = None
        if result:
            return result
        time.sleep(0.15)
    raise AssertionError("Timed out: " + repr(fn))


@contextmanager
def server(app):
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="error")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    try:
        wait(lambda: srv.started)
        yield srv
    finally:
        srv.should_exit = True
        thread.join(6)


class UI:
    def __init__(self, handle, folder):
        self.handle = handle
        self.root = auto.ControlFromHandle(handle)
        self.folder = folder

    def nodes(self):
        return [node for node, level in auto.WalkControl(self.root, includeTop=True)]

    def read_tree(self, read):
        # Status changes, animation and polls can replace nodes mid-read.
        # Only retry a fresh read. Invoking an action twice is never safe.
        for attempt in range(4):
            try:
                return read(self.nodes())
            except COMError as err:
                if err.hresult != -2147220991 or attempt == 3:
                    raise
                time.sleep(0.065)

    def find(self, name):
        return self.read_tree(lambda nodes: next(
            (node for node in nodes if node.ControlTypeName == "ButtonControl"
             and node.Name.strip().startswith(name)), None
        ))

    def has(self, name):
        return self.read_tree(lambda nodes: any(
            name in node.Name for node in nodes if node.ControlTypeName != "EditControl"
        ))

    def expect(self, name):
        try:
            wait(lambda: self.has(name))
        except AssertionError:
            raise AssertionError("Not displayed: " + name) from None

    def get(self, name):
        return wait(lambda: self.find(name))

    def press_last(self, name):
        btn = self.read_tree(lambda nodes: next(
            c
            for c in reversed(nodes)
            if c.ControlTypeName == "ButtonControl" and c.Name.strip() == name
        ))
        btn.GetInvokePattern().Invoke()
        time.sleep(0.4)

    def toggle(self, name):
        btn = self.read_tree(lambda nodes: next(
            c
            for c in nodes
            if c.ControlTypeName == "CheckBoxControl"
            and c.Name.strip().startswith(name)
        ))
        btn.GetTogglePattern().Toggle()
        time.sleep(0.2)

    def dump(self):
        for node in self.nodes()[:82]:
            if node.ControlTypeName == "EditControl":
                continue
            print(
                node.ControlTypeName, node.Name[:60], node.BoundingRectangle, flush=True
            )

    def check_motion(self, label):
        # Inspect the app's own client area. A caret alone must not count as animation.
        snapshots = []
        for _ in range(6):
            shot = ImageGrab.grab(window=self.handle)
            snapshots.append(shot)
            time.sleep(0.16)
        width, height = snapshots[0].size
        regions = (
            [(0, 0, width // 2, height)]
            if label == "login"
            else [
                (0, height // 2, 200, height - 85),
            ]
        )
        if (width,height)==(1280,810) and label in ("login","dashboard"):
            # Include the transparent edges and wordmark. A missing logo cannot pass.
            # The independent separator below the wordmark starts at y=268.
            logo=(944,100,1168,260) if label=="login" else (43,14,168,96)
            assert len({f.crop(logo).tobytes() for f in snapshots})==1,label
            assert snapshots[0].crop(logo).getcolors(maxcolors=48) is None
            print(label,"brand mark present and static",flush=True)
        if label == "dashboard":
            regions.extend([(251, 193, 724, 279), (246, 387, 728, 456)])
            # Task illustrations and progress run in the cards. The empty floor beneath the two
            # running tasks must be static, without even a frozen set of stripes.
            floor = (250, height - 142, width - 45, height - 56)
            assert len({frame.crop(floor).tobytes() for frame in snapshots}) == 1
            assert snapshots[0].crop(floor).getcolors(maxcolors=2) is not None
        for box in regions:
            fingerprints = {frame.crop(box).tobytes() for frame in snapshots}
            assert len(fingerprints) >= 3, (label, box, "animation not advancing")
        print(label, "native motion advancing in", len(regions), "regions", flush=True)

    def shot(self, name):
        if self.folder:
            time.sleep(0.4)
            ImageGrab.grab(window=self.handle).save(self.folder / (name + ".png"))

    def click(self, name):
        self.get(name).GetInvokePattern().Invoke()
        time.sleep(0.35)

    def edits(self):
        return self.read_tree(lambda nodes: [node for node in nodes if node.ControlTypeName == "EditControl"])

    def enter(self, n, value):
        entry = self.edits()[n]
        entry.GetValuePattern().SetValue(value)
        time.sleep(0.2)


@contextmanager
def launch(root, exe, out, *launch_args):
    if win.FindWindowW(None, TITLE):
        raise RuntimeError("Another workspace is open")
    env = dict(os.environ, LOCALAPPDATA=str(root))
    renderer = env.get("AUTODEV_QA_RENDERER", "winit-software")
    if renderer == "auto":
        env.pop("SLINT_BACKEND", None)
    else:
        env["SLINT_BACKEND"] = renderer
    proc = subprocess.Popen(
        [exe, *launch_args],
        env=env,
        cwd=root,
    )
    ui = None
    try:

        def handle():
            assert proc.poll() is None, proc.returncode
            return win.FindWindowW(None, TITLE)

        hwnd = wait(handle)
        pid = ctypes.c_ulong()
        win.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        assert pid.value == proc.pid
        ui = UI(hwnd, out)
        time.sleep(0.85)
        yield ui
    except Exception:
        if ui and proc.poll() is None:
            ui.shot("failure")
            ui.dump()
        raise
    finally:
        if ui and proc.poll() is None:
            win.PostMessageW(ctypes.c_void_p(ui.handle), 16, 0, 0)
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=5)


def registration():
    # local-fixture and the fixture NSIS build use this non-startup test key.
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\AutoDev\TestStartup") as key:
            return winreg.QueryValueEx(key, "AutoDevWorkspace")[0]
    except FileNotFoundError:
        return None


def test(root, exe, out):
    # No external service, no production account and no production credentials.
    assert b"http://127.0.0.1:28941" in exe.read_bytes(), "Use the local-fixture build"
    ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
    admin, pm = uuid4().hex, uuid4().hex
    os.environ.update(
        AUTODEV_ENV="development",
        AUTODEV_ENV_FILE=str(root / "none"),
        AUTODEV_DATA_DIR=str(root / "db"),
        AUTODEV_WORKER_ENABLED="0",
        AUTODEV_REDIS_URL="",
        AUTODEV_SEED_DEMO="1",
        AUTODEV_ALLOWED_HOSTS="127.0.0.1",
        BOOTSTRAP_ADMIN_PASSWORD=admin,
        BOOTSTRAP_PM_PASSWORD=pm,
        SMTP_HOST="",
    )
    from app import db, main

    assert main.settings.data_dir == root / "db"
    calls = []
    # The loopback fixture must never charge a provider or use a developer's API key.
    if args.preview_voice:
        import io
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as sample:
            sample.setparams((1, 2, 24000, 0, "NONE", ""))
            sample.writeframes(bytes(24000))
        main.voice._key = lambda: "fixture"
        main.voice._synthesize = lambda *_: buf.getvalue()

    @main.app.middleware("http")
    async def verify_native_api(request, call_next):
        assert request.url.path.startswith("/api/"), request.url.path
        calls.append(request.url.path)
        return await call_next(request)

    with server(main.app):
        project = db.row("SELECT * FROM projects ORDER BY id LIMIT 1")
        actor = db.row("SELECT * FROM users WHERE role='pm'")
        with db.transaction() as c:
            c.execute("UPDATE users SET display_name='陈明' WHERE role='pm'")
        for i, (title, state, pct) in enumerate(
            [
                ("补充日志检索条件", "failed", 25),
                ("新增批量导入校验", "delivered", 100),
                ("导出清单按项目归档", "delivered", 100),
                ("修复审批单附件预览", "waiting_input", 65),
                ("调整工单查询和导出字段", "developing", 41),
            ]
        ):
            task = db.create_delivery_request(
                project, actor["id"], 2044 + i, "local_package", []
            )
            if i == 2:
                delivered = task
            with db.transaction() as c:
                c.execute(
                    "UPDATE delivery_requests SET title=?,status=?,progress=? WHERE id=?",
                    (title, state, pct, task),
                )
        with db.transaction() as c:
            c.execute(
                "INSERT INTO runners(runner_id,hostname,version,last_seen_at) VALUES(?,?,?,?)",
                (project["runner_id"], "DEMO", main.app.version, db.utc_now()),
            )
        source = main.settings.delivery_dir / "fixture.zip"
        source.parent.mkdir(parents=True, exist_ok=True)
        import zipfile

        with zipfile.ZipFile(source, "w") as pack:
            pack.writestr("sample.txt", "fixture delivery")
        db.add_artifact(task, "package", "fixture.zip", str(source))
        db.update_request(
            delivered, result_summary="导出清单已按项目归档。", completed_at=db.utc_now(),
            repository_states=[{"name":"demo", "changed_files":["src/Export.java"], "commit_hash":"a"*40}],
        )
        db.add_artifact(delivered, "package", "fixture.zip", str(source))
        db.add_artifact(delivered, "delivery_manifest", "delivery-validation-manifest.json", str(source))
        destination = root / "Downloads"
        if args.task_only:
            # Load an existing per-account preference without automating Windows Explorer.
            destination = root / "自定义目录"
            settings = root / "AutoDev/Workspace/Fixture/workspace.sqlite3"
            settings.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(settings) as connection:
                connection.execute("CREATE TABLE preferences(scope TEXT PRIMARY KEY,body TEXT NOT NULL)")
                connection.execute("INSERT INTO preferences VALUES(?,?)", (
                    f'{actor["id"]}:pm', json.dumps({"download_dir": str(destination)}),
                ))
            connection.close()
        with launch(root, exe, out) as ui:
            ui.shot("login")
            if args.motion:
                ui.check_motion("login")

            ui.enter(0, "pm")
            ui.enter(1, pm)
            ui.click("进入工作台")
            time.sleep(1.5)
            ui.expect("调整工单查询和导出字段")
            assert not ui.has("账号管理")
            ui.shot("home")
            if args.motion:
                ui.check_motion("dashboard")
            if out:
                ImageGrab.grab(window=ui.handle).save(
                    out / "windows-workspace.webp", quality=96, method=6
                )

            # A card and a matching table row have independent visible indices.
            def tools():
                return [(b.left, b.top) for b in (
                    ui.get(name).BoundingRectangle for name in ("提交需求","发起任务","下载","设置")
                )]
            fixed = tools()
            ui.enter(0, "2046")
            ui.click("#2046")
            ui.expect("验收反馈")
            ui.expect("导出清单按项目归档")
            assert tools() == fixed
            ui.click("交付结果")
            ui.expect("fixture.zip")
            assert not ui.has("delivery-validation-manifest.json")
            ui.shot("delivered")
            if out:
                handle=ctypes.c_void_p(ui.handle)
                for width, height, name in [(820,590,"narrow"),(1600,920,"wide"),(1280,810,"standard")]:
                    assert win.SetWindowPos(handle, 0, 20, 20, width+16, height+39, 0x14)
                    ui.shot("delivery-"+name)
                fixed=tools()
            ui.click("回退需求")
            ui.expect("确认回退需求")
            ui.shot("rollback")
            ui.press_last("取消")
            assert not db.row("SELECT id FROM request_controls WHERE request_id=?", (delivered,))
            ui.click("需求追问")
            ui.expect("实现逻辑")
            ui.click("实现逻辑")
            ui.click("交付结果")
            ui.click("需求追问")
            ui.expect("发送")
            assert next(e for e in ui.edits() if "追问内容" in e.Name).GetValuePattern().Value == "这次交付的主要实现逻辑是什么？"
            ui.click("发送")
            from app.services import request_followups
            item = wait(lambda: request_followups.claim(project["runner_id"]))
            assert item["request_id"] == delivered
            request_followups.update(item["id"],item["runner_id"],item["claim_token"],
                                     status="completed",answer="归档使用项目编号作为目录名。")
            ui.expect("归档使用项目编号")
            ui.shot("followup")
            if args.task_only:
                # The fixture has no worker. Verify queuing and reloading without touching any repository.
                ui.click("回退需求")
                ui.press_last("确认回退需求")
                ui.expect("等待执行器核对本次提交")
                assert db.row("SELECT COUNT(*) n FROM request_controls WHERE request_id=? AND action='rollback'", (delivered,))["n"] == 1
                ui.shot("rollback-pending")
            ui.click("返回列表")
            wait(lambda: ui.edits() and ui.edits()[0].GetValuePattern().Value == "2046")
            ui.enter(0, "")
            ui.expect("调整工单查询和导出字段")
            with db.transaction() as c:
                c.execute("UPDATE runners SET last_seen_at=?", (db.utc_now(),))
            ui.click("#2048")
            ui.expect("验收反馈")
            assert not ui.find("需求追问")
            ui.shot("detail")
            ui.click("交付结果")
            for name in ("fixture.zip", "fixture (1).zip"):
                ui.click("fixture.zip")
                dest = destination / name
                wait(lambda: dest.exists(), timeout=30)
                assert dest.read_bytes() == source.read_bytes()
                print("Saved",name,flush=True)
            ui.click("下载")
            ui.expect("下载完成")
            ui.shot("downloads")
            print("Native download and byte equality OK", flush=True)
            if args.task_only:
                ui.click("设置")
                ui.expect("默认下载目录")
                assert tools() == fixed
                assert not ui.find("新窗口")
                ui.click("开启提示音")
                ui.expect("关闭提示音")
                ui.click("关闭提示音")
                ui.shot("settings")
                ui.expect("选择目录")
                ui.expect("恢复默认")
                ui.expect(str(destination))
                ui.shot("settings-custom")
                ui.click("恢复默认")
                ui.expect(str(root / "Downloads"))
                ui.click("交付记录")
                ui.click("#2048")
                ui.click("交付结果")
                ui.click("fixture.zip")
                saved = root / "Downloads" / "fixture.zip"
                wait(lambda: saved.is_file())
                assert saved.read_bytes() == source.read_bytes()
                ui.click("返回列表")
                ui.expect("查询全部记录")
                print("Detail, follow-up, rollback confirmation and fixed tools OK", flush=True)
                return
            ui.click("发起任务")
            ui.expect("前往需求助手")
            ui.shot("submit")
            ui.press_last("问题分析")
            ui.expect("问题分析报告")
            ui.press_last("自主研发")
            ui.expect("自动发版")
            assert len(ui.edits()) == 2
            ui.enter(-1, "330291")
            ui.click("提交任务")
            ui.expect("项目识别  #330291")
            assert (
                db.row(
                    "select requester_id from request_intakes where work_item_id=330291"
                )["requester_id"]
                == actor["id"]
            )
            print("Submission persisted", flush=True)
            ui.click("需求助手")
            ui.expect("新建需求")
            ui.click("新建需求")
            ui.expect("创建草稿")
            ui.click("创建草稿")
            ui.expect("编辑草稿")
            ui.click("编辑草稿")
            ui.expect("保存")
            ui.shot("story-form")
            assert len(ui.edits()) >= 4
            ui.enter(-4, "任务对话验收")
            ui.enter(-3, "导出时需要按照栏目显示")
            ui.enter(-2, "项目交付列表")
            ui.enter(-1, "列名显示正确")
            ui.press_last("保存")
            ui.expect("任务对话验收")
            wait(
                lambda: db.row(
                    "SELECT id FROM story_drafts WHERE title LIKE '%任务对话验收%'"
                )
            )
            print("Story creation and edit OK", flush=True)
            ui.click("系统问答")
            ui.expect("新建会话")
            ui.click("新建会话")
            ui.click("开始")
            ui.expect("上传附件")
            editor = next(e for e in ui.edits() if "问题或绘图描述" in e.Name)
            editor.GetValuePattern().SetValue("请说明项目交付需要哪些步骤")
            ui.click("发送")
            wait(lambda: db.row("select id from project_qa_turns"))
            ui.shot("qa")
            print("Q&A turn persisted", flush=True)
            ui.click("每日填报")
            ui.expect("设置工作身份")
            ui.expect("工时")
            ui.click("保存设置")
            ui.expect("今日工作内容")
            field=next(e for e in ui.edits() if "原始工作记录" in e.Name)
            field.GetValuePattern().SetValue("完成原生客户端数据核对")
            ui.click("保存草稿")
            wait(
                lambda: db.row(
                    "SELECT * FROM daily_entries WHERE raw=?",
                    ("完成原生客户端数据核对",),
                )
            )
            ui.expect("已保存")
            ui.click("技能共享")
            ui.expect("分享技能")
            print("Daily draft saved", flush=True)
            ui.click("系统发版")
            ui.expect("未登记可用的发版目标")
            ui.click("创意工坊")
            ui.expect("新建作品")
            ui.click("新建作品")
            ui.expect("作品名")
            next(e for e in ui.edits() if e.Name=="作品名称").GetValuePattern().SetValue("测试原创工作台")
            ui.press_last("保存草稿")
            ui.expect("设计对话")
            assert not any(e.ControlTypeName=="TabItemControl" for e in ui.nodes())
            print("Workshop saved", flush=True)
            ui.click("任务总览")
            ui.expect("调整工单查询和导出字段")
            assert not ui.find("新窗口")
            ui.click("设置")
            ui.expect("默认下载目录")
            assert tools() == fixed
            ui.expect("开机自启动")
            ui.expect("中文语音播报")
            assert not registration()
            ui.toggle("开机自启动")
            wait(lambda: registration() == f'"{exe}" --startup')
            ui.toggle("自启动时收至托盘")
            wait(lambda: registration() == f'"{exe}" --startup-tray')
            ui.toggle("夜间静音")
            ui.toggle("任务提示音")
            ui.toggle("关闭后驻留")
            ui.shot("settings")
            level = next(c for c in ui.nodes() if c.ControlTypeName == "SliderControl")
            level.GetRangeValuePattern().SetValue(0)
            ui.click("试听提示音")
            ui.expect("提醒音量为零")
            level.GetRangeValuePattern().SetValue(40)
            if args.preview_voice:
                ui.click("试听提示音")
                ui.expect("已播放任务提示音")
                ui.click("试听中文语音")
                ui.expect("千问语音试听完成")
                assert "/api/voice/play" in calls
            ui.toggle("任务提示音")
            win.PostMessageW(ctypes.c_void_p(ui.handle), 16, 0, 0)
            wait(lambda: not win.IsWindowVisible(ctypes.c_void_p(ui.handle)))
            child = subprocess.run(
                [exe], cwd=root, env=dict(os.environ, LOCALAPPDATA=str(root)), timeout=8
            )
            assert child.returncode == 0
            wait(lambda: win.IsWindowVisible(ctypes.c_void_p(ui.handle)))
            ui.toggle("关闭后驻留")
            ui.click("在线升级")
            ui.expect("关闭升级窗口")
            ui.press_last("关闭升级窗口")
            print("Fixed navigation, tray and reactivation OK", flush=True)
            ui.click("任务总览")
            with db.transaction() as c:
                c.execute(
                    "update delivery_requests set status='delivered' where id=?",
                    (task,),
                )
            wait(lambda: ui.has("任务已交付，请查收"), timeout=24)
            ui.shot("notice")
            ui.press_last("查看")
            ui.expect("验收反馈")
        with launch(root, exe, out, "--startup-tray") as ui:
            wait(lambda: not win.IsWindowVisible(ctypes.c_void_p(ui.handle)))
            subprocess.run([exe], cwd=root, env=dict(os.environ, LOCALAPPDATA=str(root)),
                           timeout=8, check=True)
            wait(lambda: win.IsWindowVisible(ctypes.c_void_p(ui.handle)))
            ui.expect("正在运行的任务")
            ui.click("设置")
            ui.expect("开机自启动")
            level = next(c for c in ui.nodes() if c.ControlTypeName == "SliderControl")
            assert level.GetRangeValuePattern().Value == 40
            ui.toggle("开机自启动")
            wait(lambda: not registration())
            ui.click("任务总览")
            ui.click("最近任务")
            ui.expect("调整工单查询和导出字段")
            assert not ui.has("账号管理")
            ui.click("交付记录")
            ui.expect("查询全部记录")
            print("Stored credential restart OK", flush=True)
    with launch(root, exe, out) as ui:
        ui.expect("离线只读")
        ui.click("最近任务")
        ui.expect("调整工单查询和导出字段")
        ui.shot("offline")
        ui.click("#2048")
        ui.expect("验收反馈")
        ui.click("需求追问")
        ui.expect("没有可用的离线快照")
        print("Offline authenticated dashboard and cached details OK", flush=True)
    with server(main.app):
        with launch(root, exe, out) as ui:
            ui.expect("任务总览")
            ui.click("个人账户")
            ui.click("退出登录")
            ui.press_last("退出登录")
            ui.expect("在此电脑保持登录")
            wait(
                lambda: not db.row(
                    "SELECT * FROM sessions WHERE user_id=?", (actor["id"],)
                )
            )
            with sqlite3.connect(
                root / "AutoDev/Workspace/Fixture/workspace.sqlite3"
            ) as local:
                assert not local.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
            ui.enter(0, "admin")
            ui.enter(1, admin)
            ui.toggle("在此电脑保持登录")
            ui.click("进入工作台")
            ui.expect("账号管理")
            ui.shot("admin")
            for nav, marker in [
                ("自主项目", "已启用项目"),
                ("项目经验", "筛选经验"),
                ("统计看板", "按日趋势"),
                ("研发设置", "当前配置"),
                ("账号管理", "新增账号"),
            ]:
                ui.click(nav)
                ui.expect(marker)
            ui.click("新增账号")
            ui.expect("初始密码")
            ui.enter(1, "pm-local")
            ui.enter(2, "测试项目经理")
            ui.enter(3, "local-pm@example.invalid")
            ui.enter(4, uuid4().hex)
            ui.press_last("保存账号")
            ui.expect("测试项目经理")
            assert (
                db.row("SELECT role FROM users WHERE username='pm-local'")["role"]
                == "pm"
            )
            ui.shot("accounts")
            print("Logout, cache purge, admin pages, user creation OK", flush=True)
        with launch(root, exe, out) as ui:
            ui.expect("在此电脑保持登录")
            print("Session-only login discarded after exit OK", flush=True)
        assert all(path.startswith("/api/") for path in calls)
        assert {
            "/api/desktop/login",
            "/api/desktop/pulse",
            "/api/requests",
            "/api/users",
            "/api/me",
            "/api/stories",
            "/api/workshop",
            "/api/daily",
            "/api/auth/logout",
        } <= set(calls)
        print(
            len(calls),
            "direct API requests. No website, HTML, CSS or JS requested.",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--preview-voice", action="store_true")
    parser.add_argument("--task-only", action="store_true")
    parser.add_argument(
        "--motion",
        action="store_true",
        help="Check frame changes on a PC with Windows animations enabled",
    )
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            test(Path(temp), args.exe.resolve(strict=True), args.screenshots)
    finally:
        ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
        # Do not leave a test entry if an assertion failed after switching it on.
        path = args.exe.resolve()
        if registration() in (f'"{path}" --startup', f'"{path}" --startup-tray'):
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\AutoDev\TestStartup",
                                0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, "AutoDevWorkspace")
