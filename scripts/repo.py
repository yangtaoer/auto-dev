"""Local & CI entry point. Run python scripts/repo.py --help."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED
from typing import NamedTuple

from package_inputs import VERSION, CATALOG, disk, git_paths, manifest, include

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "yangtaoer/auto-dev"
ASSET = "autodev-hybrid-latest.zip"


@dataclass(frozen=True, order=True)
class Version:
    major: int
    minor: int
    build: int

    @classmethod
    def parse(cls, value: str) -> "Version":
        if not VERSION.fullmatch(value):
            raise ValueError("expected MAJOR.MINOR-Beta.N")
        pair, n = value.split("-Beta.")
        major, minor = map(int, pair.split("."))
        result = cls(major, minor, int(n))
        if (
            result.minor >= 1000
            or result.build >= 1000
            or not 0 < result.code <= 2100000000
        ):
            raise ValueError("invalid or overlapping Android/HarmonyOS versionCode")
        return result

    def __str__(self):
        return f"{self.major}.{self.minor}-Beta.{self.build}"

    @property
    def code(self) -> int:
        return self.major * 1000000 + self.minor * 1000 + self.build

    @property
    def rust(self):
        return f"{self.major}.{self.minor}.0-beta.{self.build}"

    @property
    def marketing(self):
        return f"{self.major}.{self.minor}.{self.build}"


class Slot(NamedTuple):
    file: str
    pattern: str
    kind: str = "version"


SLOTS = [
    Slot("app/config.py", r'(?<=["\x27])\d+\.\d+-Beta\.\d+(?=["\x27])'),
    Slot("app/main.py", r'(?<=version=")\d+\.\d+-Beta\.\d+'),
    Slot(
        "deploy/backend/compose.yaml", r"(?<=image: autodev-backend:)\d+\.\d+-Beta\.\d+"
    ),
    Slot("deploy/cloud/compose.yaml", r"(?<=image: autodev-cloud:)\d+\.\d+-Beta\.\d+"),
    *(
        Slot(f"app/static/{n}.js", r"(?<=\?v=)\d+\.\d+-Beta\.\d+")
        for n in ("orb-scene", "appearance-ui", "citrus-platform")
    ),
    *(
        Slot(f"app/official_site/{n}", r"(?<=\?v=)\d+", "build")
        for n in ("index.html", "site.js", "fallback.js")
    ),
    *(
        Slot(
            f"{base}/Cargo.{ext}", r'(?m)(?<=^version = ")\d+\.\d+\.0-beta\.\d+', "rust"
        )
        for base in ("desktop", "local-runner/desktop")
        for ext in ("toml", "lock")
    ),
    Slot(
        "mobile/harmonyos/AppScope/app.json5",
        r'(?<="versionName": ")\d+\.\d+-Beta\.\d+',
    ),
    Slot("mobile/harmonyos/AppScope/app.json5", r'(?<="versionCode": )\d+', "code"),
    Slot(
        "mobile/harmonyos/entry/oh-package.json5",
        r'(?<="version": ")\d+\.\d+\.\d+',
        "marketing",
    ),
    Slot(
        "mobile/ios/AutoDev.xcodeproj/project.pbxproj",
        r"(?<=CURRENT_PROJECT_VERSION = )\d+",
        "build",
    ),
    Slot(
        "mobile/ios/AutoDev.xcodeproj/project.pbxproj",
        r"(?<=MARKETING_VERSION = )\d+\.\d+\.\d+",
        "marketing",
    ),
]


def version(root: Path = ROOT) -> Version:
    return Version.parse((root / "VERSION").read_text("utf8").strip())


def version_edits(root: Path, new: Version | None = None) -> dict[Path, bytes]:
    old = version(root)
    if new and new <= old:
        raise ValueError("version must increase")
    changes = {}
    for path, pattern, kind in SLOTS:
        dest = disk(root, path)
        data = changes.get(dest, dest.read_bytes())
        expected = str(getattr(old, kind, old)).encode()
        found = re.findall(pattern.encode(), data)
        if not found or set(found) != {expected}:
            raise ValueError(f"{path}: expected {kind} {expected.decode()}")
        if new:
            changes[dest] = re.sub(
                pattern.encode(), str(getattr(new, kind, new)).encode(), data
            )
    if new:
        changes[root / "VERSION"] = (str(new) + "\n").encode()
    else:
        feed = json.loads(disk(root, CATALOG).read_bytes())
        manifest(str(old), feed)
        page = (root / "app/official_site/index.html").read_text("utf8")
        # The other installation files and the update feed live in the catalog.
        install = feed.get("windows_install", {})
        bundle = install.get("files", {}).get("zip", {})
        apk = f"AutoDev-{old}-Android-debug.apk"
        digest = bundle.get("sha256", "")
        url = bundle.get("url", "")
        if (
            install.get("version") != str(old)
            or not re.fullmatch("[0-9a-f]{64}", digest)
            or not url.endswith(f"/{digest}/AutoDev-{old}-Windows-x64-FirstInstall.zip")
            or page.count(f'id="download-windows" href="{url}" download') != 1
            or page.count(f'id="client-windows" href="{url}" download') != 1
            or apk not in feed["packages"]
            or page.count(f'id="download-apk" href="./downloads/{apk}" download') != 1
            or page.count('id="open-web" href="/"') != 1
            or len(re.findall(r'<a\b[^>]*\sdownload(?=[\s=>])', page)) != 3
        ):
            raise ValueError(
                "run sync-client-releases.py with the matching signed assets"
            )
    return changes


def ios_source(root: Path = ROOT) -> Path:
    rel = Path("mobile/ios")
    items = (
        git("ls-files", "-z", "--", rel.as_posix(), root=root)
        .strip("\x00")
        .split("\x00")
    )
    target = disk(root, f"dist/AutoDev-{version(root)}-iOS-Source.zip")
    target.parent.mkdir(exist_ok=True)
    if not items or not all(include(n) for n in items):
        raise ValueError("unexpected iOS inputs")
    with ZipFile(target, "w", ZIP_DEFLATED) as archive:
        for name in items:
            archive.write(disk(root, name), Path(name).relative_to(rel).as_posix())
    return target


def bump(target: str | None):
    old = version()
    nxt = Version.parse(target or f"{old.major}.{old.minor}-Beta.{old.build + 1}")
    for path, data in version_edits(ROOT, nxt).items():
        path.write_bytes(data)
    print(f"{old} -> {nxt}; build clients, then python scripts/sync-client-releases.py")


def git(*args: str, root: Path = ROOT) -> str:
    return subprocess.check_output(["git", *args], cwd=root).decode("utf8").strip()


def command(*args: str, root: Path = ROOT):
    print("+", " ".join(args), flush=True)
    subprocess.run(args, check=True, cwd=root)


def credentials(data: bytes) -> bool:
    # Detect high confidence values, not variable names, placeholders or references.
    return bool(
        re.search(
            rb"-----BEGIN (?:RSA |OPENSSH |EC |DSA |ENCRYPTED )?PRIVATE KEY-----|"
            rb"(?:^|[^a-zA-Z0-9])(?:gh[pousr]_[\w]{32,}|github_pat_[\w]{50,}|AKIA[0-9A-Z]{16}|sk-[a-zA-Z0-9_.-]{36,})(?![a-zA-Z0-9_.-])|"
            rb"(?im:^\s*(?:TFS_PAT|OPENAI_API_KEY|ALIYUN_ACCESS_KEY_SECRET|AUTODEV_RUNNER_TOKEN|SMTP_PASSWORD)\s*=\s*['\"]?(?!replace-with-(?:a-random-token|163-authorization-code)\s*$)[A-Za-z0-9_+/=-]{20,}['\"]?\s*$)",
            data,
        )
    )


def staged(root: Path = ROOT):
    """Examine staged blobs even when the working copy is different."""
    names = subprocess.check_output(
        ["git", "diff", "--cached", "--diff-filter=ACMRT", "--name-only", "-z"],
        cwd=root,
    ).decode("utf8")
    permitted = set(git_paths(root))
    for name in filter(None, names.split("\0")):
        if name not in permitted:
            raise ValueError(f"unsafe staged path: {name}")
        content = subprocess.check_output(["git", "show", ":" + name], cwd=root)
        if b"\0" not in content[:8192] and credentials(content):
            raise ValueError(f"potential credentials in staged file: {name}")


def lint(root: Path = ROOT):
    files = git_paths(root)
    failures = []
    for name in files:
        file = disk(root, name)
        with file.open("rb") as f:
            head = f.read(8192)
            if b"\0" not in head and credentials(head + f.read()):
                failures.append(name)
    if failures:
        raise ValueError("potential credentials in " + ", ".join(failures))
    version_edits(root)
    scripts = [p for p in files if p.endswith((".sh", ".ps1"))]
    sh = shutil.which("bash")
    if os.name == "nt":
        bash = Path(shutil.which("git") or "").parent.parent / "bin/bash.exe"
        if bash.exists():
            sh = str(bash)
    if sh:
        for name in scripts:
            if name.endswith(".sh"):
                command(sh, "-n", name, root=root)
    ps = shutil.which("pwsh") or shutil.which("powershell")
    if ps:
        command(
            ps,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            r"""$ErrorActionPreference='Stop'
            $files=git ls-files -- '*.ps1'
            if($LASTEXITCODE){exit 1}
            foreach($file in $files){
              $tokens=$errors=$null
              $null=[System.Management.Automation.Language.Parser]::ParseFile(
                (Resolve-Path -LiteralPath $file).Path,[ref]$tokens,[ref]$errors)
              if($errors){throw ("{0} {1}" -f $file,($errors.Message -join ', '))}
            }""",
            root=root,
        )
    if not ps or not sh:
        print(
            "Unavailable syntax parser:",
            "PowerShell" if not ps else "",
            "Bash" if not sh else "",
        )
    print(
        "release", version(root), "tracked", len(files), "version bindings", len(SLOTS)
    )


def check(quick=False):
    lint()
    if quick:
        command(
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            "tests",
            "-p",
            "test_repo_*.py",
            "-v",
        )
        return
    command(sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v")
    command(
        "node",
        "--test",
        *[
            p.relative_to(ROOT).as_posix()
            for p in sorted((ROOT / "tests/js").glob("*.test.cjs"))
        ],
    )


def origin_matches(value: str) -> bool:
    return value.removesuffix(".git") in {
        f"https://github.com/{REPOSITORY}",
        f"git@github.com:{REPOSITORY}",
        f"ssh://git@github.com/{REPOSITORY}",
    }


def trusted_main():
    if git("branch", "--show-current") != "main" or not all(
        origin_matches(git("remote", "get-url", *flags, "origin"))
        for flags in ((), ("--push",))
    ):
        raise ValueError("expected main and the canonical origin")
    if git("ls-remote", "--exit-code", "origin", "refs/heads/main").split()[0] != git(
        "rev-parse", "HEAD"
    ):
        raise ValueError("origin/main moved or HEAD has not been pushed")


def sync_knowledge(message: str):
    """Validate and publish only the staged knowledge data. No release or business actions."""
    from scope_preflight import catalog

    name = "tests/fixtures/knowledge.json"
    trusted_main()
    if git("diff", "--cached", "--name-only") != name or git(
        "diff", "--name-only", "--", name
    ):
        raise ValueError("stage just " + name)
    before = git("write-tree")
    staged()
    catalog(ROOT / name)
    command(
        sys.executable,
        "-m",
        "unittest",
        "discover",
        "-s",
        "tests",
        "-p",
        "test_repo_scope.py",
        "-v",
    )
    trusted_main()
    if git("write-tree") != before or git("diff", "--name-only", "--", name):
        raise ValueError("knowledge input changed")
    command("git", "commit", "-m", message, "--", name)
    command("git", "push", "origin", "main")


def release_scope(message: str | None):
    trusted_main()
    if git("diff", "--name-only") or git("ls-files", "--others", "--exclude-standard"):
        raise ValueError("use a clean checkout; no implicit staging")
    staged = bool(git("diff", "--cached", "--name-only"))
    if staged != bool(message):
        raise ValueError("supply a message only for staged changes")
    parent = git("rev-parse", "HEAD")
    if not staged:
        tags = git("tag", "--list", "latest")
        if tags and git("rev-parse", "latest^{commit}") != parent:
            if version() <= Version.parse(git("show", "latest:VERSION")):
                raise ValueError("new release must advance the published version")
    if staged and version() <= Version.parse(git("show", "HEAD:VERSION")):
        raise ValueError("stage a bumped VERSION before release")
    return parent, git("write-tree")


def release(message: str | None):
    before = release_scope(message)
    staged()
    check()
    if before != release_scope(message):
        raise ValueError("source changed during checks")
    if message:
        command("git", "commit", "-m", message)
        command("git", "push", "origin", "main")


def main():
    parser = argparse.ArgumentParser(
        description="AutoDev · source, test and release checks"
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser(
        "bump", help="advance source versions (before building installers)"
    ).add_argument("version", nargs="?")
    sub.add_parser("ios-source", help="archive tracked iOS project inputs")
    sub.add_parser("lint", help="source inputs, version bindings and script syntax")
    sub.add_parser("check", help="lint + Python + JS").add_argument(
        "--quick", action="store_true"
    )
    sub.add_parser("release-gate", help="used by publish-github.ps1").add_argument(
        "--message"
    )
    sub.add_parser("staged", help="check staged inputs without accessing the network")
    sub.add_parser(
        "sync-knowledge", help="validate and push only a staged knowledge fixture"
    ).add_argument("--message", required=True)
    args = parser.parse_args()
    if args.action == "sync-knowledge":
        sync_knowledge(args.message)
    if args.action == "staged":
        staged()
    if args.action == "ios-source":
        print(ios_source())
    if args.action == "lint":
        lint()
    if args.action == "check":
        check(args.quick)
    if args.action == "bump":
        bump(args.version)
    if args.action == "release-gate":
        release(args.message)


if __name__ == "__main__":
    main()
