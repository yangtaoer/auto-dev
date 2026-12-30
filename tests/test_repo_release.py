"""Executable package, CI and upgrade boundary. No live clients or server."""

import hashlib
import json
from pathlib import Path
import stat
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import package_inputs as bundle
import repo


class ReleaseBoundary(unittest.TestCase):
    def test_release_identity(self):
        v = repo.version()
        self.assertEqual(repo.version_edits(ROOT), {})
        candidate = repo.Version.parse(f"{v.major}.{v.minor + 1}-Beta.1")
        updates = repo.version_edits(ROOT, candidate)
        self.assertEqual(
            set(updates), {ROOT / p.file for p in repo.SLOTS} | {ROOT / "VERSION"}
        )
        self.assertEqual(repo.Version.parse("1.0-Beta.120").code, 1000120)
        for bad in (
            "1.0.120",
            "1.0-Beta.001",
            "1.0-Beta.1000",
            "1.0-Beta.0",
            "1.0-Beta.1\n",
        ):
            with self.assertRaises(ValueError):
                repo.Version.parse(bad)
        with self.assertRaises(ValueError):
            repo.version_edits(ROOT, v)
        self.assertTrue(
            repo.origin_matches("https://github.com/yangtaoer/auto-dev.git")
        )
        self.assertTrue(repo.origin_matches("git@github.com:yangtaoer/auto-dev.git"))
        for bad in (
            "https://github.com/other/auto-dev",
            "https://example.invalid/yangtaoer/auto-dev.git",
        ):
            self.assertFalse(repo.origin_matches(bad))

    def test_knowledge_sync_rejects_a_mixed_index(self):
        with (
            mock.patch.object(repo, "trusted_main"),
            mock.patch.object(
                repo, "git", return_value="tests/fixtures/knowledge.json\napp/main.py"
            ),
            mock.patch.object(repo, "command") as call,
        ):
            with self.assertRaises(ValueError):
                repo.sync_knowledge("sample")
            call.assert_not_called()

    def test_preflight_stops_before_publishing(self):
        with (
            mock.patch.object(repo, "release_scope", return_value=("parent", "tree")),
            mock.patch.object(repo, "check", side_effect=RuntimeError),
            mock.patch.object(repo, "command") as call,
        ):
            with self.assertRaises(RuntimeError):
                repo.release("change")
            call.assert_not_called()
        with (
            mock.patch.object(
                repo, "release_scope", side_effect=[("a", "b"), ("a", "c")]
            ),
            mock.patch.object(repo, "check"),
            mock.patch.object(repo, "command") as call,
        ):
            with self.assertRaises(ValueError):
                repo.release("change")
            call.assert_not_called()

    def test_templates_metadata_and_stress(self):
        for valid in (
            ".env.example",
            ".gitignore",
            "app/database/schema.sql",
            "mobile/ios/App.xcodeproj/project.pbxproj",
            "deploy/backend/.env.backend.example",
            r"local-runner\.env.runner.example",
            "app/static/building.svg",
            "app/static/img/Test.PNG",
            "src/contest.py",
            "深" * 96 + "/控制器.py",
            "scripts/data_model.py",
            "a/" * 310 + "app.txt",
        ):
            self.assertTrue(bundle.include(valid), valid)
        for forbidden in (
            "deploy/backend/.env.backend",
            "local-runner/.env.runner",
            "deploy/cloud/.env.production",
            "a/SecRETs/key",
            "x/.ENV.LOCAL",
            "archive/.env.example.tmp",
            "customer.sqlite3",
            "db.db-shm",
            "cache.db-wal",
            "tmp.db-journal",
            "x/__pycache__/x",
            "local-runner/bin/VERSION",
            "app/mobile_packages/other.apk",
            "local-runner/desktop/target/a",
            "deploy/cloud/backups/live",
            "deploy/backend/data/cache.bin",
            "output/handoff.md",
            "dist/a.zip",
            "路径/" * 310 + "sEcReTs/a",
            "a/.git/index",
            "temp/user.pfx",
            "a/key.p12",
            "app.a.",
            "NUL.txt",
            "",
            r"..\unsafe.py",
            "C:/tmp/x.py",
            "src/../README.md",
            "app\0.py",
            "app//a",
            "a/./b",
            "file:alt",
        ):
            self.assertFalse(bundle.include(forbidden), forbidden)
        self.assertTrue(repo.credentials(b"-----BEGIN " + b"PRIVATE KEY-----"))
        self.assertTrue(repo.credentials(b"TFS_PAT=" + b"x" * 45))
        self.assertTrue(repo.credentials(b"sk-ws-" + b"demo." * 12))
        self.assertFalse(repo.credentials(b"TFS_PAT=example"))
        self.assertFalse(
            repo.credentials(b"SMTP_PASSWORD=replace-with-163-authorization-code")
        )
        self.assertTrue(repo.credentials(b"SMTP_PASSWORD=replace-with-1234567890"))

    def test_automatic_context_budget(self):
        self.assertFalse((ROOT / "AGENTS.md").exists())
        self.assertFalse((ROOT / ".cursorrules").exists())
        for directory, pattern in (
            (".agents/skills", "SKILL.md"),
            (".cursor/rules", "*.mdc"),
        ):
            self.assertEqual(list((ROOT / directory).rglob(pattern)), [])

    def test_publish_and_update_entry_points(self):
        publish = (ROOT / "scripts/publish-github.ps1").read_text("utf8")
        self.assertLess(publish.index("release-gate"), publish.index("git tag"))
        self.assertLess(
            publish.index("$LatestZip $WindowsPackage --clobber"),
            publish.index("$ChecksumFile --clobber"),
        )
        self.assertIn(repo.ASSET, publish)
        update = (ROOT / "deploy/backend/update-from-github.sh").read_text("utf8")
        self.assertIn(repo.ASSET, update)
        self.assertLess(
            update.index("sha256sum --check"), update.index("package_inputs.py")
        )
        self.assertLess(update.index("package_inputs.py"), update.index("./upgrade.sh"))
        self.assertNotIn("unzip -oq", update)
        manual = (ROOT / ".github/workflows/release-latest.yml").read_text("utf8")
        self.assertIn("workflow_dispatch", manual)
        self.assertIn("scripts/publish-github.ps1", manual)


class Installer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source = self.root / "source"
        self.target = self.root / "installed"
        self.source.mkdir()
        self.target.mkdir()
        self.v = "1.0-Beta.22"
        meta = {"bytes": 7, "sha256": hashlib.sha256(b"payload").hexdigest()}
        self.catalog = {
            "version": self.v,
            "packages": {f"AutoDev-{self.v}-{k}": meta for k in bundle.CLIENTS},
            "windows_update": {"version": self.v, **meta},
        }
        self.name = next(n for n in self.catalog["packages"] if n.endswith(".exe"))
        self.files = {
            "VERSION": self.v.encode(),
            bundle.CATALOG: json.dumps(self.catalog).encode(),
            "app/index.py": b"print(0)",
        }
        for name, body in self.files.items():
            dest = self.source / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
        self.git("init", "-q")
        self.git("add", "--", ".")
        (self.source / "dist").mkdir()
        (self.source / "dist" / self.name).write_bytes(b"payload")
        self.protected = [
            "deploy/backend/secrets/key.txt",
            "deploy/backend/.env.backend",
            "deploy/backend/data/current.sqlite3",
        ]
        for name in self.protected:
            p = self.target / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"retained")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "core.autocrlf=false", *args],
            cwd=self.source,
            stderr=subprocess.PIPE,
        )

    def test_staged_blob_not_its_replacement_is_checked(self):
        script = self.source / "app/index.py"
        script.write_bytes(b"TFS_PAT=" + b"x" * 39)
        self.git("add", "--", "app/index.py")
        script.write_text("clean contents", encoding="utf8")
        with self.assertRaises(ValueError):
            repo.staged(self.source)

    def test_only_indexed_sources_and_catalogued_clients(self):
        (self.source / "unpublished.py").write_text("not in Git", encoding="utf8")
        (self.source / "dist/other.exe").write_bytes(b"unknown")
        published = bundle.package(self.source)
        with zipfile.ZipFile(published) as z:
            self.assertEqual(
                set(z.namelist()), {*self.files, "app/mobile_packages/" + self.name}
            )
        bundle.install(published, self.target)
        self.assertEqual((self.target / "VERSION").read_bytes(), self.files["VERSION"])
        for name in self.protected:
            self.assertEqual((self.target / name).read_bytes(), b"retained")
        digest = published.read_bytes()
        (self.source / "dist" / self.name).write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            bundle.package(self.source)
        self.assertEqual(digest, published.read_bytes())
        (self.source / ".env.runner").write_text("sample", encoding="utf8")
        self.git("add", ".env.runner")
        with self.assertRaises(ValueError):
            bundle.git_paths(self.source)

    def test_rejects_entire_archive_before_first_write(self):
        for forbidden in [
            *self.protected,
            "../escape",
            r"app\..\escape",
            "app/mobile_packages/fake.exe",
            "APP/INDEX.py",
            "app/./index.py",
            "other:stream",
            "local-runner/bin/autodev-runner.exe",
            "sample.link",
        ]:
            with self.subTest(name=forbidden):
                bad = self.root / "bad.zip"
                with zipfile.ZipFile(bad, "w") as z:
                    for name, data in self.files.items():
                        z.writestr(name, data)
                    z.writestr("app/mobile_packages/" + self.name, b"payload")
                    zi = zipfile.ZipInfo(forbidden)
                    if forbidden == "sample.link":
                        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                    z.writestr(zi, b"not allowed")
                with self.assertRaises(ValueError):
                    bundle.install(bad, self.target)
                self.assertFalse((self.target / "VERSION").exists())
                for name in self.protected:
                    self.assertEqual((self.target / name).read_bytes(), b"retained")

    def test_linked_directory_cannot_redirect_updates(self):
        try:
            (self.target / "app").symlink_to(
                self.target / "deploy/backend/data", target_is_directory=True
            )
        except OSError:
            if os.name != "nt" or not shutil.which("pwsh"):
                raise
            subprocess.run(
                [
                    "pwsh",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "New-Item -ItemType Junction -Path $env:TEST_LINK -Target $env:TEST_DEST -ErrorAction Stop | Out-Null",
                ],
                env=dict(
                    os.environ,
                    TEST_LINK=str(self.target / "app"),
                    TEST_DEST=str(self.target / "deploy/backend/data"),
                ),
                check=True,
            )
        with self.assertRaises(ValueError):
            bundle.install(bundle.package(self.source), self.target)
        self.assertFalse((self.target / "VERSION").exists())
