"""Native conversation smoke test. All writes stay in isolated, disposable storage."""

from pathlib import Path
import ctypes
import json
import sys
import tempfile
import os
import runpy
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "scripts/audit-desktop-pages.py"))
suite = audit["suite"]
wait, win, auto = [suite[k] for k in ("wait", "win", "auto")]


def fill(ui, body):
    ed = [
        e
        for e in ui.edits()
        if "需求描述或补充内容" in e.Name or "问题或绘图描述" in e.Name
    ]
    if not ed:
        ed = sorted(ui.edits(), key=lambda e: e.BoundingRectangle.width())
    assert ed
    ed[-1].GetValuePattern().SetValue(body)
    time.sleep(0.2)
    return ed[-1]


def run(root, exe, out):
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    pw = uuid4().hex
    os.environ.update(
        AUTODEV_ENV="development",
        AUTODEV_ENV_FILE=str(root / "none"),
        AUTODEV_DATA_DIR=str(root / "db"),
        AUTODEV_REDIS_URL="",
        AUTODEV_SEED_DEMO="1",
        AUTODEV_WORKER_ENABLED="0",
        AUTODEV_ALLOWED_HOSTS="127.0.0.1",
        BOOTSTRAP_PM_PASSWORD=pw,
        BOOTSTRAP_ADMIN_PASSWORD=uuid4().hex,
        SMTP_HOST="",
    )
    from app import db, main

    assert main.settings.data_dir == root / "db"
    with suite["server"](main.app):
        ids = audit["seed"](db, main)
        project = ids["project"]
        with suite["launch"](root, exe, out) as ui:
            ui.enter(0, "pm")
            ui.enter(1, pw)
            ui.click("进入工作台")
            ui.expect("调整工单查询和导出字段")
            ui.click("需求助手")
            ui.expect("新建需求")
            ui.shot("start")
            assert not ui.has("管理员只读审阅")
            text = project + "需要增加交付清单导出，支持按日期和项目筛选。"
            fill(ui, text)
            ui.click("发送")
            saved = wait(
                lambda: db.row("SELECT * FROM story_jobs ORDER BY rowid DESC LIMIT 1")
            )
            assert json.loads(saved["payload"])["text"] == text
            ui.expect("停止处理")
            ui.shot("story-sending")
            draft = saved["draft_id"]
            with db.transaction() as c:
                c.execute(
                    "UPDATE story_jobs SET status='running',progress='正在整理验收条件',partial='导出范围可以按项目权限确定。' WHERE id=?",
                    (saved["id"],),
                )
            ui.expect("导出范围可以按项目权限确定。")
            next_text = "导出 Excel 文件，按创建时间倒序排列。"
            typed = fill(ui, next_text)
            doc = {
                "title": "交付清单导出",
                "background": "项目经理需要按周核对交付进展，逐单复制容易遗漏。",
                "scope": "交付记录 · 当前账号可见的项目",
                "checks": ["可以按项目和日期筛选", "导出的行数与筛选结果一致"],
            }
            messages = [
                {"role": "user", "text": text},
                {
                    "role": "assistant",
                    "text": "已整理成一份可核对的草稿。导出将沿用当前账号的数据权限。还需要确认文件格式和排序方式。",
                },
            ]
            with db.transaction() as c:
                c.execute(
                    "update story_jobs set status='completed',progress='已完成',partial='' where id=?",
                    (saved["id"],),
                )
                c.execute(
                    "update story_drafts set title=?,document=?,messages=?,pending=?,revision=revision+1 where id=?",
                    (
                        doc["title"],
                        json.dumps(doc),
                        json.dumps(messages),
                        json.dumps(["导出文件需要哪种格式？"]),
                        draft,
                    ),
                )
            ui.expect("导出文件需要哪种格式？")
            assert typed.GetValuePattern().Value == next_text
            ui.click("回答此项")
            ui.expect("正在回答待确认项")
            ui.shot("story")
            ui.click("发送")
            second = wait(
                lambda: db.row(
                    "select * from story_jobs where draft_id=? and id!=?",
                    (draft, saved["id"]),
                )
            )
            assert (
                json.loads(second["payload"])["answer_to"] == "导出文件需要哪种格式？"
            )
            ui.expect("停止处理")
            ui.click("停止处理")
            ui.press_last("停止")
            wait(
                lambda: db.row(
                    "select status from story_jobs where id=?", (second["id"],)
                )["status"]
                not in ("queued", "running")
            )
            ui.expect("编辑草稿")
            fill(ui, next_text)
            print("Inline followup and cancellation verified", flush=True)
            print("story partial, completion and input retention verified", flush=True)
            ui.click("系统问答")
            ui.expect("新建会话")
            ui.shot("qa-start")
            ui.click("交付文件说明")
            ui.expect("重命名与分组")
            ui.shot("qa")
            msg = "验收时还需要核对哪些文件？"
            fill(ui, msg)
            ui.click("发送")
            turn = wait(
                lambda: db.row(
                    "select * from project_qa_turns where question=?", (msg,)
                )
            )
            assert turn["conversation_id"] == ids["chat"]
            ui.expect("停止回答")
            ui.shot("qa-sending")
            with db.transaction() as c:
                c.execute(
                    "update project_qa_turns set status='completed',answer=? where id=?",
                    (
                        "建议按交付清单逐项检查：\n\n1. 安装包的版本号和文件摘要。\n2. 数据库脚本与配置变更。\n3. 回退说明和验收结果。\n\n发现问题时，可在任务详情中提交反馈。",
                        turn["id"],
                    ),
                )
            ui.expect("建议按交付清单逐项检查")
            ui.shot("qa-answer")
            hwnd = ctypes.c_void_p(ui.handle)
            win.SetWindowPos(hwnd, 0, 0, 0, 836, 610, 0x16)
            ui.shot("narrow")
            ui.click("对话历史")
            ui.expect("搜索会话")
            ui.shot("history")
            win.SetWindowPos(hwnd, 0, 0, 0, 1296, 849, 0x16)
            ui.click("需求助手")
            ui.click("交付清单导出")
            ui.expect("编辑草稿")
            assert any(e.GetValuePattern().Value == next_text for e in ui.edits())
            ui.shot("roundtrip")
            ui.click("系统问答")
            ui.expect("新建会话")
            fill(ui, "核对附件中的项目清单")
            attachment = root / "示例说明.txt"
            attachment.write_text("隔离样例：交付清单", encoding="utf8")
            ui.click("上传附件")
            filebox = auto.ControlFromHandle(
                wait(lambda: win.FindWindowW("#32770", "添加附件"))
            )
            assert filebox.ProcessId == ui.root.ProcessId

            def filename():
                return next(
                    (
                        control
                        for control, _ in auto.WalkControl(filebox)
                        if control.ControlTypeName == "EditControl"
                        and (
                            control.AutomationId == "1001"
                            or "文件名" in control.Name
                            or control.GetParentControl().AutomationId == "1148"
                        )
                    ),
                    None,
                )

            wait(filename).GetValuePattern().SetValue(str(attachment))
            # Confirm the specific native file dialog owned by this fixture.
            assert win.PostMessageW(
                ctypes.c_void_p(filebox.NativeWindowHandle), 0x0111, 1, 0
            )
            ui.expect("移除 示例说明.txt")
            ui.shot("attachment")
            assert any(
                e.GetValuePattern().Value == "核对附件中的项目清单" for e in ui.edits()
            )
            ui.click("发送")
            t = wait(
                lambda: db.row(
                    "select * from project_qa_turns where question='核对附件中的项目清单'"
                )
            )
            assert db.row("select * from project_qa_inputs where turn_id=?", (t["id"],))
            ui.expect("停止回答")
            ui.click("停止回答")
            ui.press_last("停止回答")
            ui.expect("重试回答")
            ui.click("重试回答")
            ui.press_last("重试回答")
            wait(
                lambda: db.row(
                    "select attempt from project_qa_turns where id=?", (t["id"],)
                )["attempt"]
                == 2
            )
            print("attachment, stop, retry verified", flush=True)
            print("QA multi-turn and thread scoped unsent inputs verified", flush=True)


if __name__ == "__main__":
    out = Path(sys.argv[2]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            run(Path(tmp), Path(sys.argv[1]).resolve(), out)
    finally:
        ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
