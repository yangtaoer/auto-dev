"""Verify offer discovery and mirror fallback with a signed, inert loopback sample.

Run with the installed /DFIXTURE client and its login.mjpg. This never clicks
install, contacts OSS, or modifies an installed file. Uses the isolated signing
domain, server, credential slot and application directory of the UI tests.
"""

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import threading
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
suite = runpy.run_path(str(ROOT / "scripts/check-windows-workspace.py"))
wait = suite["wait"]


def check(exe, out, folder):
    assert exe.name == "AutoDev.exe" and b"http://127.0.0.1:28941" in exe.read_bytes()
    assert (exe.parent / "Uninstall.exe").exists()
    out.mkdir(exist_ok=True, parents=True)
    version = (ROOT / "VERSION").read_text().strip()
    base, build = version.rsplit(".", 1)
    target = f"{base}.{int(build) + 1}"
    film = (exe.parent / "login.mjpg").read_bytes()
    before, after = b"MZ-local-fixture", b"not-an-executable"
    data = before + film + after
    meta = dict(
        version=target,
        bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        media_offset=len(before),
        media_bytes=len(film),
        media_sha256=hashlib.sha256(film).hexdigest(),
    )
    path = folder / "sample.json"
    def sign(info):
        path.write_text(json.dumps(info), encoding="utf-8")
        info["signature"] = subprocess.check_output(
            [
                "pwsh.exe",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ROOT / "desktop/sign-update.ps1"),
                "-Manifest",
                str(path),
                "-Fixture",
            ],
            encoding="utf-8",
        ).strip()

    current = dict(meta, version=version)
    sign(current)
    sign(meta)
    password = uuid4().hex
    os.environ.update(
        AUTODEV_DATA_DIR=str(folder / "db"),
        AUTODEV_ENV="development",
        AUTODEV_WORKER_ENABLED="0",
        AUTODEV_SEED_DEMO="1",
        AUTODEV_REDIS_URL="",
        AUTODEV_ALLOWED_HOSTS="127.0.0.1",
        AUTODEV_ENV_FILE=str(folder / "no-env"),
        SMTP_HOST="",
        BOOTSTRAP_PM_PASSWORD=password,
        BOOTSTRAP_ADMIN_PASSWORD=uuid4().hex,
    )
    from app import main
    from fastapi import Response

    assert main.settings.data_dir == folder / "db"
    mirror = "/" + main.windows_distribution.object_key(target, meta["sha256"])
    original = f"/official/downloads/AutoDev-{target}-Windows-x64-Setup.exe"
    segments = [
        f"bytes=0-{len(before) - 1}",
        f"bytes={len(before) + len(film)}-{len(data) - 1}",
    ]
    events = []
    hold = threading.Event()
    published = threading.Event()
    checked = threading.Event()
    scenario = "corrupt"

    @main.app.middleware("http")
    async def serve(req, call):
        import asyncio

        p = req.url.path
        if p in (mirror, original, "/api/desktop/update"):
            assert not any(req.headers.get(k) for k in ("cookie", "authorization"))
        if p == "/api/desktop/update":
            assert "no-cache" in req.headers.get("cache-control", "")
            available = published.is_set()
            checked.set()
            return Response(
                json.dumps({"update": meta if available else current, "windows_oss": True}),
                media_type="application/json",
            )
        if p not in (mirror, original):
            return await call(req)
        ran = req.headers.get("range", "")
        events.append((p, ran))
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", ran)
        assert match and ran in segments, ran
        start, end = map(int, match.groups())
        if p == mirror and scenario == "offline":
            return Response(status_code=503)
        if ran == segments[1] and scenario == "mirror":
            await asyncio.to_thread(hold.wait, 15)
        chunk = data[start : end + 1]
        if p == mirror and scenario == "corrupt":
            chunk = chunk[:-1] + bytes([chunk[-1] ^ 1])
        return Response(
            chunk,
            status_code=206,
            headers={"Content-Range": f"bytes {start}-{end}/{len(data)}"},
        )

    def clear():
        ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)

    with suite["server"](main.app):
        for scenario in ("corrupt", "offline", "mirror"):
            clear()
            events.clear()
            appdata = folder / scenario
            appdata.mkdir()
            with suite["launch"](appdata, exe, out) as ui:
                if scenario == "corrupt":
                    assert checked.wait(10)
                    assert not ui.has("可升级至")
                else:
                    ui.expect("可升级至 " + target)
                assert not ui.has("AI 生成")
                if scenario == "mirror":
                    ui.shot("login-offer")
                ui.enter(0, "pm")
                ui.enter(1, password)
                ui.click("进入工作台")
                ui.expect("系统问答")
                if scenario == "corrupt":
                    # Publish only after the workspace is open. No restart or manual check.
                    assert not ui.has("可升级至")
                    published.set()
                    wait(lambda: ui.has("可升级至 " + target), timeout=55)
                    assert not events, "checking for a release must not start a download"
                ui.expect("可升级至 " + target)
                if scenario == "mirror":
                    ui.shot("toolbar")
                    ui.click("交付记录")
                    ui.expect("查询全部记录")
                    ui.expect("可升级至 " + target)
                    hwnd = ctypes.c_void_p(ui.handle)
                    suite["win"].SetWindowPos(hwnd, 0, 0, 0, 836, 605, 0x16)
                    ui.shot("narrow")
                    suite["win"].SetWindowPos(hwnd, 0, 0, 0, 1296, 849, 0x16)
                ui.click("可升级至")
                ui.expect("下载更新")
                ui.click("关闭升级窗口")
                ui.click("可升级至")
                ui.click("下载更新")
                if scenario == "mirror":
                    try:
                        wait(lambda: len(events) == 2)
                        ui.click("关闭升级窗口")
                        ui.expect("正在下载更新")
                        ui.shot("receiving")
                    finally:
                        hold.set()
                    ui.expect("重启升级至")
                    ui.shot("ready")
                    ui.click("重启升级至")
                ui.expect("已复用")
                ui.expect("重启并安装")
                ui.click("关闭升级窗口")
                ui.expect("重启升级至 " + target)
                if scenario == "corrupt":
                    assert events == [(mirror, r) for r in segments] + [
                        (original, r) for r in segments
                    ]
                elif scenario == "offline":
                    assert events == [(mirror, segments[0])] + [
                        (original, r) for r in segments
                    ]
                else:
                    assert events == [(mirror, r) for r in segments]
                (stored,) = list(appdata.rglob("AutoDev-*.exe"))
                assert stored.read_bytes() == data
                print(
                    scenario,
                    "verified",
                    len(events),
                    "credential-free requests; badge available, progress and restart",
                    flush=True,
                )
            clear()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("exe", type=Path)
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            check(args.exe.resolve(strict=True), args.out.resolve(), Path(tmp))
    finally:
        ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)
