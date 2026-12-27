"""Pack a Blender render as a small preview and an immutable, optional animation."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app/static"
CAT = json.loads((STATIC / "themes/catalog.json").read_text("utf8"))["themes"]
MEDIA = json.loads((STATIC / "media-manifest.json").read_text("utf8"))
FOLDER = STATIC / "desktop-scenes"
MANIFEST = FOLDER / "catalog.json"
CDN = "https://auto-dev-oss.oss-cn-chengdu.aliyuncs.com"
PREFIX = "autodev-static/v1/windows-scenes/"


def encode(src, path, filters):
    subprocess.run(
        [
            "ffmpeg.exe",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-start_number",
            "1",
            "-i",
            str(src),
            "-vf",
            filters,
            "-frames:v",
            "1",
            "-c:v",
            "libwebp",
            "-compression_level",
            "5",
            "-quality",
            "88",
            str(path),
        ],
        check=True,
    )


def pack(directory):
    FOLDER.mkdir(exist_ok=True)
    items = {}
    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        for i, t in enumerate(CAT, 1):
            key = t["id"]
            frames = directory / key
            assert len(list(frames.glob("frame-*.png"))) == 48
            shutil.copyfile(frames / "poster.png", work / f"cover-{i:02}.png")
            filename = key + ".webp"
            encode(
                frames / "frame-%04d.png",
                FOLDER / filename,
                "format=rgba,tile=8x6:color=black@0",
            )
            data = (FOLDER / filename).read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            bg = MEDIA["assets"][t["background"]]
            assert (
                hashlib.sha256(
                    (ROOT / "app" / t["background"].lstrip("/")).read_bytes()
                ).hexdigest()
                == bg["source_sha256"]
            )
            items[key] = {
                "animation": dict(
                    key=PREFIX + sha + "/" + filename,
                    sha256=sha,
                    bytes=len(data),
                    origin="/static/desktop-scenes/" + filename,
                ),
                "background": dict(
                    key=bg["key"],
                    sha256=bg["sha256"],
                    bytes=bg["bytes"],
                    origin=t["background"],
                    source_sha256=bg["source_sha256"],
                    source_bytes=bg["source_bytes"],
                ),
            }
        encode(
            work / "cover-%02d.png",
            ROOT / "desktop/ui/miniatures.webp",
            "format=rgba,scale=264:240:flags=lanczos,tile=5x2:color=black@0",
        )
    MANIFEST.write_text(
        json.dumps(items, ensure_ascii=False, indent=2) + "\n",
        encoding="utf8",
        newline="\n",
    )


def screens(folder):
    """Pack a single small sheet from the actual Windows QA captures, in catalogue order."""
    import struct

    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        for i, theme in enumerate(CAT, 1):
            src = folder / ("skin-" + theme["id"] + ".png")
            assert struct.unpack(">II", src.read_bytes()[16:24]) == (1280, 810)
            shutil.copyfile(src, work / f"ui-{i:02}.png")
        encode(
            work / "ui-%02d.png",
            ROOT / "desktop/ui/rooms.webp",
            "scale=352:224:flags=lanczos,tile=5x2",
        )


def publish():
    import httpx

    sys.path.insert(0, str(ROOT))
    from app.config import settings as s
    from app.services.oss_storage import OssArtifactStorage

    assert (
        s.oss_enabled
        and f"https://{s.oss_bucket}."
        + s.oss_endpoint.removeprefix("https://").rstrip("/")
        == CDN
    )
    assert not PREFIX.startswith((s.oss_prefix.strip("/") or "autodev") + "/")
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
    manifest = json.loads(MANIFEST.read_text("utf8"))
    with httpx.Client(timeout=90, follow_redirects=False) as client:
        for t in CAT:
            name = t["id"]
            data = (FOLDER / (name + ".webp")).read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            key = PREFIX + sha + "/" + name + ".webp"
            assert (
                data[8:12] == b"WEBP"
                and manifest[name]["animation"]["key"] == key
                and sha == manifest[name]["animation"]["sha256"]
            )
            url = CDN + "/" + key
            if client.head(url).status_code in {403, 404}:
                store.client.put_object(
                    store.oss.PutObjectRequest(
                        bucket=store.bucket,
                        key=key,
                        body=data,
                        object_acl="public-read",
                        content_type="image/webp",
                        content_disposition="inline",
                        forbid_overwrite=True,
                        cache_control="public, max-age=31536000, immutable",
                        metadata={"sha256": sha},
                    )
                )
            for record in manifest[name].values():
                obj = client.get(CDN + "/" + record["key"])
                assert (
                    obj.status_code == 200
                    and hashlib.sha256(obj.content).hexdigest() == record["sha256"]
                )
            print("Verified", name, len(data))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--frames", type=Path)
    cli.add_argument("--screenshots", type=Path)
    cli.add_argument("--publish", action="store_true")
    args = cli.parse_args()
    if args.frames:
        pack(args.frames.resolve(strict=True))
    if args.screenshots:
        screens(args.screenshots)
    if args.publish:
        publish()
