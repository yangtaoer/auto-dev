"""Register local release binaries after building and verifying the four client packages."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "app/official_site"
FORMATS = {
    "Android-debug.apk": "application/vnd.android.package-archive",
    "HarmonyOS-unsigned.hap": "application/octet-stream",
    "iOS-Source.zip": "application/zip",
    "Windows-x64-Setup.exe": "application/octet-stream",
}


def sync():
    version = (ROOT / "VERSION").read_text().strip()
    match = re.fullmatch(r"(\d+)\.(\d+)-Beta\.(\d+)", version)
    if not match:
        raise ValueError("Unexpected VERSION format")
    major, minor, build = map(int, match.groups())
    catalog_path = SITE / "releases.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    old = catalog["version"]
    landing = SITE / "index.html"
    page = landing.read_text(encoding="utf-8").replace(old, version)
    packages = {}
    for ending, media_type in FORMATS.items():
        name = f"AutoDev-{version}-{ending}"
        if f'href="./downloads/{name}"' not in page:
            raise ValueError(f"Missing download link for {name}")
        path = ROOT / "dist" / name
        data = path.read_bytes()
        if ending.endswith(".exe"):
            if not data.startswith(b"MZ") or version.encode("utf-16le") not in data:
                raise ValueError("Invalid or mismatched Windows setup")
        else:
            with ZipFile(path) as archive:
                if archive.testzip():
                    raise ValueError(f"Corrupt archive {name}")
                if ending.endswith(".hap"):
                    app = json.loads(archive.read("module.json"))["app"]
                    if app["versionName"] != version or app["versionCode"] != major*1_000_000 + minor*1000 + build:
                        raise ValueError("HarmonyOS version mismatch")
                if ending.endswith(".zip"):
                    project = archive.read("AutoDev.xcodeproj/project.pbxproj").decode()
                    if (f"MARKETING_VERSION = {major}.{minor}.{build};" not in project
                            or f"CURRENT_PROJECT_VERSION = {build};" not in project):
                        raise ValueError("Xcode version mismatch")
        digest = hashlib.sha256(data).hexdigest()
        packages[name] = {"bytes": len(data), "sha256": digest, "media_type": media_type}
        if ending.endswith(".exe"):
            page, count = re.subn(r'<code id="windows-sha256">[^<]*</code>',
                                  f'<code id="windows-sha256">{digest}</code>', page)
            if count != 1:
                raise ValueError("Missing SHA-256 field")
        print(name, len(data), digest)

    if old != version:
        catalog["archive"].update(catalog["packages"])
    catalog.update(version=version, packages=packages)
    catalog_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8", newline="\n")
    landing.write_text(page, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    sync()
