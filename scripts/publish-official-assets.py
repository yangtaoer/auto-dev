"""Publish the public brand site to the shared OSS bucket. No URL credentials or bucket configuration."""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.services import official_assets as assets  # noqa: E402
from app.services.oss_storage import OssArtifactStorage  # noqa: E402

SITE = ROOT / "app/official_site"
CACHE = "public, max-age=31536000, immutable"
TYPES = {
    ".mp4": "video/mp4",
    ".webp": "image/webp",
    ".png": "image/png",
    ".css": "text/css",
    ".js": "application/javascript",
    ".mobileconfig": "application/x-apple-aspen-config",
}


def payload(esbuild: str) -> tuple[dict[str, tuple[bytes, str]], dict]:
    catalog = json.loads((SITE / "releases.json").read_text("utf8"))
    if catalog["version"] != (ROOT / "VERSION").read_text().strip():
        raise ValueError("Run sync-client-releases.py first")
    files = {}

    def add(name, data, mime=None):
        if name in files or not data:
            raise ValueError(f"Invalid public resource {name}")
        files[name] = (data, mime or TYPES[Path(name).suffix])

    for name in assets.MEDIA:
        file = SITE / "assets" / name
        if not file.is_file() or file.is_symlink():
            raise ValueError(f"Missing official media {name}")
        add("assets/" + name, file.read_bytes())
    add(
        "assets/autodev-app-icon.png",
        (SITE.parent / "static/brand/autodev-app-icon.png").read_bytes(),
    )
    # Public OSS supports simple requests. A self-contained classic script and a
    # font inside CSS also work without cross-origin module or font permissions.
    css = "\n".join((SITE / name).read_text("utf8") for name in assets.STYLES)
    font = base64.b64encode((SITE / assets.FONT).read_bytes()).decode()
    css = css.replace("./" + assets.FONT, "data:font/woff2;base64," + font)
    if "data:font/woff2" not in css or re.search(
        r'url\(["\x27]?(?!data:font/)[^)"\x27]+', css
    ):
        raise ValueError("Stylesheet contains unhandled asset URL")
    add("official.css", css.encode())
    script = subprocess.check_output(
        [
            esbuild,
            "site.js",
            "--format=iife",
            "--bundle",
            "--minify",
            "--target=es2020",
            "--charset=utf8",
        ],
        cwd=SITE,
    )
    if b"import(" in script or b"//# sourceMappingURL" in script:
        raise ValueError("External script dependency")
    add("official.js", script)
    for name in assets.downloads(catalog):
        source = ROOT / "dist" / name
        if source.is_symlink():
            raise ValueError(name)
        raw = source.read_bytes()
        item = catalog["packages"][name]
        if (
            len(raw) != item["bytes"]
            or hashlib.sha256(raw).hexdigest() != item["sha256"]
        ):
            raise ValueError(f"Package verification failed: {name}")
        add("downloads/" + name, raw, item["media_type"])
    add(
        "downloads/" + assets.PROFILE,
        assets.web_clip(
            (SITE.parent / "static/brand/apple-touch-icon.png").read_bytes()
        ),
    )
    manifest = {
        "source": assets.sources(SITE),
        "files": {
            name: hashlib.sha256(data).hexdigest() for name, (data, _) in files.items()
        },
    }
    return files, manifest


def publish(files, manifest):
    from app.config import settings as s

    if (
        not s.oss_enabled
        or f"https://{s.oss_bucket}."
        + s.oss_endpoint.removeprefix("https://").rstrip("/")
        != assets.ORIGIN
        or assets.PREFIX.startswith((s.oss_prefix.strip("/") or "autodev") + "/")
    ):
        raise RuntimeError("Check the release OSS endpoint and non-expiring prefix")
    store = OssArtifactStorage(
        access_key_id=s.aliyun_access_key_id,
        access_key_secret=s.aliyun_access_key_secret,
        region=s.oss_region,
        endpoint=s.oss_endpoint,
        bucket=s.oss_bucket,
        prefix=s.oss_prefix,
        url_expire_seconds=s.oss_url_expire_seconds,
        retention_days=s.oss_retention_days,
    )
    prefix = f"{assets.PREFIX}/{assets.revision(manifest['files'])}/"

    def verify(name):
        key = prefix + name
        url = assets.ORIGIN + "/" + key
        data, mime = files[name]
        sha = manifest["files"][name]
        disposition = (
            'attachment; filename="' + Path(name).name + '"'
            if name.startswith("downloads/")
            else "inline"
        )
        head = client.head(url)
        if head.status_code in {403, 404}:
            try:
                store.client.put_object(
                    store.oss.PutObjectRequest(
                        bucket=store.bucket,
                        key=key,
                        content_type=mime,
                        object_acl="public-read",
                        storage_class="Standard",
                        body=data,
                        cache_control=CACHE,
                        content_disposition=disposition,
                        metadata={"sha256": sha},
                        forbid_overwrite=True,
                    )
                )
            except Exception as error:
                if client.head(url).status_code != 200:
                    raise RuntimeError(
                        f"Upload failed for {name} ({type(error).__name__})"
                    ) from None
        res = client.get(url)
        if (
            res.status_code != 200
            or hashlib.sha256(res.content).hexdigest() != sha
            or res.headers.get("Content-Type", "").split(";")[0] != mime
            or res.headers.get("Cache-Control") != CACHE
            or (
                name.startswith("downloads/")
                and res.headers.get("Content-Disposition") != disposition
            )
        ):
            raise RuntimeError(
                f"Verification failed for {name}, status={res.status_code}, type={res.headers.get('Content-Type')}"
            )
        if name.endswith(".mp4") or name.startswith("downloads/"):
            part = client.get(url, headers={"Range": "bytes=0-1023"})
            if part.status_code != 206 or part.content != data[:1024]:
                raise RuntimeError(f"Invalid Range: {name}")
        print("OK", name, len(data), flush=True)

    with httpx.Client(
        timeout=90, follow_redirects=False, headers={"Accept-Encoding": "identity"}
    ) as client:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(verify, files))
    if manifest["source"] != assets.sources(SITE):
        raise RuntimeError("Sources changed during upload")
    (SITE / "oss.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", "utf8", newline="\n"
    )
    if prefix.encode() not in assets.document(SITE).body:
        raise RuntimeError("Entry failed to activate the verified revision")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--esbuild", default="esbuild")
    parser.add_argument("--dry-run", action="store_true")
    opts = parser.parse_args()
    files, manifest = payload(opts.esbuild)
    print(
        len(files),
        "objects",
        sum(len(body) for body, _ in files.values()),
        "bytes",
        assets.revision(manifest["files"]),
        flush=True,
    )
    if not opts.dry_run:
        publish(files, manifest)
