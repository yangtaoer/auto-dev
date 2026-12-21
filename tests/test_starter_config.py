"""Regression coverage for the Tianfu starter-only delivery boundary."""
import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


@unittest.skipUnless(shutil.which("git"), "Git unavailable")
class StarterConfigTests(unittest.TestCase):
    name = "th-oms-tile-starter"
    rid = "fixture"
    tracked = "src/main/config/bootstrap-limit-sc-tf.yml"
    new = "deploy/1780317/refresh-limit-sc-tf.yml"
    code = "src/main/java/App.java"

    def setUp(self):
        from app.config import settings
        from app.orchestrator import Worker
        from app.services.delivery import git
        from app.services.starter_config import separate_starter_configs

        self.git = git
        self.split = separate_starter_configs
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.addCleanup(object.__setattr__, settings, "data_dir", settings.data_dir)
        object.__setattr__(settings, "data_dir", self.data)
        self.root = settings.worktree_dir / self.rid / self.name
        self.root.mkdir(parents=True)
        git(self.root, "init", "-b", "feature/test")
        git(self.root, "config", "user.name", "Test")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "config", "core.autocrlf", "false")
        self.put(self.tracked, "time: 15\n")
        self.put(self.code, "class App {}\n")
        git(self.root, "add", "--", self.tracked, self.code)
        git(self.root, "commit", "-m", "base")
        self.state = dict(name=self.name, branch="feature/test", base_branch="dev-limit",
                          worktree_path=str(self.root), base_commit=git(self.root, "rev-parse", "HEAD"),
                          repository_path=str(self.root), status="prepared", changed_files=[])
        self.project = dict(project_key="tianfu-section", name="天府断面", verification_command="verify",
                            simulation_mode=False, tfs_collection_url="https://tfs.invalid")
        self.detail = dict(id=self.rid, work_item_id=1780317, policy_snapshot=self.project,
                           task_type="development", delivery_mode="sichuan_auto_review",
                           delivery_options=["auto_release"], artifacts=[], repository_states=[self.state])
        store = Mock(remote=False)
        store.detail.side_effect = lambda _: self.detail
        store.update_request.side_effect = lambda _, **fields: self.detail.update(fields)
        store.add_artifact.side_effect = self.record
        store.ensure_acceptance.return_value = {}
        store.relevant_experiences.return_value = []
        store.prior_requests.return_value = []
        store.get_status.return_value = "developing"
        self.worker = Worker(store=store)

    def put(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode("utf-8"))

    def record(self, rid, kind, name, local_path, external_url):
        self.assertEqual(rid, self.rid)
        artifacts = self.detail["artifacts"]
        artifacts.append(dict(id=len(artifacts)+1, kind=kind, name=name, local_path=local_path, external_url=external_url))
        return len(artifacts)

    def gate(self):
        from app.services.commit_policy import committable_changes
        from app.services.delivery_assets import reconcile_delivery_assets
        self.state["changed_files"] = committable_changes(self.root, self.state["base_commit"])
        assets, blockers = reconcile_delivery_assets(self.project, [self.state], {})
        self.assertEqual(blockers, [])
        return {"status": "passed", "checks": [], "delivery_assets": assets, "warnings": [], "blockers": []}

    def prepare(self):
        return self.split(self.worker, self.rid, self.project, [self.state], self.gate())

    def test_mixed_changes_only_push_code_and_templates_survive_recollection(self):
        from app.services.submission_verification import _verify_workspace
        previous = "deploy/1778774/fusion-limit-sc-tf.yml"
        self.put(previous, "interval: 5\n")
        self.git(self.root, "add", "--", previous)
        self.git(self.root, "commit", "-m", "upstream")
        self.state["base_commit"] = self.git(self.root, "rev-parse", "HEAD")
        self.put(self.tracked, "time: 45\r\npassword: private-literal\r\n")
        self.put(self.new, "refresh: true\n")
        self.put(previous, "interval: 1\n")
        self.put(self.code, "class App { int interval; }\n")
        self.git(self.root, "add", "--", previous, self.new)
        self.assertEqual(self.prepare(), 3)
        self.assertEqual(self.state["changed_files"], [self.code])
        self.assertCountEqual(self.state["delivery_only_configs"], [previous, self.new, self.tracked])
        self.assertFalse((self.root / self.new).exists())
        self.assertEqual((self.root / previous).read_text(), "interval: 5\n")
        self.assertEqual((self.root / self.tracked).read_text(), "time: 15\n")
        remote = self.data / "upstream.git"
        self.git(self.root, "init", "--bare", str(remote))
        self.git(self.root, "remote", "add", "origin", str(remote))
        commit = self.worker._commit_and_push(self.root, self.detail, {"id": 1780317, "title": "refresh"},
                                              self.project, self.state["branch"], base_commit=self.state["base_commit"])
        self.state["commit_hash"] = commit
        self.assertEqual(self.git(remote, "rev-parse", self.state["branch"]), commit)
        self.assertEqual(self.git(remote, "diff", "--name-only", self.state["base_commit"], commit), self.code)
        self.assertEqual(_verify_workspace(self.state, set()), self.git(self.root, "rev-parse", "HEAD^{tree}"))
        self.worker._collect_delivery_assets(self.rid, self.detail, self.project)
        self.assertEqual(len(self.detail["artifacts"]), 3)
        for item in self.detail["quality_gate_result"]["delivery_assets"]:
            target = self.worker.artifacts.request_dir(self.rid) / "config" / self.name / item["path"]
            self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), item["delivery_sha256"])
            self.assertNotIn(b"\r\r\n", target.read_bytes())
            self.assertNotIn("private-literal", target.read_text(encoding="utf-8"))
        target = self.worker.artifacts.request_dir(self.rid) / "config" / self.name / self.tracked
        self.assertIn("time: 45", target.read_text(encoding="utf-8"))
        target.write_bytes(b"invalid")
        with self.assertRaisesRegex(RuntimeError, "独立配置"):
            self.worker._collect_delivery_assets(self.rid, self.detail, self.project)

    def run_workflow(self, states, gate):
        self.worker._validate = Mock(return_value={"id": 1780317, "title": "config", "revision": 1})
        self.worker._validate_delivery_plan = Mock()
        self.worker._prepare_worktrees = Mock(return_value=(self.root.parent, states, self.state["branch"]))
        self.worker._run_with_recovery = Mock(return_value=SimpleNamespace(
            result={"summary": "ready", "decision": "completed", "blocking_risks": [], "risks": []}, thread_id="test"))
        self.worker._commit_and_push = Mock(wraps=self.worker._commit_and_push)
        self.worker._push_feature_commit = Mock()
        self.worker._create_pr = Mock(return_value={"id": 17, "url": "https://tfs.invalid/17"})
        self.worker._approve_sichuan_pull_requests = Mock()
        self.worker._coordinated_release = Mock(return_value=False)
        self.worker._fail = Mock(side_effect=lambda _, exc: self.fail(str(exc)))
        with patch("app.orchestrator.evaluate_development_quality", return_value=gate), \
                patch("app.services.submission_verification.run_command", return_value="OK"):
            self.worker.run_request(self.rid)

    def test_config_only_workflow_skips_commit_and_pr_but_reaches_release(self):
        self.put(self.new, "refresh: true\n")
        self.run_workflow([self.state], self.gate())
        self.worker._commit_and_push.assert_not_called()
        self.worker._create_pr.assert_not_called()
        self.worker._coordinated_release.assert_called_once()
        self.assertEqual(self.state["status"], "config_only")
        self.assertEqual(self.state["changed_files"], [])
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.state["base_commit"])
        self.assertEqual([a["name"] for a in self.detail["artifacts"]], [self.name + "/" + self.new])

    def test_other_repository_reaches_merge_and_release_without_a_starter_pr(self):
        from app.services.execution_recovery import submission_ready

        self.put(self.new, "interval: 1\n")
        gate = self.gate()
        other = self.root.parent / "th-oms-po-limit"
        self.git(self.root, "clone", "--quiet", str(self.root), str(other))
        (other / self.code).write_text("class App { int interval; }\n")
        code = {**self.state, "name": other.name, "worktree_path": str(other), "repository_path": str(other),
                "base_branch": "dev", "changed_files": [self.code]}
        self.run_workflow([self.state, code], gate)
        self.assertEqual(self.detail["status"], "waiting_merge")
        self.worker._push_feature_commit.assert_called_once()
        self.assertEqual(self.worker._push_feature_commit.call_args.args[0], other)
        self.worker._create_pr.assert_called_once()
        self.assertNotIn("pr_id", self.state)
        self.assertTrue(submission_ready(self.detail))
        with patch("app.orchestrator.TfsClient") as tfs:
            tfs.return_value.get_pull_request.return_value = {"id": 17, "status": "completed", "merge_commit": "f" * 40}
            self.worker.poll_merge(self.rid)
            tfs.return_value.get_pull_request.assert_called_once_with(str(other), 17)
        self.worker._coordinated_release.assert_called_once()
        self.assertEqual(len(self.detail["artifacts"]), 1)
        self.assertEqual(self.detail["repository_states"][0]["delivery_only_configs"], [self.new])

    def test_starter_fetch_tracks_dev_limit_even_in_a_dev_only_clone(self):
        origin = self.data / "upstream.git"
        self.git(self.root, "init", "--bare", str(origin))
        self.git(self.root, "remote", "add", "origin", str(origin))
        self.git(self.root, "push", "origin", "HEAD:refs/heads/dev", "HEAD:refs/heads/dev-limit")
        self.git(self.root, "config", "remote.origin.fetch", "+refs/heads/dev:refs/remotes/origin/dev")
        self.git(self.root, "update-ref", "-d", "refs/remotes/origin/dev-limit")
        project = {**self.project, "repository_paths": [str(self.root)],
                   "repository_base_branches": {self.name: "dev-limit"}}
        with patch("app.services.repository_composition.validate_starter_composition"):
            _, states, _ = self.worker._prepare_worktrees("next-task", {"id": 123}, project)
        self.assertEqual(states[0]["base_commit"], self.state["base_commit"])
        self.assertEqual(self.git(self.root, "rev-parse", "origin/dev-limit"), self.state["base_commit"])

    def test_other_projects_and_regular_code_are_not_filtered(self):
        from app.services.artifact_contract import delivery_only_config
        from app.project_experience import apply_project_experience
        self.assertTrue(delivery_only_config(self.project, "th-oms-starter-vue", "deploy/runtime.properties"))
        self.assertIn("只作为配置交付物", apply_project_experience(self.project)["development_instructions"])
        self.assertFalse(delivery_only_config(self.project, "th-oms-po-limit", self.tracked))
        for path in ("pom.xml", "src/utils/request.js", "package.json", "deploy/change.sql", self.code):
            self.assertFalse(delivery_only_config(self.project, self.name, path))
        self.project["project_key"] = "other"
        self.put(self.new, "refresh: true\n")
        self.assertEqual(self.prepare(), 0)
        self.assertEqual(self.state["changed_files"], [self.new])
        self.assertTrue((self.root / self.new).exists())

    def test_precommitted_config_and_late_additions_cannot_be_pushed(self):
        from app.services.commit_policy import stage_delivery_changes
        self.put(self.new, "refresh: true\n")
        with self.assertRaisesRegex(RuntimeError, "阻止"):
            stage_delivery_changes(self.root, project=self.project)
        self.assertEqual(self.git(self.root, "diff", "--cached", "--name-only"), "")
        self.git(self.root, "add", "--", self.new)
        self.git(self.root, "commit", "-m", "unexpected config")
        with self.assertRaisesRegex(RuntimeError, "阻止"):
            self.prepare()

    def test_upload_failure_preserves_the_workspace_and_prevents_submission(self):
        self.put(self.new, "refresh: true\n")
        self.worker.artifacts.recorder = Mock(side_effect=RuntimeError("upload failed"))
        with self.assertRaisesRegex(RuntimeError, "upload failed"):
            self.prepare()
        self.assertEqual((self.root / self.new).read_text(), "refresh: true\n")
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.state["base_commit"])

    def test_deletion_and_different_staged_version_are_not_silently_published(self):
        (self.root / self.tracked).unlink()
        with self.assertRaisesRegex(RuntimeError, "不能直接删除"):
            self.prepare()
        self.put(self.tracked, "time: 20\n")
        self.git(self.root, "add", "--", self.tracked)
        self.put(self.tracked, "time: 30\n")
        with self.assertRaisesRegex(RuntimeError, "暂存内容|未暂存"):
            self.prepare()
        self.assertEqual(self.git(self.root, "show", ":" + self.tracked), "time: 20")
        self.assertEqual((self.root / self.tracked).read_text(), "time: 30\n")
