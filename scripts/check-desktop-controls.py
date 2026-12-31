"""Run the Windows pickers against an isolated, loopback-only control plane."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import ctypes
import json
import os
import runpy
import sys
import tempfile
import time
from uuid import uuid4

root = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(root / "scripts/audit-desktop-pages.py"))
suite = audit["suite"]
win, wait = suite["win"], suite["wait"]


def check_daily_conflict(ui, db, traffic, today):
    def editor():
        return next(e for e in ui.edits() if "原始工作记录" in e.Name).GetValuePattern()

    def writes():
        return sum(u.endswith("/api/daily/entry") for u in traffic)

    def entry(day):
        return db.row("SELECT raw,revision FROM daily_entries WHERE day=?", (str(day),))

    def update_today(text):
        with db.transaction() as c:
            result = c.execute(
                "UPDATE daily_entries SET raw=?, revision=revision+1 WHERE day=?",
                (text, str(today)),
            )
            assert result.rowcount == 1

    # A second window saves after this one loaded today's report.
    editor().SetValue("今天的日报")
    ui.click("保存草稿")
    ui.expect("已保存")
    update_today("今天的新版")
    latest = entry(today)
    before = writes()
    editor().SetValue("本窗口未保存的内容")
    ui.click("保存草稿")
    ui.expect("保存冲突")
    ui.shot("daily-conflict")
    assert not ui.get("保存草稿").IsEnabled
    assert ui.get("复制内容").IsEnabled
    ui.press_last("刷新")
    ui.expect("丢弃并刷新")
    ui.press_last("取消")
    ui.click("选择填报日期")
    ui.press_last("昨天")
    ui.expect("丢弃并切换")
    ui.press_last("取消")
    assert editor().Value == "本窗口未保存的内容"

    # Switching must not retry the rejected PUT or transfer text to another day.
    ui.click("选择填报日期")
    ui.press_last("昨天")
    ui.press_last("丢弃并切换")
    ui.expect("尚未填写")
    assert editor().Value == "" and writes() == before + 1
    yesterday = today - timedelta(days=1)
    editor().SetValue("补填昨天")
    ui.click("保存草稿")
    ui.expect("已保存")
    assert entry(yesterday)["raw"] == "补填昨天"
    assert entry(today) == latest

    # A conflict during automatic saving must also be recoverable in place.
    ui.click("今天")
    ui.expect("今日工作内容")
    wait(lambda: editor().Value == "今天的新版")
    update_today("今天最终版")
    editor().SetValue("本地草稿")
    ui.expect("保存冲突")
    ui.click("取消编辑")
    ui.press_last("丢弃修改")
    wait(lambda: editor().Value == "今天最终版")
    assert ui.get("保存草稿").IsEnabled and writes() == before + 3
    assert entry(today)["raw"] == "今天最终版"
    print(
        "Daily conflict, cancelled discard, date switch and reload verified", flush=True
    )


def exercise(ui, db, password, traffic):
    handle = ctypes.c_void_p(ui.handle)

    def resize(width, height):
        assert win.SetWindowPos(handle, 0, 18, 10, width + 16, height + 39, 0x14)
        time.sleep(0.5)

    def key(code):
        win.PostMessageW(handle, 0x100, code, 1)
        win.PostMessageW(handle, 0x101, code, 0xC0000001)
        time.sleep(0.3)

    def combo(name):
        node = wait(
            lambda: next(
                (
                    node
                    for node in ui.nodes()
                    if node.ControlTypeName == "ComboBoxControl"
                    and node.Name.startswith(name)
                ),
                None,
            )
        )
        node.GetExpandCollapsePattern().Expand()
        time.sleep(0.45)

    def search(text):
        field = wait(
            lambda: next((n for n in ui.edits() if n.Name == "搜索选项"), None)
        )
        field.GetValuePattern().SetValue(text)
        time.sleep(0.32)

    ui.enter(0, "admin")
    ui.enter(1, password)
    ui.click("进入工作台")
    ui.expect("调整工单查询和导出字段")
    ui.click("交付记录")
    ui.click("查询全部记录")
    ui.expect("开始日期")
    ui.shot("filters")
    combo("所属项目")
    ui.shot("options")
    search("不可能的项目")
    ui.expect("没有匹配的选项")
    search("调度 09")
    ui.shot("search")
    ui.click("调度协同 09")
    ui.click("近 7 天")
    ui.shot("week")
    ui.click("选择开始日期")
    ui.expect("上个月")
    ui.shot("calendar")
    ui.click("上个月")
    key(0x1B)
    assert not ui.has("上个月") and ui.has("开始日期")
    ui.press_last("查询")
    now = datetime.now(timezone(timedelta(hours=8))).date()
    wait(
        lambda: any(
            "project_key=control-09" in u
            and "date_from=" + str(now - timedelta(days=6)) in u
            and "date_to=" + str(now) in u
            for u in traffic
        )
    )
    print("Selected original project index, range and Escape verified", flush=True)
    ui.click("清空条件")
    ui.click("每日填报")
    ui.expect("设置工作身份")
    combo("工作身份")
    ui.shot("short")
    key(0x28)
    key(0x0D)
    ui.click("选择执行时间")
    ui.shot("times")
    search("18:30")
    ui.click("18:30")
    ui.click("保存设置")
    ui.expect("今日工作内容")
    profile = json.loads(db.row("SELECT config FROM daily_profiles LIMIT 1")["config"])
    assert profile["time"] == "18:30" and profile["role"] == "项目经理", (
        profile["role"],
        profile["time"],
    )
    check_daily_conflict(ui, db, traffic, now)
    traffic.clear()
    ui.click("选择填报日期")
    ui.shot("date")
    future = next(
        n
        for n in ui.nodes()
        if n.Name == str(now + timedelta(days=1))
        and n.ControlTypeName == "ButtonControl"
    )
    assert not future.IsEnabled
    ui.press_last("昨天")
    wait(
        lambda: any(
            "/api/daily?day=" + str(now - timedelta(days=1)) in u for u in traffic
        )
    )
    ui.expect("填报记录")
    ui.click("填报记录")
    ui.click("筛选记录")
    ui.click("选择查询月份")
    ui.shot("months")
    ui.click("上一年")
    ui.press_last(f"{now.year - 1}-02")
    ui.press_last("查询")
    wait(
        lambda: any(
            "/api/daily/history?month=" + str(now.year - 1) + "-02" in u
            for u in traffic
        )
    )
    print("Role keys, time, date ceiling and previous year verified", flush=True)
    resize(820, 560)
    ui.click("交付记录")
    ui.click("查询全部记录")
    ui.expect("选择结束日期")
    ui.shot("filters-small")
    ui.click("选择结束日期")
    ui.shot("date-small")
    key(0x1B)
    ui.press_last("取消")
    ui.click("需求助手")
    ui.expect("发送")
    combo("对话项目")
    ui.shot("chat-small")
    key(0x1B)
    resize(1460, 920)
    for name, marker, suffix in [
        ("自主项目", "调度协同 01", "projects"),
        ("账号管理", "新增账号", "accounts"),
        ("设置", "声音与提醒", "options-page"),
        ("工作台外观", "浅色", "themes"),
    ]:
        ui.click(name)
        ui.expect(marker)
        ui.shot(suffix)
    print("Dialog bounds, conversation selector and cards verified", flush=True)


def run(exe, out):
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        path = Path(temp)
        pw = uuid4().hex
        os.environ.update(
            AUTODEV_ENV="development",
            AUTODEV_ENV_FILE=str(path / "none"),
            AUTODEV_DATA_DIR=str(path / "db"),
            AUTODEV_WORKER_ENABLED="0",
            AUTODEV_REDIS_URL="",
            AUTODEV_SEED_DEMO="1",
            AUTODEV_ALLOWED_HOSTS="127.0.0.1",
            BOOTSTRAP_ADMIN_PASSWORD=pw,
            BOOTSTRAP_PM_PASSWORD=uuid4().hex,
            SMTP_HOST="",
        )
        from app import db, main

        assert main.settings.data_dir == path / "db"
        traffic = []

        @main.app.middleware("http")
        async def trace(request, call):
            response = await call(request)
            if response.status_code < 400 or request.url.path == "/api/daily/entry":
                traffic.append(str(request.url))
            return response

        with audit["server"](main.app):
            audit["seed"](db, main)
            with db.transaction() as c:
                for n in range(1, 15):
                    name = f"调度协同 {n:02d} · 项目管理与需求验收"
                    c.execute(
                        """INSERT INTO projects(project_key,name,delivery_mode,tfs_collection_url,tfs_project,created_at,updated_at)
                        VALUES(?,?, 'local_package','https://example.invalid','sample',?,?)""",
                        (f"control-{n:02d}", name, db.utc_now(), db.utc_now()),
                    )
            ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
            try:
                with audit["launch"](path, exe, out) as ui:
                    exercise(ui, db, pw, traffic)
            finally:
                ctypes.windll.advapi32.CredDeleteW(
                    "AutoDev.Workspace/TestFixture", 1, 0
                )


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve())
