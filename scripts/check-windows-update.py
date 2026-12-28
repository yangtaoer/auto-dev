"""Exercise the actual signed upgrade in a disposable, already installed /DFIXTURE client.

Use two --features local-fixture builds packaged with /DFIXTURE. Install the old
one via its directory page, then supply its path and the newer QA installer.
Do not point this at a real account or a production installation.
"""

import ctypes
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
import winreg


def check(installed, installer, out):
    suite = runpy.run_path(str(Path(__file__).with_name("check-windows-workspace.py")))
    UI, wait, win, title = (suite[k] for k in ["UI", "wait", "win", "TITLE"])
    assert not win.FindWindowW(None, title)
    assert (
        installed.name == "AutoDev.exe"
        and b"http://127.0.0.1:28941" in installed.read_bytes()
    )
    key = r"Software\AutoDev\TestInstallation"

    def registration():
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as item:
            return (
                winreg.QueryValueEx(item, "DisplayVersion")[0],
                Path(winreg.QueryValueEx(item, "InstallLocation")[0]),
            )

    old, folder = registration()
    assert folder == installed.parent
    meta = json.loads(installer.with_suffix(".update.json").read_bytes())
    assert hashlib.sha256(installer.read_bytes()).hexdigest() == meta["sha256"]
    assert meta["version"] != old
    assert b"AutoDev QA" in installer.read_bytes().replace(b"\0", b"")
    out.mkdir(parents=True,exist_ok=True)
    previous = hashlib.sha256(installed.read_bytes()).hexdigest()
    password = uuid4().hex
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as raw:
        root = Path(raw)
        os.environ.update(
            AUTODEV_DATA_DIR=str(root / "db"),
            AUTODEV_ENV="development",
            AUTODEV_WORKER_ENABLED="0",
            AUTODEV_SEED_DEMO="1",
            AUTODEV_REDIS_URL="",
            BOOTSTRAP_PM_PASSWORD=password,
            BOOTSTRAP_ADMIN_PASSWORD=uuid4().hex,
            AUTODEV_ALLOWED_HOSTS="127.0.0.1",
            AUTODEV_ENV_FILE=str(root / "none"),
            SMTP_HOST="",
        )
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from app import main
        from fastapi import Response

        assert main.settings.data_dir == root / "db"
        name = installer.name
        entry = dict(
            bytes=meta["bytes"],
            media_type="application/octet-stream",
            sha256=meta["sha256"],
        )
        main._official_catalog.update(
            version=meta["version"], windows_update=meta, packages={name: entry}
        )
        main.OFFICIAL_PACKAGES[name] = entry
        target = main.settings.data_dir / "public-downloads" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(installer, target)
        ranges = []
        damage = True

        @main.app.middleware("http")
        async def inspect(req, next_call):
            response = await next_call(req)
            if (
                req.url.path.startswith("/official/downloads/")
                or req.url.path == "/api/desktop/update"
            ):
                assert "cookie" not in req.headers
            if req.url.path.startswith("/official/downloads/"):
                assert req.url.path.endswith(name)
                ranges.append((req.headers.get("range"), response.status_code))
                if damage:
                    data = b"".join([chunk async for chunk in response.body_iterator])
                    return Response(
                        data[:-1] + bytes([data[-1] ^ 1]),
                        status_code=response.status_code,
                        headers=dict(response.headers),
                    )
            return response

        user32 = ctypes.windll.user32
        ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)

        def window():
            return win.FindWindowW(None, title)

        try:
            with suite["server"](main.app):
                proc = subprocess.Popen(
                    [installed], env=dict(os.environ, LOCALAPPDATA=raw), cwd=folder
                )
                ui = UI(wait(window), out)
                ui.expect("进入工作台")
                # The top-level window can be exposed before the two native
                # editors finish startup on a cold machine.
                wait(lambda:len(ui.edits())==2)
                time.sleep(0.85)
                ui.enter(0, "pm")
                ui.enter(1, password)
                ui.click("进入工作台")
                ui.expect("系统问答")
                ui.click("设置")
                ui.click("在线升级")
                ui.expect("下载更新")
                ui.shot("upgrade-available")
                ui.click("下载更新")
                ui.expect("校验失败")
                assert hashlib.sha256(installed.read_bytes()).hexdigest() == previous
                print(
                    "Corrupted transfer rejected, old installation intact.", flush=True
                )
                damage = False
                ranges.clear()
                ui.click("重试")
                ui.click("下载更新")
                ui.expect("重启并安装")
                ui.expect("已复用")
                ui.shot("upgrade-ready")
                assert ranges == [
                    (f"bytes=0-{meta['media_offset'] - 1}", 206),
                    (
                        f"bytes={meta['media_offset'] + meta['media_bytes']}-{meta['bytes'] - 1}",
                        206,
                    ),
                ], ranges
                print(
                    "Verified byte ranges with no session cookie",
                    ranges,
                    "bytes reused",
                    meta["media_bytes"],
                    flush=True,
                )
                ui.click("重启并安装")
                assert proc.wait(timeout=25) == 0
                wait(lambda: registration() == (meta["version"], folder), timeout=50)
                ui = UI(wait(window), out)
                ui.expect("系统问答")
                ui.expect(meta["version"])
                ui.shot("upgrade-reopened")
                assert hashlib.sha256(installed.read_bytes()).hexdigest() != previous
                assert (folder / "login.mjpg").is_file()
                print(
                    "New version launched, saved session and selected directory retained.",
                    flush=True,
                )
                ui.click("设置")
                ui.click("在线升级")
                ui.expect("已是最新版本")
        except Exception:
            if window():
                ui = UI(window(), out)
                ui.shot("upgrade-issue")
                ui.dump()
            raise
        finally:
            if window():
                user32.PostMessageW(ctypes.c_void_p(window()), 16, 0, 0)
                wait(lambda: not window())
            ctypes.windll.advapi32.CredDeleteW("AutoDev.Workspace/TestFixture", 1, 0)


if __name__ == "__main__":
    check(*(Path(arg).resolve() for arg in sys.argv[1:4]))
