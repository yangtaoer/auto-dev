from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class OfficialSiteTests(unittest.TestCase):
    def test_public_architecture_tour_and_three_clients(self):
        script = """
import tempfile
from pathlib import Path
from hashlib import sha256
from html.parser import HTMLParser
import plistlib
import json
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import main

class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.downloads = []
        self.assets = set()
        self.text = []
        self.chapters = []
        self.chapter_links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        assert tag not in {"details", "summary", "code"}
        href = attrs.get("href", "")
        if tag == "article" and attrs.get("class") == "story-chapter":
            self.chapters.append(attrs["id"])
        if tag == "a" and href.startswith("#story-"):
            self.chapter_links.append(href[1:])
        src = attrs.get("src", "")
        if tag == "a" and ("download" in attrs or href.endswith((".zip",".exe",".txt",".cer",".apk",".hap",".mobileconfig"))):
            self.downloads.append((attrs.get("id"),href))
        if tag == "img" and src.startswith("./assets/"):
            self.assets.add(src[1:])

    def handle_data(self, text):
        self.text.append(text)

target = main.settings.data_dir / "public-downloads"
target.mkdir(parents=True)
(target / "private-file.apk").write_bytes(b"unlisted download")
with TestClient(main.app) as client:
    page = client.get("/official/")
    assert page.status_code == 200 and "自主研发交付平台" in page.text
    for path in ("/official/", "/official/index.html", "/official/releases.json"):
        fresh = client.get(path)
        assert fresh.status_code == 200 and fresh.headers["cache-control"] == "no-cache", path
        revalidated = client.get(path, headers={"If-None-Match": fresh.headers["etag"]})
        assert revalidated.status_code == 304 and revalidated.headers["cache-control"] == "no-cache", path
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    # Validate the live OSS URLs as well as every self-hosted fallback. The
    # public catalog remains same-origin so updates are backward compatible.
    site=main.OFFICIAL_SITE
    local=main.official_assets.document(site,False).body.decode()
    active=main.official_assets.document(site,True)
    assert active.body==page.content or not main.settings.ui_media_enabled
    assets=json.loads((site/"oss.json").read_text("utf8"))["files"]
    origin=f"{main.official_assets.ORIGIN}/{main.official_assets.PREFIX}/{main.official_assets.revision(assets)}/"
    html=active.body.decode()
    assert len(assets)==30 and 'official.css' in assets and 'official.js' in assets
    with patch.object(main.official_assets,"sources",return_value="changed"):
        assert main.official_assets.document(site,True).body.decode()==local
    assert all(f'src="./assets/{name}"' not in html for name in main.official_assets.MEDIA)
    assert 'id="relay-film"' in html and 'id="preview-gallery"' in html
    assert f'data-official-root="{origin}"' in html
    assert f'src="{origin}official.js"' in html and f'href="{origin}official.css"' in html
    assert origin + "official.js" in active.csp and "'unsafe-inline'" not in active.csp
    for name in main.official_assets.MEDIA:
        assert origin+"assets/"+name in html or name in {
            "tour-admin.webp","tour-submit.webp","tour-board.webp","tour-delivery.webp",
            "relay-core.webp","relay-open.webp","windows-stories.webp","windows-qa.webp",
            "web-requests.webp","web-analytics.webp",
        }
        assert sha256((site/"assets"/name).read_bytes()).hexdigest()==assets["assets/"+name]
    assert html.count('href="./downloads/') == 1 and local.count('id="brand-film"') == 1
    profile_name = "AutoDev-iOS-Web-App.mobileconfig"
    catalog = client.get("/official/releases.json").json()["packages"]
    assert {"apk", "hap", "zip", "exe"} == {name.rsplit(".", 1)[1] for name in catalog}
    windows = f"AutoDev-{main.app.version}-Windows-x64-Setup.exe"
    assert catalog[windows]["media_type"] == "application/octet-stream"
    assert main._official_catalog["windows_update"]["sha256"] == catalog[windows]["sha256"]
    install = main._official_catalog["windows_install"]
    assert install["version"] == main.app.version and install["publisher"] == "Theo Yang"
    files = install["files"]
    for key, suffix in (("zip","FirstInstall.zip"),("setup","Setup.exe"),("cert","Theo-Yang.cer"),("verify","Verify.txt")):
        url = main.windows_distribution.public_url(main.app.version, files[key]["sha256"]).removesuffix("Setup.exe") + suffix
        assert files[key]["url"] == url and files[key]["bytes"] > 0
    for doc in (html, page.text, local):
        links = Links()
        links.feed(doc)
        apk = f"AutoDev-{main.app.version}-Android-debug.apk"
        assert apk in catalog
        assert links.downloads == [("download-windows", files["zip"]["url"]), ("client-windows", files["zip"]["url"]), ("download-apk", "./downloads/" + apk)]
        assert links.chapter_links == links.chapters == ["story-intake", "story-validation", "story-receipt"]
        assert doc.count('id="open-web" href="/"') == 1 and 'href="#clients"' in doc
        assert 'href="/mobile/"' not in doc
        assert all(term not in doc for term in ("iOS", "HarmonyOS", ".hap", ".mobileconfig"))
        assert 'id="brand-film"' in doc and 'id="relay-film"' in doc
        assert 'class="back-top"' in doc and 'aria-label="回到顶部"' in doc
        assert 'core-exploded.webp' not in doc and 'id="engine-optics"' not in doc
        assert '进入工作台' not in doc and '产品演示' not in doc
        assert doc.count('class="handset"') == 2 and 'tour-home-admin.webp' in doc
        parts = ["hero-title", "workflow", "platform", "clients", "client-windows", "download-apk", "open-web"]
        positions = [doc.index(f'id="{i}"') for i in parts]
        assert positions == sorted(positions)
        text = " ".join(links.text)
        assert all(term not in text for term in ("证书", "校验", "提醒", "说明", "尚未发布", "安装", "自签名", "SHA-256", "描述文件"))
        assert all(term in text for term in ("云端调度","本地执行","DevCore","桌面端","移动端","网页版","Android APK"))
    assert "media-src 'self'" in page.headers["Content-Security-Policy"]
    assert "/assets/folded-circuit.webp" in links.assets and 'preload="none"' in local
    assert 'data-src="./assets/folded-circuit.mp4"' in local
    film = client.get("/official/assets/folded-circuit.mp4", headers={"Range":"bytes=0-31"})
    assert film.status_code == 206 and film.content[4:8] == b"ftyp"
    assert film.headers["content-type"] == "video/mp4"
    for shot in ("workspace","stories","qa"):
        path = f"/assets/windows-{shot}.webp"
        assert "assets/windows-"+shot+".webp" in assets
        links.assets.add(path)
    model = client.get("/official/assets/relay-explode.mp4", headers={"Range":"bytes=0-31"})
    assert model.status_code == 206 and model.content[4:8] == b"ftyp"
    assert client.get("/official/downloads/AutoDev.exe").status_code == 404
    assert "font-src 'self'" in page.headers["Content-Security-Policy"]
    for path in links.assets | {"/assets/tour-board.webp", "/assets/tour-admin.webp", "/assets/tour-home-admin.webp", "/assets/tour-submit.webp", "/assets/tour-delivery.webp"}:
        asset = client.get("/official" + path)
        assert asset.status_code == 200, path
        if path.endswith(".webp"):
            assert asset.content[8:12] == b"WEBP", path
    assert client.get("/official/downloads/private-file.apk").status_code == 404
    assert client.get("/official/downloads/AutoDev.ipa").status_code == 404
    # A clean one-command update has no separately provisioned public-downloads yet.
    apk = next(name for name in catalog if name.endswith(".apk"))
    with tempfile.TemporaryDirectory() as staging, patch.object(main, "ROOT", Path(staging)):
        packaged = main.ROOT / "app" / "mobile_packages"
        packaged.mkdir(parents=True)
        (packaged / apk).write_bytes(b"test-build")
        entry = {**catalog[apk], "bytes": 10, "sha256": sha256(b"test-build").hexdigest()}
        with patch.dict(main.OFFICIAL_PACKAGES, {apk: entry}), patch.dict(main._official_catalog["packages"], {apk: entry}):
            assert client.get("/official/downloads/" + apk).content == b"test-build"
            assert client.get("/api/mobile/update").json()["update"]["bytes"] == 10
            (target / apk).write_bytes(b"wrong")
            assert client.get("/official/downloads/" + apk).status_code == 503
            (target / apk).unlink()
    # A signed update must refer to this exact local installer. Test the two
    # requests used by clients reusing their installed animation segment.
    update_url = "/api/desktop/update"
    missing = client.get(update_url)
    assert missing.status_code == 200 and missing.json()["update"] is None
    assert missing.headers["cache-control"] == "no-store"
    installer = b"MZ-start-film-end"
    record = {"bytes": len(installer), "sha256": sha256(installer).hexdigest(),
              "media_type": "application/octet-stream"}
    manifest = {"version": main.app.version,"signature": "fixture",**record}
    path = target / windows
    path.write_bytes(installer)
    with patch.dict(main.OFFICIAL_PACKAGES, {windows:record}), patch.dict(main._official_catalog,
            {"windows_update":manifest, "packages":{windows:record}}):
        assert client.get(update_url).json()=={"update":manifest}
        oss=main.windows_distribution.public_url(main.app.version,record["sha256"])
        with patch.dict(main._official_catalog,{"windows_oss":oss}):
            assert client.get(update_url).json()=={"update":manifest,"windows_oss":True}
        with patch.dict(main._official_catalog,{"windows_oss":oss.replace("https://","https://example.invalid/")}):
            assert client.get(update_url).json()=={"update":manifest}
        url = "/official/downloads/" + windows
        first = client.get(url, headers={"Range": "bytes=0-8"})
        second = client.get(url, headers={"Range": "bytes=13-"})
        assert first.status_code == second.status_code == 206
        assert first.headers["content-range"] == "bytes 0-8/17"
        assert first.content + b"film" + second.content == installer
        for bad_range in ("bytes=4-2", "bytes=0-17", "bytes=0-1,3-5", "bytes=-2", "bytes=bad"):
            assert client.get(url,headers={"Range":bad_range}).status_code == 416
        path.write_bytes(b"X" + installer[1:])
        assert client.get(url, headers={"Range": "bytes=13-"}).status_code == 503
    path.unlink()
    for filename, metadata in catalog.items():
        url = "/official/downloads/" + filename
        content = filename.encode()
        entry = {**metadata, "bytes": len(content), "sha256": sha256(content).hexdigest()}
        with patch.dict(main.OFFICIAL_PACKAGES, {filename: entry}):
            assert client.get(url).status_code == 404
            (target / filename).write_bytes(content)
            response = client.get(url)
            assert response.status_code == 200 and response.content == content
            assert response.headers["content-type"] == metadata["media_type"]
            assert response.headers["content-disposition"] == f'attachment; filename="{filename}"'
            for bad in (content + b"extra", b"x" * len(content)):
                (target / filename).write_bytes(bad)
                assert client.get(url).status_code == 503
    response = client.get("/official/downloads/" + profile_name)
    assert response.status_code == 200 and response.headers["content-type"] == "application/x-apple-aspen-config"
    profile = plistlib.loads(response.content)
    assert profile["PayloadType"] == "Configuration" and not profile["PayloadRemovalDisallowed"]
    clip, = profile["PayloadContent"]
    assert clip["PayloadType"] == "com.apple.webClip.managed" and clip["IsRemovable"] and clip["FullScreen"]
    assert clip["URL"] == "https://auto.yangtaoer.com.cn/mobile/" and clip["Icon"][1:4] == b"PNG"
    mobile = client.get("/mobile/")
    assert 'rel="apple-touch-icon"' in mobile.text and 'rel="manifest"' in mobile.text
    assert "manifest-src 'self'" in mobile.headers["content-security-policy"]
    manifest = client.get("/static/brand/mobile.webmanifest").json()
    assert manifest["start_url"] == manifest["scope"] == "/mobile/" and manifest["display"] == "standalone"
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
