"""Live Windows motion regression. Requires a local-fixture executable only.

Uses a disposable database and the fixture's isolated credential name. Captures
only this process's client area, without moving the system mouse. The optional
60 Hz recording is made from actual native frames in their original order.
"""

import argparse
from contextlib import contextmanager
import ctypes
from ctypes.wintypes import RECT
import json
import math
import os
from pathlib import Path
import re
import runpy
import statistics
import subprocess
import tempfile
import time
from uuid import uuid4

from PIL import ImageChops, ImageGrab, ImageStat

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "scripts/audit-desktop-pages.py"))
suite = audit["suite"]
win = suite["win"]
names = [
    v["name"]
    for v in json.loads((ROOT / "app/static/themes/catalog.json").read_text("utf8"))[
        "themes"
    ]
]
sidebar = (14, 505, 196, 645)
scene = (619, 191, 731, 281)
card = (250, 386, 730, 451)


def grab(ui):
    return ImageGrab.grab(window=ui.handle)


def measure(ui, mode, report, seconds=3.25):
    frames = []
    start = time.perf_counter()
    while time.perf_counter() - start < seconds:
        snap = grab(ui)
        frames.append(
            tuple(hash(snap.crop(box).tobytes()) for box in (sidebar, scene, card))
        )
    elapsed = time.perf_counter() - start
    result = dict(samples=len(frames), seconds=round(elapsed, 3))
    for i, key in enumerate(("rail", "scene", "card")):
        result[key] = round(
            sum(a[i] != b[i] for a, b in zip(frames, frames[1:])) / elapsed, 2
        )
    print(mode, result, flush=True)
    report[mode] = result
    return result


def post(ui, msg, x, y, keys=0):
    hwnd = ctypes.c_void_p(ui.handle)
    assert win.PostMessageW(hwnd, msg, keys, (round(y) << 16) | round(x))


def drag(ui, start, stop, duration=0.85):
    x, y = start
    post(ui, 512, x, y)
    post(ui, 513, x, y, 1)
    begin = time.perf_counter()
    for i in range(1, 55):
        u = 0.5 - 0.5 * math.cos(math.pi * i / 54)
        post(ui, 512, x + u * (stop[0] - x), y + u * (stop[1] - y), 1)
        time.sleep(max(0, begin + i * duration / 54 - time.perf_counter()))
    post(ui, 514, *stop)
    time.sleep(0.22)


def point(ui, label):
    box = ui.get(label).BoundingRectangle
    origin = ctypes.wintypes.POINT(0, 0)
    assert win.ClientToScreen(ctypes.c_void_p(ui.handle), ctypes.byref(origin))
    return (
        (box.left + box.right) // 2 - origin.x,
        (box.top + box.bottom) // 2 - origin.y,
    )


def click(ui, xy):
    post(ui, 512, *xy)
    post(ui, 513, *xy, 1)
    post(ui, 514, *xy)


def clip(ui, out, title, seconds, actions):
    # A bounded, blocking pipe avoids holding gigabytes of screen data.
    args = [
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
        "60",
        "-i",
        "pipe:0",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-threads",
        "6",
        "-crf",
        "16",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(out / f"{title}.mp4"),
    ]
    frames = set()
    with subprocess.Popen(args, stdin=subprocess.PIPE) as writer:
        start = time.perf_counter()
        for i in range(round(60 * seconds)):
            if i in actions:
                actions[i]()
            time.sleep(max(0, start + i / 60 - time.perf_counter()))
            snap = grab(ui)
            assert snap.size == (1280, 810)
            # A conversation can animate only in the bottom composer and
            # rail while the central reading pane deliberately stays still.
            frames.add(tuple(hash(snap.crop(rect).tobytes()) for rect in (
                (424,142,1110,565), (0,420,210,695), (245,588,1098,755)
            )))
            writer.stdin.write(snap.convert("RGB").tobytes())
        elapsed = time.perf_counter() - start
        writer.stdin.close()
        assert writer.wait() == 0
    print(
        title, "elapsed", round(elapsed, 3), "unique samples", len(frames), flush=True
    )
    assert len(frames) > seconds * 24 and elapsed < seconds * 1.18


def resize(ui, w, h):
    hwnd = ctypes.c_void_p(ui.handle)
    r = RECT()
    assert win.GetWindowRect(hwnd, ctypes.byref(r))
    x, y = grab(ui).size
    assert win.SetWindowPos(
        hwnd, 0, 12, 4, w + r.right - r.left - x, h + r.bottom - r.top - y, 0x14
    )
    audit["wait"](lambda: grab(ui).size == (w, h))
    time.sleep(0.63)


def reveal_settings(ui):
    # Small windows stack the sections. Send wheel input to this fixture only.
    if ui.find("打开剧场"):
        return
    hwnd = ctypes.c_void_p(ui.handle)
    origin = ctypes.wintypes.POINT(439, 410)
    assert win.ClientToScreen(hwnd, ctypes.byref(origin))
    post(ui, 512, 439, 410)
    for _ in range(11):
        win.PostMessageW(
            hwnd, 522, (-120 << 16), ((origin.y & 65535) << 16) | (origin.x & 65535)
        )
        time.sleep(0.14)
        if ui.find("打开剧场"):
            return
    ui.expect("打开剧场")


def effects(ui, out, report, video):
    assert not ui.find("打开剧场")
    ui.shot("dashboard")
    stats = measure(ui, "working", report)
    assert stats["rail"] > 12 and stats["scene"] > 14
    if video:
        clip(ui, out, "dashboard", 8, {})
    ui.click("收起菜单")
    ui.shot("folded")
    ui.click("展开菜单")
    ui.click("设置")
    ui.expect("实时 3D")
    ui.click("打开剧场")
    ui.expect("退出剧场")
    ui.expect(names[0])
    time.sleep(2)
    if video:
        triggers = {
            name: point(ui, name)
            for name in ("旋转跳跃", "节拍舞步", "飞行巡游", "下一场景", "视角复位")
        }
        sequence = {}
        for n in range(10):
            if n:
                sequence[n * 210] = lambda: click(ui, triggers["下一场景"])
            key = ("旋转跳跃", "节拍舞步", "飞行巡游")[n % 3]
            sequence[n * 210 + 55] = lambda k=key: click(ui, triggers[k])
        clip(ui, out, "theatre", 35, sequence)
        ui.expect(names[-1])
        ui.click("下一场景")
    for i, name in enumerate(names):
        ui.expect(name)
        ui.expect(f"{i + 1} / 10")
        ui.shot("scene-%02d" % i)
        a = grab(ui).crop((400, 180, 877, 635))
        time.sleep(0.4)
        b = grab(ui).crop((400, 180, 877, 635))
        delta = round(
            statistics.mean(ImageStat.Stat(ImageChops.difference(a, b)).mean), 2
        )
        assert delta > 1.0, (name, delta)
        report.setdefault("theatre", {})[name] = delta
        ui.click("下一场景")
    ui.expect("1 / 10")
    ui.click("上一场景")
    ui.expect("10 / 10")
    ui.click("下一场景")
    ui.expect("1 / 10")
    drag(ui, (474, 400), (866, 442))
    ui.shot("orbit")
    ui.click("视角复位")
    for i, label in enumerate(("旋转跳跃", "节拍舞步", "飞行巡游")):
        ui.click(label)
        ui.shot("action-%d" % i)
    ui.click("自动轮播")
    ui.expect("暂停轮播")
    time.sleep(9)
    ui.expect("2 / 10")
    ui.click("暂停轮播")
    ui.click("退出剧场")
    ui.expect("打开剧场")
    ui.click("任务总览")
    for w, h in ((820, 560), (1600, 960), (1280, 810)):
        resize(ui, w, h)
        ui.shot(f"dashboard-{w}")
        ui.click("设置")
        reveal_settings(ui)
        ui.click("打开剧场")
        ui.shot(f"theatre-{w}")
        ui.click("退出剧场")
        ui.click("任务总览")
    ui.click("设置")
    ui.expect("节能动画")
    ui.shot("settings")
    ui.toggle("节能动画")
    ui.click("任务总览")
    time.sleep(1.3)
    eco = measure(ui, "eco", report, 2.2)
    assert 1 < eco["scene"] < 39
    ui.click("设置")
    ui.toggle("节能动画")
    ui.toggle("减少动态效果")
    ui.click("任务总览")
    time.sleep(1.3)
    ui.expect("最近任务")
    quiet = measure(ui, "reduced", report, 2)
    assert quiet["scene"] == 0 and quiet["rail"] == 0
    ui.shot("reduced")
    ui.click("设置")
    ui.toggle("减少动态效果")
    ui.click("任务总览")
    ui.expect("最近任务")
    ui.shot("restored")


@contextmanager
def login(root, exe, out, password):
    ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
    with audit["launch"](root, exe, out) as ui:
        ui.enter(0, "pm")
        ui.enter(1, password)
        ui.click("进入工作台")
        ui.expect("最近任务")
        time.sleep(1.6)
        yield ui


def run(exe, out, video):
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    out.mkdir(parents=True, exist_ok=True)
    log = out / "frames.log"
    log.write_text("", encoding="utf8")
    report = {}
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
        with audit["server"](main.app):
            audit["seed"](db, main)
            with login(root, exe, out, password) as ui:
                effects(ui, out, report, video)
            with db.transaction() as c:
                c.execute(
                    "UPDATE delivery_requests SET status='waiting_input' WHERE status='developing'"
                )
            with login(root, exe, out, password) as ui:
                ui.shot("waiting")
                assert measure(ui, "waiting", report)["rail"] > 9
            os.environ["AUTODEV_QA_RENDERER"] = "winit-software"
            with login(root, exe, out, password) as ui:
                ui.expect("最近任务")
                ui.shot("software")
                stats = measure(ui, "software", report, 2.4)
                assert stats["scene"] > 5 and stats["rail"] > 5
                ui.click("设置")
                ui.click("打开剧场")
                ui.expect("兼容模式")
                ui.shot("software-theatre")
                ui.click("退出剧场")
        ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
    samples = re.findall(
        r"fps=(\d+) p95=([\d.]+).*?scene=(\d+) deck=(true|false)", log.read_text("utf8")
    )
    assert {int(s) for _, _, s, d in samples if d == "true"} == set(range(10))
    report["theatre_fps_median"] = statistics.median(
        int(f) for f, _, _, d in samples if d == "true"
    )
    report["theatre_p95_ms_median"] = statistics.median(
        float(t) for _, t, _, d in samples if d == "true"
    )
    print(json.dumps(report, ensure_ascii=False))
    (out / "results.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--video", action="store_true")
    opts = parser.parse_args()
    run(opts.exe.resolve(), opts.out.resolve(), opts.video)
