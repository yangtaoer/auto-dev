"""Build the public landing page only from a checked, immutable set of objects."""

from __future__ import annotations

from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import plistlib
import re

from .windows_distribution import ORIGIN

PREFIX = "autodev-static/v1/official"
PROFILE = "AutoDev-iOS-Web-App.mobileconfig"
STYLES = ("style.css", "exhibits.css", "story.css")
SCRIPTS = ("site.js", "motion.js", "story.js", "architecture-scene.js")
FONT = "assets/instrument-sans-latin.woff2"
ICON = "/static/brand/autodev-app-icon.png"
MEDIA = (
    "mark.png",
    "folded-circuit.webp",
    "folded-circuit.mp4",
    "desk-atelier.webp",
    "receipt-studio.webp",
    "relay-closed.webp",
    "relay-core.webp",
    "relay-open.webp",
    "relay-explode.mp4",
    "windows-workspace.webp",
    "windows-stories.webp",
    "windows-qa.webp",
    "web-workspace.webp",
    "web-requests.webp",
    "web-analytics.webp",
    "tour-desktop.webp",
    "tour-home.webp",
    "tour-home-admin.webp",
    "desk-execution.webp",
    "desk-delivery.webp",
    "tour-submit.webp",
    "tour-board.webp",
    "tour-admin.webp",
    "tour-delivery.webp",
)


def web_clip(icon: bytes) -> bytes:
    clip = {
        "PayloadType": "com.apple.webClip.managed",
        "PayloadVersion": 1,
        "PayloadIdentifier": "com.yangtaoer.autodev.webclip.bookmark",
        "PayloadUUID": "9C265E65-2431-4493-95B5-BACDB7210B0C",
        "PayloadDisplayName": "AutoDev",
        "Label": "AutoDev",
        "URL": "https://auto.yangtaoer.com.cn/mobile/",
        "Icon": icon,
        "FullScreen": True,
        "IsRemovable": True,
    }
    profile = {
        "PayloadType": "Configuration",
        "PayloadVersion": 1,
        "PayloadIdentifier": "com.yangtaoer.autodev.webclip",
        "PayloadUUID": "F5CC39A0-DD3A-41EB-8AD8-846B8E773152",
        "PayloadDisplayName": "AutoDev · 主屏幕网页版",
        "PayloadDescription": "在主屏幕添加打开 AutoDev 手机工作台的图标。",
        "PayloadOrganization": "AutoDev",
        "PayloadRemovalDisallowed": False,
        "PayloadContent": [clip],
    }
    return plistlib.dumps(profile)


def downloads(catalog: dict) -> list[str]:
    names = []
    # The OSS default public endpoint rejects APK downloads. Keep the working
    # origin route for Android until a verified custom download domain exists.
    for suffix in ("HarmonyOS-unsigned.hap", "iOS-Source.zip"):
        name = f"AutoDev-{catalog['version']}-{suffix}"
        if (
            not re.fullmatch(r"AutoDev-[0-9]+\.[0-9]+-Beta\.[0-9]+-[a-zA-Z.-]+", name)
            or name not in catalog["packages"]
        ):
            raise ValueError("Invalid public package")
        names.append(name)
    return names


def sources(site: Path) -> str:
    # Never promote an old mirror after a local source change, even between builds of a version.
    hasher = sha256()
    for name in ("index.html", "fallback.js", "releases.json", *STYLES, *SCRIPTS):
        hasher.update((site / name).read_text("utf8").encode())
    for name in (FONT, *("assets/" + name for name in MEDIA)):
        hasher.update((site / name).read_bytes())
    for name in ("autodev-app-icon.png", "apple-touch-icon.png"):
        hasher.update((site.parent / "static/brand" / name).read_bytes())
    return hasher.hexdigest()


def revision(files: dict[str, str]) -> str:
    return sha256(
        json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Document:
    body: bytes
    csp: str
    etag: str


def document(site: Path, enabled: bool = True) -> Document:
    html = (site / "index.html").read_text("utf8")
    scripts = styles = media = fonts = ""
    if enabled and (site / "oss.json").is_file():
        try:
            catalog = json.loads((site / "releases.json").read_text("utf8"))
            manifest = json.loads((site / "oss.json").read_text("utf8"))
            files = manifest["files"]
            expected = {"assets/" + name for name in MEDIA} | {
                "assets/autodev-app-icon.png",
                "official.css",
                "official.js",
            }
            names = [*downloads(catalog), PROFILE]
            expected.update("downloads/" + item for item in names)
            valid = (
                set(files) == expected
                and all(re.fullmatch("[0-9a-f]{64}", v) for v in files.values())
                and manifest["source"] == sources(site)
                and all(
                    files["downloads/" + name] == catalog["packages"][name]["sha256"]
                    for name in names[:-1]
                )
            )
        except (OSError, ValueError, TypeError, KeyError):
            valid = False
        if valid:
            base = f"{ORIGIN}/{PREFIX}/{revision(files)}/"
            fallback = (site / "fallback.js").read_text("utf8").strip()
            integrity = b64encode(sha256(fallback.encode()).digest()).decode()
            scripts = f" 'sha256-{integrity}' {base}official.js"
            styles = f" {base}official.css"
            media = f" {base}assets/"
            fonts = " data:"
            html = html.replace(
                '<html lang="zh-CN">',
                f'<html lang="zh-CN" data-official-root="{base}">',
            )
            html = html.replace(
                "https://auto.yangtaoer.com.cn/official/assets/", base + "assets/"
            )
            html = html.replace("./assets/", base + "assets/").replace(
                ICON, base + "assets/autodev-app-icon.png"
            )
            html = re.sub(r'  <link rel="preload" as="font"[^\n]+\n', "", html)
            html = re.sub(r'  <link rel="stylesheet"[^\n]+\n', "", html)
            html = re.sub(
                r'  <script type="module" src="\./site\.js[^"]*"></script>',
                f'  <link rel="stylesheet" href="{base}official.css">\n  <script defer src="{base}official.js"></script>',
                html,
            )
            for name in names:
                html = html.replace("./downloads/" + name, base + "downloads/" + name)
            html = html.replace("<head>", "<head>\n  <script>" + fallback + "</script>")
    csp = (
        f"default-src 'none'; img-src 'self'{media}; media-src 'self'{media}; "
        f"font-src 'self'{fonts}; style-src 'self'{styles}; script-src 'self'{scripts}; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    )
    body = html.encode()
    return Document(body, csp, '"' + sha256(body).hexdigest() + '"')
