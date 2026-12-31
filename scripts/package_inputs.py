"""The publisher and the installed updater must agree on every permitted path."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

PRIVATE = frozenset(
    {
        "secrets",
        ".git",
        ".venv",
        ".venv-runner",
        "__pycache__",
        ".ruff_cache",
        ".pytest_cache",
        ".mypy_cache",
        "node_modules",
        "build",
        "target",
        "oh_modules",
        ".hvigor",
        "deriveddata",
        "xcuserdata",
        ".gradle",
    }
)
OUTPUT = (
    "data/",
    "output/",
    "tmp/",
    "dist/",
    "deliveries/",
    "artifacts/",
    "local-runner/bin/",
    "app/mobile_packages/",
    "autodev-website/",
    "deploy/backend/data/",
    "deploy/backend/backups/",
    "deploy/cloud/data/",
    "deploy/cloud/backups/",
)
BINARY = re.compile(
    r"\.(?:(?:db|sqlite3?)(?:-(?:wal|shm|journal))?|py[co]|key|pem|pfx|p12|jks|keystore|"
    r"apk|exe|dll|ipa|hap|zip|tgz|tar(?:\.gz)?|mobileprovision|log|bak)$",
    re.I,
)
DEVICES = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$", re.I)
CLIENTS = (
    "Android-debug.apk",
    "HarmonyOS-unsigned.hap",
    "iOS-Source.zip",
    "Windows-x64-Setup.exe",
)
RUNNER = ("VERSION", "autodev-runner.exe", "WebView2Loader.dll")
CATALOG = "app/official_site/releases.json"
VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)-Beta\.[1-9]\d*", re.ASCII)


def components(path: str) -> tuple[str, ...]:
    if (
        not isinstance(path, str)
        or not path
        or re.search(r'[\x00-\x1f\x7f:<>"|?*]', path)
    ):
        raise ValueError("invalid path")
    parts = tuple(path.replace("\\", "/").split("/"))
    if any(not p or p.endswith((" ", ".")) or DEVICES.fullmatch(p) for p in parts):
        raise ValueError("ambiguous path")
    return parts


def include(path: str) -> bool:
    try:
        parts = tuple(p.casefold() for p in components(path))
    except ValueError:
        return False
    for index, part in enumerate(parts):
        if part in PRIVATE or part in {
            "credentials.json",
            "auth.json",
            "id_rsa",
            "id_ed25519",
        }:
            return False
        if part == ".env" or part.startswith(".env."):
            if index != len(parts) - 1 or not re.fullmatch(
                r"\.env(?:\.[a-z0-9_-]+)*\.example", part
            ):
                return False
    return not ("/".join(parts).startswith(OUTPUT) or BINARY.search(parts[-1]))


def canonical(path: str) -> str:
    return unicodedata.normalize("NFC", "/".join(components(path))).casefold()


def disk(root: Path, name: str) -> Path:
    # Check even a dangling symlink or Windows junction, not just the final resolved prefix.
    path = root
    for token in components(name):
        path = path / token
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError(f"link in path: {name}")
    if path.resolve() != path:
        raise ValueError(f"redirected path: {name}")
    return path


def repository_only(name: str) -> bool:
    """The separate marketing site and design reviews are never installed on the backend."""
    return name.startswith(("autodev-website/", "design/audit-log/"))


def git_paths(root: Path) -> list[str]:
    raw = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=root)
    paths = []
    seen = set()
    for row in raw.rstrip(b"\0").split(b"\0"):
        pre, name = row.decode("utf8").split("\t", 1)
        mode, _, stage = pre.split()
        key = canonical(name)
        if (
            mode not in ("100644", "100755")
            or stage != "0"
            or key in seen
            or "\\" in name
        ):
            raise ValueError(f"unsafe Git entry: {name}")
        seen.add(key)
        # Apply the same private-file and binary exclusions to source-only trees.
        if not include("source/" + name if repository_only(name) else name):
            raise ValueError(f"not a source file: {name}")
        paths.append(name)
    return paths


def manifest(version: str, data: dict) -> dict:
    names = {f"AutoDev-{version}-{suffix}" for suffix in CLIENTS}
    if (
        not VERSION.fullmatch(version)
        or data.get("version") != version
        or set(data["packages"]) != names
    ):
        raise ValueError("client version or package set is inconsistent")
    win = data["packages"][f"AutoDev-{version}-Windows-x64-Setup.exe"]
    update = data["windows_update"]
    if update["version"] != version or any(
        win[k] != update[k] for k in ("bytes", "sha256")
    ):
        raise ValueError("Windows update differs from installer")
    return data["packages"]


def check_client(name: str, body: bytes, meta: dict) -> None:
    if len(body) != meta["bytes"] or hashlib.sha256(body).hexdigest() != meta["sha256"]:
        raise ValueError(f"client digest mismatch: {name}")


def validate(archive: ZipFile, destination: Path | None = None) -> list[ZipInfo]:
    seen = set()
    items = archive.infolist()
    for item in items:
        name = item.orig_filename
        key = canonical(name)
        if (
            name != item.filename
            or "\\" in name
            or key in seen
            or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
        ):
            raise ValueError(f"unsafe zip entry: {name}")
        seen.add(key)
        if destination is not None:
            disk(destination, name)
    if "VERSION" not in archive.namelist() or CATALOG not in archive.namelist():
        raise ValueError("incomplete release")
    version = archive.read("VERSION").decode().strip()
    packages = manifest(version, json.loads(archive.read(CATALOG)))
    runner = {"local-runner/bin/" + k for k in RUNNER}
    present = runner.intersection(archive.namelist())
    if present and (
        present != runner
        or archive.read("local-runner/bin/VERSION").decode().strip() != version
    ):
        raise ValueError("incomplete or stale runner")
    for item in items:
        name = item.filename
        if name.startswith("app/mobile_packages/"):
            filename = name[len("app/mobile_packages/") :]
            if filename not in packages:
                raise ValueError(f"uncatalogued asset: {name}")
            check_client(filename, archive.read(item), packages[filename])
        elif name not in runner and not include(name):
            raise ValueError(f"protected entry: {name}")
    if not any(n.filename.endswith("-Windows-x64-Setup.exe") for n in items):
        raise ValueError("missing Windows installer")
    bad = archive.testzip()
    if bad:
        raise ValueError(f"corrupt file: {bad}")
    return items


def package(root: Path) -> Path:
    root = root.resolve()
    version = disk(root, "VERSION").read_text("utf8").strip()
    files = git_paths(root)
    clients = manifest(version, json.loads(disk(root, CATALOG).read_bytes()))
    dist = disk(root, "dist")
    dist.mkdir(exist_ok=True)
    target = dist / f"autodev-hybrid-{version}.zip"
    # A failed build must never replace a previous usable archive.
    with tempfile.TemporaryDirectory(dir=dist) as tmp:
        output = Path(tmp) / "package.zip"
        with ZipFile(output, "w", ZIP_DEFLATED) as z:
            for name in files:
                if not repository_only(name):
                    z.write(disk(root, name), name)
            runner = disk(root, "local-runner/bin/VERSION")
            if runner.is_file() and runner.read_text("utf8").strip() == version:
                for file in RUNNER:
                    name = "local-runner/bin/" + file
                    z.write(disk(root, name), name)
            for name, meta in clients.items():
                source = disk(dist, name)
                if not source.exists() and not name.endswith(".exe"):
                    continue  # Compatibility with Windows-only manual repackaging.
                body = source.read_bytes()
                check_client(name, body, meta)
                z.writestr(
                    "app/mobile_packages/" + name, body, compress_type=ZIP_STORED
                )
        with ZipFile(output) as archive:
            validate(archive)
        os.replace(output, target)
    return target


def install(archive: Path, root: Path) -> None:
    root = root.resolve(strict=True)
    # Validate every member and every destination before touching the live tree.
    with ZipFile(archive) as z:
        entries = validate(z, root)
        for item in entries:
            dst = disk(root, item.filename)
            dst.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
                scratch = Path(tmp) / "new"
                with z.open(item) as src, scratch.open("wb") as out:
                    shutil.copyfileobj(src, out)
                scratch.chmod(0o755 if item.filename.endswith(".sh") else 0o644)
                os.replace(scratch, dst)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "install":
        install(Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[1:] == ["package"]:
        print(package(Path(__file__).resolve().parents[1]))
    else:
        raise SystemExit("package | install ARCHIVE ROOT")
