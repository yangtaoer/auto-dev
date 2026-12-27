"""Windows workshop, theme previews and administrative controls on disposable data.
No production credential, external mail, model job or TFS write is used.
"""

import argparse
import ctypes
import hashlib
import json
import os
import runpy
import shutil
import tempfile
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "scripts/audit-desktop-pages.py"))
wait = audit["wait"]
suite = audit["suite"]
win = suite["win"]


def set_field(ui, label, value):
    def find():
        return next((e for e in ui.edits() if e.Name == label), None)

    wait(find).GetValuePattern().SetValue(value)
    time.sleep(0.20)


def local_assets(root):
    src = ROOT / "app/static/desktop-scenes"
    cache = root / "AutoDev/Workspace/Fixture/theme-cache"
    cache.mkdir(parents=True, exist_ok=True)
    for item in json.loads((src / "catalog.json").read_bytes()).values():
        for kind, v in item.items():
            file = ROOT / "app" / v["origin"].lstrip("/")
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            assert digest == v.get("source_sha256", v["sha256"])
            shutil.copyfile(file, cache / v["sha256"])


def finish(w, job):
    assert job and job["kind"] in ("design", "production")
    info = dict(
        job_id=job["id"], runner_id=job["runner_id"], claim_token=job["claim_token"]
    )
    src = ROOT / "app/static/themes"
    image = (src / "previews/01.png").read_bytes()
    aid = w.add_asset(
        job["design_id"],
        None,
        image,
        "示例设计图.png",
        kind=job["kind"] + "_preview",
        **info,
    )
    result = dict(preview_asset_id=aid["id"], palette={}, imagegen_verified=True)
    if job["kind"] == "production":
        bg = (src / "backgrounds/mint-garden.png").read_bytes()
        result["background_asset_id"] = w.add_asset(
            job["design_id"],
            None,
            bg,
            "示例壁纸.png",
            kind="production_background",
            **info,
        )["id"]
    w.update(
        job["id"],
        job["runner_id"],
        job["claim_token"],
        status="completed",
        answer="已保留浅色画布，补充了自然光和叶片层次。",
        result=result,
    )


def login(ui, user, password):
    ui.enter(0, user)
    ui.enter(1, password)
    ui.click("进入工作台")
    ui.expect("调整工单查询和导出字段")
    assert not any(n.ControlTypeName == "TabItemControl" for n in ui.nodes())
    time.sleep(1)


def complete_fixture_publish(workshop, db, runner, public):
    """Feed synthetic storage acknowledgements only to the throwaway controller."""
    from datetime import UTC, datetime, timedelta

    job = wait(lambda: workshop.claim(runner))
    assert job["kind"] == ("share" if public else "publish")
    rev = next(r for r in job["revisions"] if r["id"] == job["input"]["revision_id"])
    assets = []
    for k in ("preview_asset_id", "background_asset_id"):
        aid = rev[k]
        path = f"autodev-static/workshop/{job['design_id']}/{rev['id']}/{aid}.webp"
        assets.append(
            dict(
                id=aid,
                oss_key=path,
                url="https://fixture.oss-cn-chengdu.aliyuncs.com/"
                + path
                + ("" if public else "?signed=fixture"),
                expires_at=None
                if public
                else (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            )
        )
    workshop.update(
        job["id"],
        runner,
        job["claim_token"],
        status="completed",
        answer="完成",
        result=dict(
            assets=assets,
            oss_verified=True,
            visibility="public" if public else "private",
        ),
    )
    # No synthetic URL is ever contacted. Exercise the authenticated image fallback.
    with db.transaction() as c:
        c.execute(
            "UPDATE theme_assets SET external_url='' WHERE design_id=?",
            (job["design_id"],),
        )


def sample_motion(ui, out, name):
    from PIL import ImageGrab
    from subprocess import Popen, PIPE

    frames = []
    start = time.perf_counter()
    for i in range(72):
        time.sleep(max(0, start + i / 18 - time.perf_counter()))
        frame = ImageGrab.grab(window=ui.handle).convert("RGB")
        assert frame.size == (1280, 810)
        frames.append(frame)
    assert len({f.crop((242, 182, 730, 450)).tobytes() for f in frames}) > 12
    with Popen(
        [
            "ffmpeg.exe",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            "1280x810",
            "-r",
            "18",
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "17",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out / (name + ".mp4")),
        ],
        stdin=PIPE,
    ) as writer:
        for frame in frames:
            writer.stdin.write(frame.tobytes())
        writer.stdin.close()
        assert writer.wait() == 0


def exercise(ui, db, user, runner, out):
    from app.services import theme_workshop as w
    from PIL import ImageGrab

    def prefs():
        return (
            db.row("SELECT * FROM user_ui_preferences WHERE user_id=?", (user["id"],))
            or {}
        )

    def resize(width, height):
        win.SetWindowPos(
            ctypes.c_void_p(ui.handle), 0, 15, 6, width + 16, height + 39, 0x14
        )
        time.sleep(0.5)

    def section(label):
        ui.click(label)
        time.sleep(0.55)

    def compare():
        a = ImageGrab.grab(window=ui.handle)
        time.sleep(0.38)
        b = ImageGrab.grab(window=ui.handle)
        assert a.size == b.size
        assert (
            a.crop((0, 270, 205, a.height - 70)).tobytes()
            != b.crop((0, 270, 205, b.height - 70)).tobytes()
        )
        assert (
            a.crop((220, 185, 730, 485)).tobytes()
            != b.crop((220, 185, 730, 485)).tobytes()
        )

    ui.expect("累计完成")
    ui.shot("dashboard")
    compare()
    sample_motion(ui, out, "garden")
    ui.click("创意工坊")
    ui.expect("新建作品")
    ui.shot("empty")
    section("新建作品")
    ui.expect("作品名称")
    set_field(ui, "作品名称", "雨后的工作台")
    set_field(ui, "设计描述", "用晨光和树叶营造安静的阅读区，保留清晰的任务状态。")
    ui.shot("new")
    ui.click("创建设计")
    ui.expect("设计对话")
    job = wait(lambda: w.claim(runner))
    assert job["kind"] == "design"
    set_field(ui, "设计或制作意见", "请把暖光集中在右下角。")
    finish(w, job)
    section("刷新工坊")
    ui.expect("确认设计，进入制作")
    assert any(
        e.GetValuePattern().Value == "请把暖光集中在右下角。" for e in ui.edits()
    )
    ui.shot("review")
    ui.click("用此版本作参考")
    ui.click("发送意见")
    job = wait(lambda: w.claim(runner))
    assert job["kind"] == "design"
    assert len(job["input"]["reference_ids"]) == 1
    finish(w, job)
    section("刷新工坊")
    ui.click("确认设计，进入制作")
    ui.press_last("确认")
    finish(w, wait(lambda: w.claim(runner)))
    section("刷新工坊")
    ui.expect("在工作台试用")
    ui.shot("production")
    section("在工作台试用")
    ui.expect("恢复原样")
    assert not ui.find("确认使用")
    assert not prefs()
    ui.shot("trial")
    ui.click("恢复原样")
    ui.click("确认上线")
    ui.expect("确认")
    ui.press_last("取消")
    assert not db.row("SELECT id FROM theme_jobs WHERE kind='publish'")
    resize(820, 560)
    ui.shot("compact-chat")
    ui.click("作品画板")
    ui.shot("compact-art")
    resize(1280, 810)
    section("系统自带")
    ui.expect("薄荷花园")
    ui.shot("system")
    for t in json.loads((ROOT / "app/static/themes/catalog.json").read_bytes())[
        "themes"
    ]:
        resize(1700, 970)
        section(t["name"])
        resize(1280, 810)
        ui.expect("恢复原样")
        assert not prefs()
        ui.shot("preview-" + t["id"])
        with db.transaction() as c:
            c.execute("UPDATE runners SET last_seen_at=?", (db.utc_now(),))
        section("任务总览")
        ui.expect("调整工单查询和导出字段")
        ui.shot("skin-" + t["id"])
        if t["scene"] == "ocean":
            ui.click("交付记录")
            ui.click("查询全部记录")
            ui.expect("开始日期")
            ui.shot("ocean-filter")
            ui.click("选择开始日期")
            ui.shot("ocean-date")
            win.PostMessageW(ctypes.c_void_p(ui.handle), 0x100, 0x1B, 1)
            time.sleep(0.25)
            ui.press_last("取消")
        ui.click("恢复原样")
        section("创意工坊")
        section("系统自带")
        print("preview", t["id"], flush=True)
    resize(1700, 970)
    section("轨道工作站")
    resize(1280, 810)
    ui.click("确认使用")
    wait(lambda: prefs().get("theme_id") == "orbital-station")
    with db.transaction() as c:
        c.execute("UPDATE runners SET last_seen_at=?", (db.utc_now(),))
    section("任务总览")
    time.sleep(1.2)
    compare()
    sample_motion(ui, out, "orbital")
    ui.shot("orbital-applied")
    section("创意工坊")
    section("使用排行")
    ui.expect("启用次数")
    ui.shot("rank")
    section("我的记录")
    ui.expect("轨道工作站")
    ui.shot("history")
    section("个人设计")
    ui.click("确认上线")
    ui.press_last("确认")
    complete_fixture_publish(w, db, runner, False)
    section("刷新工坊")
    ui.expect("公开分享")
    ui.click("公开分享")
    ui.press_last("确认")
    complete_fixture_publish(w, db, runner, True)
    section("刷新工坊")
    ui.expect("推荐邮件")
    ui.click("推荐邮件")
    ui.press_last("取消")
    assert not db.row("SELECT * FROM theme_jobs WHERE kind='recommendation'")
    section("公共壁纸")
    ui.expect("雨后的工作台")
    ui.shot("public")
    ui.click("雨后的工作台")
    ui.expect("恢复原样")
    time.sleep(0.55)
    ui.shot("custom")
    ui.click("恢复原样")
    assert prefs()["theme_id"] == "orbital-station"
    assert not any(n.ControlTypeName == "TabItemControl" for n in ui.nodes())
    print(
        "Workshop references, revisions, trial/cancel, all ten skins, and single-page navigation OK",
        flush=True,
    )


def run(exe, out):
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        root = Path(temp)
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

        assert main.settings.data_dir == root / "db"
        local_assets(root)
        with audit["server"](main.app):
            audit["seed"](db, main)
            actor = db.row("SELECT * FROM users WHERE role='pm'")
            ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
            try:
                with audit["launch"](root, exe, out) as ui:
                    login(ui, "pm", creds["pm"])
                    exercise(ui, db, actor, main.settings.runner_id, out)
            finally:
                ctypes.windll.advapi32.CredDeleteW(
                    "AutoDev.Workspace/TestFixture", 1, 0
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.exe.resolve(strict=True), args.out.resolve())
