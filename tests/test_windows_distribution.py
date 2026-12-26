from __future__ import annotations

import hashlib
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
        template = "".join(
            f'<a id="{x}" href="old">'
            for x in ("hero-windows", "download-windows", "windows-backup")
        )
        promoted = tools["update_links"](template, url, local)
        self.assertEqual(promoted.count(url), 2)
        self.assertEqual(promoted.count(local), 1)
        self.assertEqual(tools["update_links"](promoted, local, local).count(local), 3)
        with self.assertRaises(ValueError):
            tools["update_links"](template + template, url, local)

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
        self.assertIn("source-clip-width: root.film-ready ? 942 : 1256", ui)
        self.assertIn(
            "crop=1256:1080:0:0", (ROOT / "desktop/encode-motion.ps1").read_text("utf8")
        )
        self.assertIn(
            "clip-path: inset(0 34.584% 0 0)",
            (ROOT / "app/static/login-polish.css").read_text("utf8"),
        )
