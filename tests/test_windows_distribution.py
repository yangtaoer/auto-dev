from __future__ import annotations

import hashlib
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from app.services import windows_distribution as windows


ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", sys.path.copy()):
    tools = runpy.run_path(str(ROOT / "scripts/sync-client-releases.py"))


class WindowsDistributionTests(unittest.TestCase):
    def test_manual_installs_do_not_retarget_online_updates(self):
        site = ROOT / "app/official_site"
        catalog = json.loads((site / "releases.json").read_text("utf8"))
        version, install = catalog["version"], catalog["windows_install"]
        page = (site / "index.html").read_text("utf8")
        self.assertEqual(tools["install_links"](page, install, version), page)
        self.assertEqual(page.count(" download>"), 3)
        self.assertIn(install["files"]["zip"]["url"], page)
        self.assertNotIn(catalog["windows_update"]["sha256"], page)
        with self.assertRaisesRegex(ValueError, "matching Windows"):
            tools["install_links"](page, install, version + "1")
        for key, prop, bad in (
            ("cert", "sha256", "0" * 64),
            ("setup", "url", "https://example.invalid/installer.exe"),
            ("zip", "url", install["files"]["setup"]["url"]),
            ("verify", "url", "file:///tmp/verify.txt"),
        ):
            with (
                patch.dict(install["files"][key], {prop: bad}),
                self.assertRaises(ValueError),
            ):
                tools["install_links"](page, install, version)

    def test_mirror_identity_and_fallback(self):
        v, digest = "1.0-Beta.7", "a" * 64
        url = windows.public_url(v, digest)
        self.assertEqual(
            url,
            f"{windows.ORIGIN}/autodev-static/v1/windows/{digest}/AutoDev-{v}-Windows-x64-Setup.exe",
        )
        for version, sha in [
            (v + "?", digest),
            ("../" + v, digest),
            (v, ""),
            (v, digest[:-1] + "/"),
        ]:
            with self.assertRaises(ValueError):
                windows.public_url(version, sha)
        local = "./downloads/AutoDev-1.0-Beta.7-Windows-x64-Setup.exe"
        template = (
            '<a id="download-windows" href="old" download>桌面端</a>'
            '<a id="client-windows" href="old" download>下载 Windows 版</a>'
            '<a id="download-apk" href="old" download>移动端</a>'
            '<a id="open-web" href="/">网页版</a>'
        )
        version = "1.0-Beta.7"
        promoted = tools["update_download"](template, url, version)
        self.assertEqual(promoted.count(url), 2)
        self.assertIn(
            'href="./downloads/AutoDev-1.0-Beta.7-Android-debug.apk"', promoted
        )
        self.assertEqual(
            tools["update_download"](promoted, local, version).count(local), 2
        )
        for bad in (
            "",
            promoted + template,
            promoted + '<a href="more.zip" download>extra</a>',
            promoted.replace('id="open-web"', ""),
            promoted.replace('id="download-apk"', ""),
        ):
            with self.assertRaises(ValueError):
                tools["update_download"](bad, url, version)

    def test_publisher_checks_anonymous_full_and_partial_requests(self):
        data = b"MZ" + bytes(range(256)) * 10
        filename = Path("AutoDev-1.0-Beta.7-Windows-x64-Setup.exe")
        digest = hashlib.sha256(data).hexdigest()
        settings = SimpleNamespace(
            oss_enabled=True,
            oss_prefix="autodev",
            oss_bucket="auto-dev-oss",
            oss_endpoint="https://oss-cn-chengdu.aliyuncs.com",
        )
        damaged = False
        calls = []

        def serve(req):
            self.assertNotIn("authorization", req.headers)
            self.assertNotIn("cookie", req.headers)
            calls.append((req.method, req.headers.get("range")))
            if req.method == "HEAD":
                return httpx.Response(
                    200,
                    headers={
                        "Content-Length": str(len(data)),
                        "Content-Disposition": f'attachment; filename="{filename.name}"',
                        "Content-Type": "application/octet-stream",
                        "Cache-Control": "public, max-age=31536000, immutable",
                    },
                )
            if "range" in req.headers:
                a, b = map(int, req.headers["range"][6:].split("-"))
                return httpx.Response(
                    206,
                    content=data[a : b + 1],
                    headers={"Content-Range": f"bytes {a}-{b}/{len(data)}"},
                )
            return httpx.Response(200, content=data[:-1] + b"!" if damaged else data)

        def publish():
            http = httpx.Client(transport=httpx.MockTransport(serve))
            with (
                patch("app.config.settings", settings),
                patch("httpx.Client", return_value=http),
            ):
                tools["publish_windows"](filename, "1.0-Beta.7", digest, data)

        publish()
        self.assertEqual(
            calls,
            [
                ("HEAD", None),
                ("GET", "bytes=0-1023"),
                ("GET", "bytes=1538-2561"),
                ("GET", None),
            ],
        )
        damaged = True
        with self.assertRaisesRegex(RuntimeError, "verification failed"):
            publish()

    def test_login_picture_is_confined_to_the_animation(self):
        ui = (ROOT / "desktop/ui/login.slint").read_text("utf8")
        self.assertNotRegex(ui, r"AI\s*生成")
        self.assertIn("image-fit: cover", ui)
        self.assertNotIn("source-clip-", ui)
        self.assertNotIn("Drift", ui)
        pack = (ROOT / "desktop/encode-motion.ps1").read_text("utf8")
        self.assertIn("login-seasons.jpg", pack)
        self.assertNotIn(".mp4", pack)
        css = (ROOT / "app/static/login-polish.css").read_text("utf8")
        self.assertIn("grid-area: 1 / 1", css)
        self.assertIn("object-fit: cover", css)
        self.assertIn("object-position: center", css)
        self.assertNotIn("clip-path: inset", css)
