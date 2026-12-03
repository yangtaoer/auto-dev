from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class OfficialSiteTests(unittest.TestCase):
    def test_public_site_and_verified_download(self):
        script = """
from hashlib import sha256
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import main

filename = "AutoDev-test-Android.apk"
content = b"isolated-download-fixture"
release = {"file": filename, "bytes": len(content), "sha256": sha256(content).hexdigest()}
target = main.settings.data_dir / "public-downloads"
target.mkdir(parents=True)
(target / "private-file.apk").write_bytes(b"unlisted download")
with TestClient(main.app) as client, patch.object(main, "OFFICIAL_APP_RELEASE", release):
    page = client.get("/official/")
    assert page.status_code == 200 and "可验收的交付" in page.text
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    assert client.get("/official/assets/hero-copper.webp").status_code == 200
    assert client.get("/official/downloads/private-file.apk").status_code == 404
    assert client.get("/official/downloads/" + filename).status_code == 404
    (target / filename).write_bytes(content)
    download = client.get("/official/downloads/" + filename)
    assert download.status_code == 200 and download.content == content
    assert download.headers["content-type"] == "application/vnd.android.package-archive"
    assert download.headers["content-disposition"] == f'attachment; filename="{filename}"'
    (target / filename).write_bytes(b"x" * len(content))
    assert client.get("/official/downloads/" + filename).status_code == 503
    assert client.get("/api/mobile/tasks").status_code == 401
"""
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=ROOT,
                env={
                    **os.environ, "AUTODEV_ENV": "development", "AUTODEV_WORKER_ENABLED": "0",
                    "AUTODEV_DATA_DIR": directory, "AUTODEV_ALLOWED_HOSTS": "testserver",
                    "AUTODEV_REDIS_URL": "", "SMTP_HOST": "", "PYTHONIOENCODING": "utf-8",
                },
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
