"""Register local release binaries after building and verifying the four client packages."""

from __future__ import annotations

import argparse
import sys
import base64
import hashlib
import json
from pathlib import Path
import re
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.services import windows_distribution as distribution  # noqa: E402

SITE = ROOT / "app/official_site"
FORMATS = {
    "Android-debug.apk": "application/vnd.android.package-archive",
    "HarmonyOS-unsigned.hap": "application/octet-stream",
    "iOS-Source.zip": "application/zip",
    "Windows-x64-Setup.exe": "application/octet-stream",
}


def publish_windows(installer: Path, version: str, digest: str, data: bytes) -> None:
    """Upload only the already verified Windows package. Fail before advertising an unverified URL."""
    import httpx
    from app.config import settings
    from app.services.oss_storage import OssArtifactStorage

    key = distribution.object_key(version, digest)
    url = distribution.public_url(version, digest)
    if (
        installer.name != key.rsplit("/", 1)[1]
        or hashlib.sha256(data).hexdigest() != digest
    ):
        raise ValueError("Unexpected Windows release file")
    endpoint = settings.oss_endpoint.removeprefix("https://").rstrip("/")
    if (
        not settings.oss_enabled
        or f"https://{settings.oss_bucket}.{endpoint}" != distribution.ORIGIN
    ):
        raise RuntimeError("Configure the release OSS bucket in AUTODEV_ENV_FILE")
    expiring = settings.oss_prefix.strip("/") or "autodev"
    if key.startswith(expiring + "/") or expiring.startswith(distribution.PREFIX + "/"):
        raise RuntimeError(
            "Desktop releases must be separate from expiring delivery files"
        )

    cache = "public, max-age=31536000, immutable"
    attachment = f'attachment; filename="{installer.name}"'
    with httpx.Client(
        timeout=100, follow_redirects=False, headers={"Accept-Encoding": "identity"}
    ) as client:
        head = client.head(url)
        if head.status_code in (403, 404):
            store = OssArtifactStorage(
                access_key_id=settings.aliyun_access_key_id,
                access_key_secret=settings.aliyun_access_key_secret,
                region=settings.oss_region,
                endpoint="https://" + endpoint,
                bucket=settings.oss_bucket,
                prefix=settings.oss_prefix,
                url_expire_seconds=settings.oss_url_expire_seconds,
                retention_days=settings.oss_retention_days,
            )
            # The payload is the verified in-memory buffer; never re-open a replaceable path.
            request = store.oss.PutObjectRequest(
                bucket=store.bucket,
                key=key,
                object_acl="public-read",
                storage_class="Standard",
                content_type="application/octet-stream",
                content_disposition=attachment,
                cache_control=cache,
                metadata={"sha256": digest},
                forbid_overwrite=True,
                body=data,
            )
            try:
                store.client.put_object(request)
            except Exception as exc:
                # The transfer can complete before the SDK sees its acknowledgement.
                if client.head(url).status_code != 200:
                    raise RuntimeError(
                        f"Windows OSS upload failed ({type(exc).__name__})"
                    ) from None
            head = client.head(url)
        if (
            head.status_code != 200
            or int(head.headers.get("Content-Length", "0")) != len(data)
            or head.headers.get("Content-Disposition") != attachment
            or head.headers.get("Content-Type") != "application/octet-stream"
            or head.headers.get("Cache-Control") != cache
        ):
            raise RuntimeError("Unexpected public OSS download metadata")
        for start, end in [(0, 1023), (len(data) - 1024, len(data) - 1)]:
            piece = client.get(url, headers={"Range": f"bytes={start}-{end}"})
            if (
                piece.status_code != 206
                or piece.headers.get("Content-Range")
                != f"bytes {start}-{end}/{len(data)}"
                or piece.content != data[start : end + 1]
            ):
                raise RuntimeError("Windows OSS did not serve an exact byte range")
        response = client.get(url)
        if (
            response.status_code != 200
            or hashlib.sha256(response.content).hexdigest() != digest
        ):
            raise RuntimeError("Windows OSS download verification failed")
    print("Public Windows mirror verified", url, flush=True)


def update_links(page: str, primary: str, fallback: str) -> str:
    for target, dest in [
        ("hero-windows", primary),
        ("download-windows", primary),
        ("windows-backup", fallback),
    ]:
        page, count = re.subn(
            rf'id="{target}" href="[^"]*"', f'id="{target}" href="{dest}"', page
        )
        if count != 1:
            raise ValueError(f"Missing unique Windows link {target}")
    return page


def sync(*, publish_windows_oss: bool = False):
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
    windows_update = None
    windows_data = None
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
                    if (
                        app["versionName"] != version
                        or app["versionCode"]
                        != major * 1_000_000 + minor * 1000 + build
                    ):
                        raise ValueError("HarmonyOS version mismatch")
                if ending.endswith(".zip"):
                    project = archive.read("AutoDev.xcodeproj/project.pbxproj").decode()
                    if (
                        f"MARKETING_VERSION = {major}.{minor}.{build};" not in project
                        or f"CURRENT_PROJECT_VERSION = {build};" not in project
                    ):
                        raise ValueError("Xcode version mismatch")
        digest = hashlib.sha256(data).hexdigest()
        packages[name] = {
            "bytes": len(data),
            "sha256": digest,
            "media_type": media_type,
        }
        if ending.endswith(".exe"):
            # A first-time publisher must provision the Windows signing key. Never ship an unsigned feed.
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import padding

            windows_data = data
            windows_update = json.loads(
                path.with_suffix(".update.json").read_text(encoding="utf-8")
            )
            meta = windows_update
            if (meta["version"], meta["bytes"], meta["sha256"]) != (
                version,
                len(data),
                digest,
            ):
                raise ValueError("Windows update metadata does not match the installer")
            start, size = meta["media_offset"], meta["media_bytes"]
            if (
                not 0 < start < start + size < len(data)
                or hashlib.sha256(data[start : start + size]).hexdigest()
                != meta["media_sha256"]
            ):
                raise ValueError("Invalid media range")
            fields = (
                "version",
                "bytes",
                "sha256",
                "media_offset",
                "media_bytes",
                "media_sha256",
            )
            signed = "\n".join(
                ["AutoDev.Windows.x64.v1", *(str(meta[k]) for k in fields)]
            ).encode()
            key = serialization.load_der_public_key(
                base64.b64decode((ROOT / "desktop/update-key.b64").read_bytes())
            )
            key.verify(
                base64.b64decode(meta["signature"], validate=True),
                signed,
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
            page, count = re.subn(
                r'<code id="windows-sha256">[^<]*</code>',
                f'<code id="windows-sha256">{digest}</code>',
                page,
            )
            if count != 1:
                raise ValueError("Missing SHA-256 field")
        print(name, len(data), digest)

    if windows_update is None or windows_data is None:
        raise ValueError("Missing signed Windows release")
    filename = f"AutoDev-{version}-Windows-x64-Setup.exe"
    direct = "./downloads/" + filename
    url = distribution.public_url(version, windows_update["sha256"])
    # Re-running sync on an already verified package must not undo its mirror.
    use_mirror = publish_windows_oss or catalog.get("windows_oss") == url
    page = update_links(page, url if use_mirror else direct, direct)
    if publish_windows_oss:
        publish_windows(
            ROOT / "dist" / filename, version, windows_update["sha256"], windows_data
        )
    if use_mirror:
        catalog["windows_oss"] = url
    else:
        catalog.pop("windows_oss", None)
    if old != version:
        catalog["archive"].update(catalog["packages"])
    catalog.update(version=version, packages=packages, windows_update=windows_update)
    catalog_path.write_text(
        json.dumps(catalog, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    landing.write_text(page, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--publish-windows-oss",
        action="store_true",
        help="Publish and verify this signed Windows release before switching the website and update feed",
    )
    sync(publish_windows_oss=parser.parse_args().publish_windows_oss)
