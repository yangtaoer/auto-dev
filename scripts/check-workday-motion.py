"""Natural idle, UI and delivery motion on an isolated Windows workspace.

Uses real native frames and Windows accessibility actions. The only writes
outside the fixture window are to a disposable loopback controller and output
folder. Never launch the production app or send an external task.
"""

import argparse
import ctypes
import json
import os
import re
import runpy
import statistics
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from PIL import ImageChops, ImageStat

HERE = Path(__file__).resolve().parent
tools = runpy.run_path(str(HERE / "check-live-effects.py"))
audit = tools["audit"]
grab, post, click, point = [tools[k] for k in ("grab", "post", "click", "point")]
win = tools["win"]


def idle(log):
    return re.findall(r"^motion t=[\d.]+ Free (\w+)", log.read_text("utf8"), re.M)


def wait_for(log, reason, pos=0, timeout=18):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        tail = log.read_text("utf8")[pos:]
        if f" {reason} " in tail:
            return
        time.sleep(0.12)
    raise AssertionError(("Missing response", reason, tail[-500:]))


def regions(ui, folder, label, boxes, duration=2.2):
    # A frame callback can fire while a subtree stays motionless. Check pixels
    # independently in each region. Avoid the caret and window-frame clock.
    samples = []
    t = time.perf_counter()
    first = grab(ui)
    assert first.size == (1280, 810)
    while time.perf_counter() - t < duration:
        img = grab(ui)
        samples.append([hash(img.crop(b).tobytes()) for b in boxes.values()])
    elapsed = time.perf_counter() - t
    stats = {}
    for i, (name, b) in enumerate(boxes.items()):
        rate = sum(a[i] != z[i] for a, z in zip(samples, samples[1:])) / elapsed
        delta = ImageStat.Stat(ImageChops.difference(first.crop(b), img.crop(b))).mean
        stats[name] = round(rate, 2)
        if name == "brand":
            # Only the avatar, not the brand mark above it, may move.
            assert rate == 0 and first.crop(b).getcolors(maxcolors=48) is None
        else:
            assert rate > 1 and max(delta) > 0.02, (label, name, rate, delta)
    print(label, stats, flush=True)
    img.save(folder / (label + ".png"))
    return stats


def observe(ui, db, ids, out, log, video, long_run):
    results = {}
    assert not ui.find("打开剧场") and not ui.find("换个动作")
    wait_for(log, "Hello")
    boxes = {
        "brand": (46, 15, 167, 60),
        "footer": (636, 777, 849, 809),
        "rail": (22, 507, 191, 650),
        "running": (619, 194, 735, 278),
        "waiting": (1137, 192, 1240, 278),
        "timeline": (251, 388, 723, 452),
        "totals": (241, 9, 614, 53),
        "margin": (1258, 101, 1279, 681),
    }
    results["work"] = regions(ui, out, "work", boxes, 3.25)
    if video:
        tools["clip"](ui, out, "everyday", 15, {})
    if long_run:
        # Keep just the simulated runner's heartbeat alive while recording an
        # uninterrupted, unattended shuffle cycle. Do not drive any UI input.
        start = time.monotonic()
        refreshed = start - 25
        seen = set()
        while time.monotonic() - start < 174:
            if time.monotonic() - refreshed > 20:
                with db.transaction() as c:
                    c.execute(
                        "UPDATE runners SET last_seen_at=? WHERE runner_id='DEMO'",
                        (db.utc_now(),),
                    )
                refreshed = time.monotonic()
            for action in idle(log):
                if action not in seen:
                    seen.add(action)
                    time.sleep(1.02)
                    grab(ui).crop((7, 500, 204, 660)).save(out / f"pose-{action}.png")
            if len(seen) >= 30:
                break
            time.sleep(0.2)
        seq = idle(log)[:30]
        assert len(set(seq)) == 30, seq
        results["automatic"] = seq
        print("Autonomous cycle", len(seq), len(set(seq)), flush=True)
    # Baseline is deliberately collected without touching the character.
    for status, signal in [
        ("waiting_input", "Attention"),
        ("failed", "Fault"),
        ("delivered", "Delivered"),
    ]:
        bookmark = len(log.read_text("utf8"))
        with db.transaction() as c:
            c.execute(
                "UPDATE delivery_requests SET status=?,updated_at=? WHERE id=?",
                (status, db.utc_now(), ids["task"]),
            )
        wait_for(log, signal, bookmark, 26)
        time.sleep(0.84)
        grab(ui).save(out / (signal + ".png"))
        print(status, signal, flush=True)

    def visit(name, reason, screen):
        mark = len(log.read_text("utf8"))
        ui.click(name)
        wait_for(log, reason, mark, 6)
        time.sleep(0.63)
        grab(ui).save(out / (screen + ".png"))

    visit("交付记录", "Reading", "records")
    visit("查询全部记录", "Inspect", "sheet")
    results["sheet"] = regions(
        ui, out, "dialog", {"header": (667, 47, 1081, 337)}, 1.75
    )
    visit("选择开始日期", "Calendar", "date")
    ui.click("上个月")
    ui.shot("month")
    win.PostMessageW(ctypes.c_void_p(ui.handle), 256, 27, 0)
    win.PostMessageW(ctypes.c_void_p(ui.handle), 257, 27, 0)
    time.sleep(0.5)
    if ui.find("关闭弹窗"):
        ui.click("关闭弹窗")
    visit("设置", "Options", "settings")
    visit("每日填报", "Record", "daily")
    visit("系统问答", "Chat", "chat")
    ui.expect("发送")
    mark = len(log.read_text("utf8"))
    editor = next(node for node in ui.edits() if "问题或绘图描述" in node.Name)
    editor.GetValuePattern().SetValue("请说明本次需求的验收范围")
    wait_for(log, "Compose", mark)
    ui.shot("compose")
    mark = len(log.read_text("utf8"))
    ui.click("发送")
    wait_for(log, "Think", mark, 10)
    ui.shot("think")
    visit("创意工坊", "Theme", "studio")
    ui.click("任务总览")
    ui.expect("最近任务")
    time.sleep(1)
    pos = len(log.read_text("utf8"))
    ui.enter(0, "调整")
    wait_for(log, "Find", pos, 8)
    ui.shot("filter")
    ui.enter(0, "")
    ui.click("任务总览")
    time.sleep(1.5)
    hwnd = ctypes.c_void_p(ui.handle)
    win.ShowWindow(hwnd, 6)
    time.sleep(0.55)
    assert win.IsIconic(hwnd)
    count = len(log.read_text("utf8"))
    time.sleep(2.15)
    assert len(log.read_text("utf8")) == count, "minimized window animated"
    win.ShowWindow(hwnd, 9)
    time.sleep(2.1)
    assert len(log.read_text("utf8")) > count
    ui.shot("resume")
    results["pause_and_resume"] = True
    return results


def run(exe, out, video, long_run):
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    out.mkdir(parents=True, exist_ok=True)
    log = out / "motion.log"
    log.write_text("", encoding="utf8")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root, password = Path(tmp), uuid4().hex
        os.environ.update(
            AUTODEV_ENV="development",
            AUTODEV_ENV_FILE=tmp + "/none",
            AUTODEV_DATA_DIR=tmp + "/db",
            AUTODEV_WORKER_ENABLED="0",
            AUTODEV_REDIS_URL="",
            AUTODEV_SEED_DEMO="1",
            AUTODEV_ALLOWED_HOSTS="127.0.0.1",
            BOOTSTRAP_ADMIN_PASSWORD=uuid4().hex,
            BOOTSTRAP_PM_PASSWORD=password,
            SMTP_HOST="",
            AUTODEV_RENDER_LOG=str(log),
            AUTODEV_QA_RENDERER="auto",
        )
        from app import db, main

        assert main.settings.data_dir == root / "db"
        try:
            with audit["server"](main.app):
                ids = audit["seed"](db, main)
                with tools["login"](root, exe, out, password) as ui:
                    result = observe(ui, db, ids, out, log, video, long_run)
        finally:
            ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
    values = re.findall(r"fps=(\d+) p95=([\d.]+)", log.read_text("utf8"))
    result["fps_median"] = statistics.median(int(f) for f, t in values)
    result["p95_median_ms"] = statistics.median(float(t) for f, t in values)
    result["seconds_sampled"] = len(values)
    print(result)
    (out / "motion.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--video", action="store_true")
    parser.add_argument("--full-cycle", action="store_true")
    opt = parser.parse_args()
    run(opt.exe.resolve(), opt.out.resolve(), opt.video, opt.full_cycle)
