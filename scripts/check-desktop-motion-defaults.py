"""Isolated Windows regression for local playback defaults and the static logo.

Only a loopback build may be passed to this test. Uses two temporary accounts
and their own SQLite database. All image sampling stays in the QA window.
"""

from pathlib import Path
import os
import ctypes
import tempfile
from uuid import uuid4
import runpy
import time
import sys
from PIL import ImageGrab

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "scripts/audit-desktop-pages.py"))


def choose(ui, label, value):
    box = audit["wait"](
        lambda: ui.read_tree(
            lambda nodes: next(
                (
                    n
                    for n in nodes
                    if n.ControlTypeName == "ComboBoxControl" and label in n.Name
                ),
                None,
            )
        )
    )
    box.GetExpandCollapsePattern().Expand()
    ui.click(value)


def sample(ui, name, moving=True, admin=True):
    time.sleep(1.25)
    poses = set()
    marks = set()
    for _ in range(36):
        frame = ImageGrab.grab(window=ui.handle)
        assert frame.size == (1280, 810)
        rail = frame.crop((12, 571, 202, 725) if admin else (12, 507, 202, 650))
        brand = frame.crop((47, 17, 163, 61))
        poses.add(hash(rail.tobytes()))
        marks.add(hash(brand.tobytes()))
        time.sleep(0.037)
    print(name, "distinct frames", len(poses), "brand", len(marks), flush=True)
    assert len(marks) == 1 and brand.getcolors(maxcolors=64) is None
    if moving:
        assert len(poses) > 15
    else:
        assert len(poses) == 1
    ui.shot(name)


def run(exe, out):
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        credentials = {name: uuid4().hex for name in ("pm", "admin")}
        os.environ.update(
            AUTODEV_ENV="development",
            AUTODEV_ENV_FILE=tmp + "/none",
            AUTODEV_DATA_DIR=tmp + "/db",
            AUTODEV_WORKER_ENABLED="0",
            AUTODEV_REDIS_URL="",
            AUTODEV_SEED_DEMO="1",
            AUTODEV_ALLOWED_HOSTS="127.0.0.1",
            BOOTSTRAP_ADMIN_PASSWORD=credentials["admin"],
            BOOTSTRAP_PM_PASSWORD=credentials["pm"],
            SMTP_HOST="",
            AUTODEV_QA_RENDERER="auto",
        )
        from app import db, main

        assert main.settings.data_dir == root / "db"

        def saved(role):
            return db.row(
                "SELECT motion,updated_at,font_size FROM user_ui_preferences WHERE user_id=(SELECT id FROM users WHERE role=?)",
                (role,),
            )

        def login(ui, role):
            ui.expect("进入工作台")
            ui.enter(0, role)
            ui.enter(1, credentials[role])
            ui.click("进入工作台")
            ui.expect("最近任务")

        def forget():
            ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)

        try:
            with audit["server"](main.app):
                audit["seed"](db, main)
                for role, mode in [("admin", "reduced"), ("pm", "static")]:
                    with db.transaction() as c:
                        c.execute(
                            """INSERT OR REPLACE INTO user_ui_preferences(user_id,theme_id,font_size,density,motion,updated_at)
                            SELECT id,'mint-garden','normal','compact',?,? FROM users WHERE role=?""",
                            (mode, db.utc_now(), role),
                        )
                original = saved("admin")
                forget()
                with audit["launch"](root, exe, out) as ui:
                    ui.shot("login")
                    login(ui, "admin")
                    sample(ui, "admin-web-reduced")
                    ui.click("设置")
                    ui.expect("完整动画")
                    ui.shot("default")
                    ui.click("工作台外观")
                    ui.click("外观设置")
                    ui.expect("本机动画")
                    ui.shot("appearance")
                    choose(ui, "本机动画", "静态")
                    ui.click("保存设置")
                    ui.expect("本机动画设置已保存")
                    assert saved("admin") == original
                    ui.click("任务总览")
                    sample(ui, "static", False)
                with audit["launch"](root, exe, out) as ui:
                    ui.expect("最近任务")
                    sample(ui, "restart-static", False)
                    ui.click("设置")
                    ui.expect("本机已减少动效")
                    ui.toggle("减少动态效果")
                    ui.expect("完整动画")
                    ui.click("工作台外观")
                    ui.click("外观设置")
                    choose(ui, "本机动画", "节能")
                    choose(ui, "字号", "大号")
                    ui.click("保存设置")
                    ui.expect("外观已同步")
                    assert saved("admin")["motion"] == "reduced"
                    assert saved("admin")["font_size"] == "large"
                    ui.click("设置")
                    ui.expect("节能动画")
                    ui.toggle("节能动画")
                    ui.expect("完整动画")
                    ui.click("任务总览")
                    sample(ui, "restored")
                forget()
                previous = saved("pm")
                with audit["launch"](root, exe, out) as ui:
                    login(ui, "pm")
                    sample(ui, "pm-web-static", admin=False)
                    ui.click("设置")
                    ui.expect("完整动画")
                    assert saved("pm") == previous
                print(
                    "Motion independence, restart persistence, account scope and static artwork verified"
                )
        finally:
            forget()


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve())
