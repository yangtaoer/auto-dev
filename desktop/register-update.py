"""Bind the signed Windows update to the exact installer and reusable clip."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


def register(installer: Path, clip: Path, fixture: bool):
    match = re.fullmatch(
        r"AutoDev-(\d+\.\d+-Beta\.\d+)-Windows-x64-Setup\.exe", installer.name
    )
    if not match:
        raise ValueError("Unexpected Windows package name")
    data = installer.read_bytes()
    media = clip.read_bytes()
    position = data.find(media)
    if position < 1 or len(media) < 1024 or position + len(media) >= len(data):
        raise ValueError("The NSIS motion segment must be stored verbatim")
    version = match.group(1)
    if not data.startswith(b"MZ") or version.encode("utf-16le") not in data:
        raise ValueError("Unexpected installer version")
    manifest = {
        "version": version,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "media_offset": position,
        "media_bytes": len(media),
        "media_sha256": hashlib.sha256(media).hexdigest(),
    }
    path = installer.with_suffix(".update.json")
    path.write_text(json.dumps(manifest), encoding="utf8")
    args = [
        "pwsh.exe",
        "-NoProfile",
        "-NonInteractive",
        "-File",
        str(Path(__file__).with_name("sign-update.ps1")),
        "-Manifest",
        str(path),
    ]
    if fixture:
        args.append("-Fixture")
    manifest["signature"] = subprocess.check_output(args, encoding="utf8").strip()
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")
    print("Update manifest verified against installer, reusable bytes:", len(media))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("installer", type=Path)
    parser.add_argument("clip", type=Path)
    parser.add_argument("--fixture", action="store_true")
    args = parser.parse_args()
    register(args.installer, args.clip, args.fixture)
