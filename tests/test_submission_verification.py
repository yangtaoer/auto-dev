import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

@unittest.skipUnless(shutil.which("git"), "Git unavailable")
class SubmissionVerificationTests(unittest.TestCase):
    def setUp(self):
        from app.services import command_logs, delivery, pr_validation_recovery, submission_verification

        self.git = delivery.git
        self.command_logs = command_logs
        self.recovery = pr_validation_recovery
        self.verifier = submission_verification
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = "src/main/java/example/NoticeControllerSC.java"
        self.original = b'class NoticeControllerSC {\r\n    void build() { json.set("total", value); }\r\n}\r\n'
        self.fixed = self.original.replace(b"json.set", b"json.put")
        self.backend = self.repository("region-backend")
        self.frontend = self.repository("region-frontend")
        self.detail = {"id": "request-1771016", "work_item_id": 1771016}
        self.worker = SimpleNamespace(
            store=Mock(), stop_event=threading.Event(), _check_cancelled=Mock(),
            _build_environment=Mock(return_value={"AUTODEV_CHANGED_REPOSITORIES": "both"}),
            progress_output=Mock(return_value=Mock()),
        )
        self.worker.store.get_status.return_value = "submitting"
        self.build = self.enterContext(patch("app.services.submission_verification.run_command"))
        self.model = self.enterContext(patch("app.services.submission_verification.CodexRunner"))
        self.sonar = self.enterContext(patch("app.services.sonar_preflight.analyze", return_value=(
            [], [], {"version": "test", "active_rules": 356},
        )))

    def repository(self, name):
        root = self.workspace / name
        root.mkdir()
        self.git(root, "init", "--quiet", "-b", "feature/1771016")
        self.git(root, "config", "user.name", "Build fixture")
        self.git(root, "config", "user.email", "build@example.invalid")
        self.git(root, "config", "core.autocrlf", "false")
        path = root / self.source
        path.parent.mkdir(parents=True)
        path.write_bytes(b"class NoticeControllerSC {}\r\n")
        self.git(root, "add", ".")
        self.git(root, "commit", "--quiet", "-m", "base")
        base = self.git(root, "rev-parse", "HEAD")
        path.write_bytes(self.original)
        self.git(root, "add", "--", self.source)
        self.git(root, "commit", "--quiet", "-m", "feat(#1771016): report total")
        return {"name": name, "branch": "feature/1771016", "worktree_path": str(root), "base_commit": base,
                "base_branch": "dev", "commit_hash": self.git(root, "rev-parse", "HEAD"), "changed_files": [self.source]}

    def failure(self, path):
        name = path.as_posix()
        if path.drive:
            name = "/" + name
        output = f"[ERROR] {name}:[55,21] 找不到符号\n[ERROR] 方法 set(java.lang.String,java.lang.Object)"
        return self.command_logs.CommandFailure("Maven exited 1", output)

    def verification(self):
        return self.verifier.verify(self.worker, self.detail, {}, self.workspace, [self.backend, self.frontend], "same-maven-command")

    def test_maven_reactor_outputs_survive_verification_and_repeat_build(self):
        root = Path(self.backend["worktree_path"])
        module = root / "th-oms-po-limit-module-xj"
        module.mkdir()
        (module / "pom.xml").write_text("<project/>", encoding="utf-8")
        self.git(root, "add", "th-oms-po-limit-module-xj/pom.xml")
        self.git(root, "commit", "-m", "module")
        self.backend["commit_hash"] = self.git(root, "rev-parse", "HEAD")
        tree = self.git(root, "write-tree")
        jar = module / "target/module-SNAPSHOT.jar"
        metadata = module / "target/maven-archiver/pom.properties"

        def build(*args, **kwargs):
            metadata.parent.mkdir(parents=True, exist_ok=True)
            metadata.write_text("version=1.0.1-SNAPSHOT", encoding="utf-8")
            jar.write_bytes(b"rebuilt")
            return "BUILD SUCCESS"

        self.build.side_effect = build
        for _ in range(2):
            self.assertEqual(self.verification(), "BUILD SUCCESS")
            self.assertEqual(self.git(root, "write-tree"), tree)
            self.assertEqual(jar.read_bytes(), b"rebuilt")
            self.assertTrue(metadata.is_file())
        self.model.assert_not_called()

        self.git(root, "add", "--", jar.relative_to(root).as_posix())
        with self.assertRaisesRegex(RuntimeError, "module-SNAPSHOT.jar"):
            self.verification()
        self.assertEqual(self.build.call_count, 2)

    def test_real_source_changes_still_fail_with_actionable_path(self):
        root = Path(self.backend["worktree_path"])

        def build(*args, **kwargs):
            (root / self.source).write_bytes(self.fixed)
            return "BUILD SUCCESS"

        self.build.side_effect = build
        with self.assertRaisesRegex(RuntimeError, "快照不一致.*NoticeControllerSC.java"):
            self.verification()
        self.assertEqual((root / self.source).read_bytes(), self.fixed)
        self.model.assert_not_called()

    def test_repairs_only_the_failing_repository_and_rebuilds_all_changes(self):
        root = Path(self.backend["worktree_path"])
        other = Path(self.frontend["worktree_path"])
        old = self.backend["commit_hash"]
        other_head = self.frontend["commit_hash"]
        source = root / self.source
        self.model.return_value.repair_pr_validation.return_value = {
            "fixed": True, "renames": [], "replacements": [{"path": self.source, "old": "json.set", "new": "json.put"}],
        }

        def build(*args, **kwargs):
            self.assertEqual(args, ("same-maven-command", self.workspace))
            self.assertEqual(kwargs["env_overrides"]["AUTODEV_CHANGED_REPOSITORIES"], "both")
            self.assertEqual(self.git(root, "rev-parse", "HEAD"), old)
            if self.build.call_count == 1:
                raise self.failure(source)
            self.assertEqual(source.read_bytes(), self.fixed)
            self.assertEqual((other / self.source).read_bytes(), self.original)
            return "both repositories verified"

        self.build.side_effect = build
        self.assertEqual(self.verification(), "both repositories verified")
        self.sonar.assert_called_once()
        self.assertEqual(self.build.call_count, 2)
        self.assertEqual(self.model.return_value.repair_pr_validation.call_args.kwargs["cwd"], root)
        self.assertEqual(self.git(root, "rev-parse", "HEAD^"), old)
        self.assertEqual(self.backend["commit_hash"], self.git(root, "rev-parse", "HEAD"))
        self.assertEqual(self.git(root, "status", "--porcelain"), "")
        self.assertEqual(self.git(other, "rev-parse", "HEAD"), other_head)

    def test_unrelated_source_and_infrastructure_failures_do_not_start_repair(self):
        for failure in (self.failure(self.workspace / "other" / self.source),
                        self.command_logs.CommandFailure("timeout", "[ERROR] Connection timed out downloading Maven artifact")):
            with self.subTest(failure=failure):
                self.build.side_effect = failure
                with self.assertRaises(self.command_logs.CommandFailure) as caught:
                    self.verification()
                self.assertIs(caught.exception, failure)
        self.model.assert_not_called()

    def test_exhausted_repair_leaves_original_commit_and_index_intact(self):
        root = Path(self.backend["worktree_path"])
        source = root / self.source
        old = self.backend["commit_hash"]
        self.build.side_effect = self.failure(source)
        self.model.return_value.repair_pr_validation.side_effect = [
            {"fixed": True, "replacements": [{"path": self.source, "old": "json.set", "new": "json.put"}]},
            {"fixed": True, "replacements": [{"path": self.source, "old": "json.put", "new": "json.replace"}]},
        ]
        with self.assertRaises(self.command_logs.CommandFailure):
            self.verification()
        self.assertEqual(self.build.call_count, 3)
        self.assertEqual(self.model.return_value.repair_pr_validation.call_count, 2)
        self.assertEqual(self.git(root, "rev-parse", "HEAD"), old)
        self.assertEqual(source.read_bytes(), self.original)
        self.assertEqual(self.git(root, "status", "--porcelain"), "")

    def test_crlf_is_accepted_and_trailing_spaces_still_fail(self):
        root = Path(self.backend["worktree_path"])
        path = root / self.source
        path.write_bytes(self.fixed)
        self.git(root, "add", "--", self.source)
        self.recovery.check_repair_whitespace(root, {self.source: (self.original, self.fixed)})

        invalid = self.fixed.replace(b"value); }", b"value); }  ")
        path.write_bytes(invalid)
        self.git(root, "add", "--", self.source)
        with self.assertRaisesRegex(RuntimeError, "trailing whitespace"):
            self.recovery.check_repair_whitespace(root, {self.source: (self.original, invalid)})
