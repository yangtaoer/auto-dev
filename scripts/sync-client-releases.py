"""Register local release binaries after building and verifying the four client packages."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from io import BytesIO
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.services import windows_distribution as distribution  # noqa: E402

SITE = ROOT / "app/official_site"
PUBLISHER_PIN = "3686cd9b0937201dace4276de05f25f38ac1d123c5b34733047aa5e1cf363453"
FORMATS = {
    "Android-debug.apk": "application/vnd.android.package-archive",
    "HarmonyOS-unsigned.hap": "application/octet-stream",
    "iOS-Source.zip": "application/zip",
    "Windows-x64-Setup.exe": "application/octet-stream",
}


def publish_windows(installer: Path, version: str, digest: str, data: bytes) -> None:
    key = distribution.object_key(version, digest)
    if installer.name != key.rsplit("/", 1)[1]:
        raise ValueError("Unexpected Windows release file")
    publish_object(key, digest, data, "application/octet-stream")


def publish_object(key: str, digest: str, data: bytes, mime: str) -> None:
    """Use the verified byte buffer, create-only paths and anonymous readback."""
    import httpx
    from app.config import settings
    from app.services.oss_storage import OssArtifactStorage

    url = f"{distribution.ORIGIN}/{key}"
    name = key.rsplit("/", 1)[1]
    if (
        key != f"{distribution.PREFIX}/{digest}/{name}"
        or not re.fullmatch(r"AutoDev-[a-zA-Z0-9.-]+", name)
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
    attachment = f'attachment; filename="{name}"'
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
                content_type=mime,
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
            or head.headers.get("Content-Type", "").split(";")[0] != mime
            or head.headers.get("Cache-Control") != cache
        ):
            raise RuntimeError("Unexpected public OSS download metadata")
        span = min(len(data), 1024)
        for start, end in dict.fromkeys(
            [(0, span - 1), (len(data) - span, len(data) - 1)]
        ):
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


def verify_install(data: bytes) -> None:
    """Check the exact bytes to be uploaded, including the two nested executables."""
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / "FirstInstall.zip"
        archive.write_bytes(data)
        subprocess.run(
            [
                "pwsh.exe",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ROOT / "scripts/check-windows-publisher.ps1"),
                "-Zip",
                str(archive),
                "-SevenZip",
                os.getenv("AUTODEV_7ZIP", "7z.exe"),
            ],
            check=True,
        )


def publish_install(directory: Path, version: str) -> dict:
    """Manual installs can have a new signature without replacing an existing update."""
    if not re.fullmatch(r"[0-9]+\.[0-9]+-Beta\.[0-9]+", version):
        raise ValueError("Invalid desktop version")
    base = f"AutoDev-{version}-Windows-x64"
    inputs = {
        "zip": (f"{base}-FirstInstall.zip", "application/zip"),
        "setup": (f"{base}-Setup.exe", "application/octet-stream"),
        "cert": ("Theo-Yang.cer", "application/octet-stream"),
        "verify": (f"{base}-核对信息.txt", "text/plain"),
    }
    payloads = {}
    for k, (name, _) in inputs.items():
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or redirected Windows release file: {name}")
        payloads[k] = path.read_bytes()
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in payloads.items()}
    if hashes["cert"] != PUBLISHER_PIN:
        raise ValueError(
            "Unexpected Theo Yang certificate. Verify a rotation separately."
        )
    note = payloads["verify"].decode("utf-8-sig")
    if (
        base not in note
        or "Theo Yang" not in note
        or any(hashes[k] not in note.lower() for k in ("zip", "cert"))
    ):
        raise ValueError("First-install verification note does not match the release")
    with ZipFile(BytesIO(payloads["zip"])) as bundle:
        expected = {
            inputs["setup"][0],
            "Theo-Yang.cer",
            "首次安装与证书管理.exe",
            "使用说明.txt",
        }
        if (
            len(bundle.infolist()) != len(expected)
            or set(bundle.namelist()) != expected
        ):
            raise ValueError("Unexpected files in Windows first-install bundle")
        for k in ("setup", "cert"):
            if bundle.read(inputs[k][0]) != payloads[k]:
                raise ValueError("Published files must match the ZIP contents")
        if version.encode("utf-16le") not in payloads["setup"]:
            raise ValueError("Mismatched Windows version")
    verify_install(payloads["zip"])
    # Only allow these public files; never enumerate a signing directory for upload.
    files = {}
    for k, (name, mime) in inputs.items():
        public_name = {
            "cert": f"{base}-Theo-Yang.cer",
            "verify": f"{base}-Verify.txt",
        }.get(k, name)
        data, digest = payloads[k], hashes[k]
        key = f"{distribution.PREFIX}/{digest}/{public_name}"
        publish_object(key, digest, data, mime)
        files[k] = {
            "url": f"{distribution.ORIGIN}/{key}",
            "sha256": digest,
            "bytes": len(data),
        }
    return {"version": version, "publisher": "Theo Yang", "files": files}


def install_links(page: str, install: dict, version: str) -> str:
    if install["version"] != version or install["publisher"] != "Theo Yang":
        raise ValueError("A new release requires a matching Windows first-install ZIP")
    files = install["files"]
    if files["cert"]["sha256"] != PUBLISHER_PIN:
        raise ValueError("Unexpected Windows certificate pin")
    for k, suffix in (
        ("zip", "FirstInstall.zip"),
        ("setup", "Setup.exe"),
        ("cert", "Theo-Yang.cer"),
        ("verify", "Verify.txt"),
    ):
        f = files[k]
        key = (
            distribution.object_key(version, f["sha256"]).removesuffix("Setup.exe")
            + suffix
        )
        if f["url"] != f"{distribution.ORIGIN}/{key}":
            raise ValueError("Invalid Windows install URL")
    return update_download(page, files["zip"]["url"], version)


def update_download(page: str, url: str, version: str) -> str:
    # Keep the web entry independent of the Windows ZIP and the same-origin APK.
    if len(re.findall(r'<a\b[^>]*\sdownload(?=[\s=>])', page)) != 3:
        raise ValueError("Expected the Windows header link and two downloadable clients")
    if page.count('id="open-web" href="/"') != 1:
        raise ValueError("Missing unique web entry")
    for target, dest in (
        ("download-windows", url),
        ("client-windows", url),
        ("download-apk", f"./downloads/AutoDev-{version}-Android-debug.apk"),
    ):
        page, count = re.subn(
            rf'id="{target}" href="[^"]*" download',
            f'id="{target}" href="{dest}" download',
            page,
        )
        if count != 1:
            raise ValueError(f"Missing unique download: {target}")
    return page


def sync(*, publish_windows_oss: bool = False, install_dir: Path | None = None):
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
    install = catalog.get("windows_install")
    if install_dir is not None:
        # A supplemental website publish must never change the desktop update
        # manifest, original installer hash or mobile downloads.
        if version != old or publish_windows_oss:
            raise ValueError(
                "Use a separate run for an existing release's manual installers"
            )
        install = publish_install(install_dir, version)
        page = install_links(page, install, version)
        catalog["windows_install"] = install
        catalog_path.write_text(
            json.dumps(catalog, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        landing.write_text(page, encoding="utf-8", newline="\n")
        return
    packages = {}
    windows_update = None
    windows_data = None
    for ending, media_type in FORMATS.items():
        name = f"AutoDev-{version}-{ending}"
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
        print(name, len(data), digest)

    if windows_update is None or windows_data is None:
        raise ValueError("Missing signed Windows release")
    filename = f"AutoDev-{version}-Windows-x64-Setup.exe"
    direct = "./downloads/" + filename
    url = distribution.public_url(version, windows_update["sha256"])
    # Re-running sync on an already verified package must not undo its mirror.
    use_mirror = publish_windows_oss or catalog.get("windows_oss") == url
    if install:
        bundle = ROOT / "dist" / f"AutoDev-{version}-Windows-x64-FirstInstall.zip"
        if publish_windows_oss and bundle.exists():
            install = publish_install(bundle.parent, version)
            catalog["windows_install"] = install
        page = install_links(page, install, version)
    else:
        page = update_download(page, url if use_mirror else direct, version)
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
    parser.add_argument(
        "--publish-windows-install",
        type=Path,
        metavar="DIR",
        help="Publish only the verified first-install files for the current website version",
    )
    args = parser.parse_args()
    sync(
        publish_windows_oss=args.publish_windows_oss,
        install_dir=args.publish_windows_install,
    )
