from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch


class PullRequestValidationRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        from app.services import pr_validation_recovery

        self.recovery = pr_validation_recovery
        self.original, self.preview, self.fixed = "a" * 40, "b" * 40, "c" * 40
        self.branch = "feature/5-review"
        self.path = "src/Feature.java"
        self.state = {
            "name": "repo", "repository_path": "main-repo", "worktree_path": "worktree",
            "pr_id": 12, "commit_hash": self.original, "branch": self.branch, "base_branch": "dev",
            "changed_files": [self.path],
        }
        self.detail = {
            "id": "job", "work_item_id": 5, "commit_hash": self.original,
            "policy_snapshot": {"verification_command": "verify"},
            "recovery_context": {"verified_commits": {"repo": self.original}},
            "repository_states": [self.state],
        }
        self.pr = {
            "id": 12, "status": "active", "project": "DCS", "project_id": "project-id", "repository": "repo",
            "source_commit": self.original, "merge_commit": self.preview,
            "source_branch": self.branch, "target_branch": "dev",
            "reviewer_approved": True, "auto_complete_enabled": True,
        }
        self.policy = {
            "status": "rejected", "evaluationId": "evaluation-id",
            "configuration": {"isEnabled": True, "isBlocking": True, "settings": {"buildDefinitionId": 17}},
            "context": {"buildId": 21, "lastMergeSourceCommitId": self.original, "lastMergeCommitId": self.preview},
        }
        self.worker = Mock()
        self.worker.stop_event.is_set.return_value = False
        self.worker.store.get_status.return_value = "waiting_merge"
        self.tfs = Mock()
        self.tfs.pull_request_policies.return_value = [self.policy]
        self.tfs.get_pull_request.return_value = self.pr
        self.tfs.branch_head.return_value = self.original

    def maintain(self, *, automatic_review=True) -> str:
        return self.recovery.maintain(
            self.worker, self.detail, [self.state], self.state, self.pr, self.tfs,
            automatic_review=automatic_review,
        )

    def test_only_current_required_build_failure_is_eligible(self) -> None:
        matching = self.policy
        optional = {**matching, "configuration": {**matching["configuration"], "isBlocking": False}}
        stale = {**matching, "context": {**matching["context"], "lastMergeCommitId": "f" * 40}}
        running = {**matching, "status": "running"}
        self.tfs.pull_request_policies.return_value = [optional, stale, running, matching]
        self.assertEqual([check.build_id for check in self.recovery.failed_checks(self.tfs, self.pr)], [21])

    def test_source_failure_is_repaired_verified_and_pushed_to_the_same_branch(self) -> None:
        self.tfs.failed_pull_request_build_log.return_value = [
            "[ERROR] COMPILATION ERROR", "[ERROR] src/Feature.java:[12] cannot find symbol",
        ]
        worktree = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source = worktree / self.path
        source.parent.mkdir()
        source.write_text("return 7\n", encoding="utf-8")
        actions = []
        state = {"head": self.original}

        def git(_root, *args, **kwargs):
            if args == ("rev-parse", "HEAD"):
                return state["head"]
            if args == ("rev-parse", "HEAD^"):
                return self.original
            if args == ("rev-parse", f"{self.fixed}^"):
                return self.original
            if args in {("write-tree",), ("rev-parse", f"{self.fixed}^{{tree}}")}:
                return "f" * 40
            if args == ("branch", "--show-current"):
                return self.branch
            if args[-2:] == ("--cached", "--name-only"):
                return self.path
            if args[0] == "commit-tree":
                actions.append("commit")
                return self.fixed
            if args[0] == "update-ref":
                state["head"] = self.fixed
            if args[0] == "push":
                self.assertIn(f"{self.fixed}:refs/heads/{self.branch}", args)
                actions.append("push")
            return ""

        def repair(**kwargs):
            self.assertIn("cannot find symbol", kwargs["diagnostics"])
            self.assertEqual(kwargs["sources"], {self.path: "return 7\n"})
            actions.append("repair")
            return {"fixed": True, "summary": "修复编译错误",
                    "replacements": [{"path": self.path, "old": "return 7", "new": "return 7;"}]}

        with patch.object(self.recovery, "_checked_worktree", return_value=worktree), patch.object(
            self.recovery, "_task_worktree", return_value=worktree
        ), patch.object(
            self.recovery, "git", side_effect=git
        ), patch.object(self.recovery, "committable_changes", return_value=[self.path]), patch.object(
            self.recovery.CodexRunner, "repair_pr_validation", side_effect=repair
        ), patch.object(self.recovery, "run_command", side_effect=lambda *_a, **_k: actions.append("verify")), patch.object(
            self.recovery, "git_authenticated_env", return_value={}
        ):
            note = self.maintain()
        self.assertEqual(actions, ["repair", "verify", "commit", "push"])
        self.assertEqual(source.read_text(encoding="utf-8"), "return 7;\n")
        self.assertIn("等待 TFS 重新验证", note)
        self.assertEqual(self.state["commit_hash"], self.fixed)
        self.assertEqual(self.detail["recovery_context"]["verified_commits"]["repo"], self.fixed)
        event_types = [call.args[1] for call in self.worker.store.add_event.call_args_list]
        self.assertIn("pr.validation_repair_pushed", event_types)
        self.assertNotIn("pr.merged", event_types)

    def test_ambiguous_or_unapproved_text_replacements_are_never_written(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source = root / "Feature.java"
        original = b"before\r\nrepeat\r\nrepeat\r\n"
        source.write_bytes(original)
        files = self.recovery._read_repair_sources(root, {source.name, "../outside.java"})
        self.assertEqual(list(files), [source.name])
        for path, old in ((source.name, "repeat"), ("outside.java", "before")):
            with self.subTest(path=path):
                edits = [{"path": source.name, "old": "before", "new": "first"},
                         {"path": path, "old": old, "new": "second"}]
                with self.assertRaises(RuntimeError):
                    self.recovery._planned_patch(root, files, {"replacements": edits})
                self.assertEqual(source.read_bytes(), original)
        self.recovery._write_patch(root, self.recovery._planned_patch(root, files, {
            "replacements": [{"path": source.name, "old": "before", "new": "a\nb"}],
        }))
        self.assertEqual(source.read_bytes(), b"a\r\nb\r\nrepeat\r\nrepeat\r\n")

    def test_sonar_edits_use_original_line_references_with_tabs_duplicates_and_crlf(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        file = root / "Feature.java"
        original = b'\xef\xbb\xbf\tif (x) {\r\n\t\tbreak;\r\n\t}\r\n\t\tbreak;\r\nend'
        file.write_bytes(original)
        sources = self.recovery._read_repair_sources(root, {file.name})
        refs = {}
        context = self.recovery._source_context(sources, "", refs=refs)
        keys = list(refs[file.name])
        self.assertIn(keys[3] + " \t\tbreak;\n", context[file.name])

        def edit(i, j, new):
            return {"path": file.name, "start": keys[i], "end": keys[j], "new": new}

        edits = [edit(0, 1, "\tif (x) {\n\t\treturn;\n"), edit(3, 3, ""), edit(4, 4, "done\n")]
        result = self.recovery._replacement_content(sources, edits, refs=refs)
        self.assertEqual(result[file.name], b"\xef\xbb\xbf\tif (x) {\r\n\t\treturn;\r\n\t}\r\ndone")
        for invalid in ([edit(1, 2, "a"), edit(2, 3, "b")], [edit(3, 2, "")],
                        [{**edit(0, 1, ""), "start": "L1-bad"}], [edit(1, 1, "x")] * 2,
                        [{**edit(1, 2, ""), "path": "outside.java"}]):
            with self.assertRaises(self.recovery.InvalidRepairPlan):
                self.recovery._replacement_content(sources, invalid, refs=refs)
        self.assertEqual(file.read_bytes(), original)
        file.write_bytes(b"external change")
        with self.assertRaisesRegex(RuntimeError, "源码已变化"):
            self.recovery._planned_patch(root, sources, {"replacements": edits}, refs=refs)
        self.assertEqual(file.read_bytes(), b"external change")

    def test_sonar_edits_cannot_replace_lines_hidden_by_excerpt(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        file = root / "Big.java"
        file.write_text("long line\n" * 6000, encoding="utf8")
        sources = self.recovery._read_repair_sources(root, {file.name})
        refs = {}
        context = self.recovery._source_context(sources, "Big.java:3000 java:S135", refs=refs)
        self.assertIn("L3000-", context[file.name])
        self.assertNotIn("L2000-", context[file.name])
        keys = list(refs[file.name])
        with self.assertRaisesRegex(self.recovery.InvalidRepairPlan, "省略区"):
            self.recovery._replacement_content(sources, [
                {"path": file.name, "start": keys[0], "end": keys[-1], "new": "replace"},
            ], refs=refs)

    def test_sonar_one_pr_in_multi_repo_project_uses_original_build_directory(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "repo"
        (root / "src").mkdir(parents=True)
        source = root / self.path
        source.write_bytes(b"\tbreak;\n\tbreak;\n")
        self.tfs.failed_pull_request_build_log.return_value = ["[ERROR] QUALITY GATE STATUS: FAILED"]
        self.detail["policy_snapshot"]["repository_paths"] = ["repo", "other"]
        self.enterContext(patch.object(self.recovery, "_sonar_details", return_value="Feature.java:2 java:S135"))
        self.enterContext(patch.object(self.recovery, "_checked_worktree", return_value=root))
        self.enterContext(patch.object(self.recovery, "committable_changes", return_value=[self.path]))

        def git(_root, *args, **kwargs):
            if args == ("rev-parse", "HEAD"):
                return self.original
            if args == ("branch", "--show-current"):
                return self.branch
            if args[-2:] == ("--cached", "--name-only"):
                return self.path
            return ""

        def propose(**kwargs):
            self.assertTrue(kwargs["line_edits"])
            key = kwargs["sources"][self.path].splitlines()[1].split()[0]
            return {"fixed": True, "replacements": [
                {"path": self.path, "start": key, "end": key, "new": "\treturn;"}]}

        self.enterContext(patch.object(self.recovery, "git", side_effect=git))
        self.enterContext(patch.object(self.recovery.CodexRunner, "repair_pr_validation", side_effect=propose))
        build = self.enterContext(patch.object(self.recovery, "run_command", side_effect=RuntimeError("构建中止")))
        for paths, command, cwd in ((["repo", "other"], "verify", root.parent),
                                    (["repo"], "verify", root), (["repo", "other"], "", root)):
            (root / "pom.xml").touch()
            self.detail["policy_snapshot"].update(repository_paths=paths, verification_command=command)
            self.state.pop("pr_validation", None)
            self.assertIn("构建中止", self.maintain())
            self.assertEqual(build.call_args.args, (command or "mvn --batch-mode test", cwd))
            self.assertEqual(source.read_bytes(), b"\tbreak;\n\tbreak;\n")

    def test_invalid_sonar_plan_pauses_generation_but_resumes_on_new_build(self) -> None:
        self.tfs.failed_pull_request_build_log.return_value = ["[ERROR] QUALITY GATE STATUS: FAILED"]
        self.enterContext(patch.object(self.recovery, "_sonar_details", return_value="Feature.java:1 java:S3776"))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (root / "src").mkdir()
        (root / self.path).write_bytes(b"return;\n")
        self.enterContext(patch.object(self.recovery, "_checked_worktree", return_value=root))
        propose = self.enterContext(patch.object(self.recovery.CodexRunner, "repair_pr_validation",
                                                 return_value={"fixed": False, "summary": "未能定位"}))
        for attempt in range(3):
            self.state.setdefault("pr_validation", {})["retry_at"] = ""
            self.maintain()
        repair = self.state["pr_validation"]
        self.assertEqual(repair["phase"], "needs_review")
        self.assertIn("未能定位", propose.call_args.kwargs["diagnostics"])
        self.assertIn("暂停生成补丁", self.maintain())
        self.assertEqual(propose.call_count, 3)
        self.policy["context"]["buildId"] += 1
        self.assertIn("继续重试", self.maintain())
        self.assertEqual(propose.call_count, 4)
        self.assertEqual(repair["rejected_plans"], 1)
        self.assertNotIn("未能定位", propose.call_args.kwargs["diagnostics"])

    def test_resolved_build_highlights_only_blocking_unresolved_comments(self) -> None:
        from app.services import task_workbench

        self.detail.update(status="waiting_merge")
        self.policy["status"] = "approved"
        comments = {"status": "rejected", "configuration": {"isBlocking": True, "isEnabled": True,
                    "type": {"id": "c6a1889d-b943-4856-b76f-9e46bb6b0df2"}}}
        self.tfs.pull_request_policies.return_value = [self.policy, comments]
        self.assertIn("未解决的讨论", self.maintain())
        task_workbench.display_state(self.detail, True, None)
        self.assertEqual(self.detail["status_label"], "PR 讨论待解决")
        self.tfs.failed_pull_request_build_log.assert_not_called()
        comments["configuration"]["isBlocking"] = False
        self.assertEqual(self.maintain(), "")
        self.assertEqual(self.state["pr_validation"]["check_status"], "passed")

    def test_transient_build_and_pending_push_do_not_consume_sonar_plan_budget(self) -> None:
        from app.services.command_logs import CommandFailure

        repair = {"build_id": 21, "kind": "sonar", "sonar_attempts": 6, "rejected_plans": 2}
        fail = self.recovery._sonar_failure
        fail(self.worker, self.detail, self.state, repair, CommandFailure("构建服务不可用", "Read timed out"))
        self.assertEqual((repair["phase"], repair["rejected_plans"]), ("retry", 2))
        repair["pending_commit"] = self.fixed
        fail(self.worker, self.detail, self.state, repair, RuntimeError("等待远端确认"))
        self.assertEqual((repair["phase"], repair["rejected_plans"]), ("pending_push", 2))
        repair.pop("pending_commit")
        fail(self.worker, self.detail, self.state, repair, CommandFailure("构建失败", "cannot find symbol"))
        self.assertEqual((repair["phase"], repair["rejected_plans"]), ("needs_review", 3))

    def test_transient_failure_is_requeued_once_for_this_source(self) -> None:
        self.tfs.failed_pull_request_build_log.return_value = ["[ERROR] Read timed out"]
        self.assertIn("已重新排队", self.maintain())
        self.assertIn("已重新排队", self.maintain())
        self.policy["context"]["buildId"] += 1
        self.assertIn("继续监控", self.maintain())
        self.tfs.requeue_pull_request_policy.assert_called_once_with(self.pr, "evaluation-id")

    def test_sonar_compute_failure_requeues_the_current_check_once(self) -> None:
        self.tfs.failed_pull_request_build_log.return_value = [
            "[ERROR] sonar-maven-plugin: CE Task finished abnormally with status: FAILED",
        ]
        with patch.object(self.recovery, "_repair_source") as edit:
            self.assertIn("后台计算异常，已重新排队", self.maintain(automatic_review=False))
            self.assertEqual(self.state["pr_validation"]["kind"], "sonar_ce")
            self.assertEqual(self.state["pr_validation"]["check_status"], "checking")
            self.policy["context"]["buildId"] = 22
            self.assertIn("已重复失败", self.maintain(automatic_review=False))
            self.assertEqual(self.state["pr_validation"]["check_status"], "failed")
            edit.assert_not_called()
        self.tfs.requeue_pull_request_policy.assert_called_once()
        self.tfs.approve_pull_request.assert_not_called()

    def test_existing_unknown_failure_is_reclassified_without_a_third_build(self) -> None:
        diagnostic = "[ERROR] sonar-maven-plugin: CE Task finished abnormally with status: FAILED"
        self.state["pr_validation"] = {"build_id": 21, "kind": "unknown", "phase": "blocked", "message": "原状态"}
        self.detail["events"] = [{
            "event_type": "pr.validation_failed",
            "metadata": json.dumps({"pr_id": self.pr["id"], "build_id": 20, "diagnostics": diagnostic}),
        }]
        self.tfs.failed_pull_request_build_log.return_value = [diagnostic]
        self.assertIn("同一合并预检", self.maintain(automatic_review=False))
        self.assertEqual([call.args[1] for call in self.tfs.failed_pull_request_build_log.call_args_list], [21, 20])
        self.tfs.requeue_pull_request_policy.assert_not_called()

    def test_source_failure_can_be_repaired_under_product_review(self) -> None:
        self.tfs.failed_pull_request_build_log.return_value = ["[ERROR] COMPILATION ERROR: cannot find symbol"]
        with patch.object(self.recovery, "_repair_source") as repair:
            self.maintain(automatic_review=False)
            self.assertEqual(repair.call_args.args[3], self.state)
        self.tfs.approve_pull_request.assert_not_called()

    def test_validation_progress_replaces_stale_failure_in_task_detail(self) -> None:
        from app.services import task_workbench

        self.state.update(status="waiting_merge", pr_validation={"kind": "sonar_ce", "check_status": "failed"})
        self.detail.update(status="waiting_merge", delivery_mode="product_manual_review")
        task_workbench.display_state(self.detail, True, None)
        self.assertEqual(self.detail["status_label"], "Sonar 扫描执行异常")
        self.assertEqual(task_workbench.handoff(self.detail, {"role": "admin", "id": 1})["actor"], "Sonar 扫描服务")
        compact = {**self.detail, "repository_states": json.dumps([self.state])}
        task_workbench.display_state(compact, True, None)
        self.assertEqual(compact["status_label"], "Sonar 扫描执行异常")
        self.policy["status"] = "running"
        self.maintain(automatic_review=False)
        task_workbench.display_state(self.detail, True, None)
        self.assertEqual(self.detail["status_label"], "PR 检查中")
        self.policy["status"] = "approved"
        self.maintain(automatic_review=False)
        task_workbench.display_state(self.detail, True, None)
        self.assertEqual(self.detail["status_label"], "等待 PR 合并")

    def test_reset_vote_is_reapplied_on_the_verified_source(self) -> None:
        self.pr["reviewer_approved"] = False
        self.maintain()
        self.maintain()
        self.tfs.approve_pull_request.assert_called_once_with("main-repo", 12, expected_source=self.original)
        self.tfs.pull_request_policies.assert_not_called()

    def test_configured_merge_gate_waits_for_current_official_build_before_approval(self) -> None:
        self.detail["policy_snapshot"]["quality_profile"] = {"java_code_checks": [
            {"repository": "repo", "target_branch": "dev", "mode": "enforce", "required_merge_builds": [17]},
        ]}
        self.pr.update(reviewer_approved=False, auto_complete_enabled=False)
        self.policy["status"] = "approved"
        self.policy["context"]["lastMergeCommitId"] = "f" * 40
        self.assertIn("等待当前源提交和合并预览", self.maintain())
        self.tfs.successful_pull_request_build.assert_not_called()
        self.tfs.approve_pull_request.assert_not_called()

        self.policy["context"]["lastMergeCommitId"] = self.preview
        self.tfs.successful_pull_request_build.return_value = False
        self.assertIn("等待当前源提交和合并预览", self.maintain())
        self.tfs.approve_pull_request.assert_not_called()

        self.tfs.successful_pull_request_build.return_value = True
        self.maintain()
        self.assertEqual(self.state["java_merge_check"]["status"], "passed")
        self.tfs.approve_pull_request.assert_called_once_with(
            "main-repo", 12, expected_source=self.original, expected_merge=self.preview,
        )

    def test_tianfu_permission_wait_does_not_stop_the_other_pr(self) -> None:
        from app.orchestrator import Worker
        from app.services.tfs import TfsReviewPermissionError

        source = self.original
        blocked = {**self.state, "name": "library", "repository_path": "library", "status": "waiting_merge"}
        eligible = {**self.state, "name": "frontend", "repository_path": "frontend", "pr_id": 13, "status": "waiting_merge"}
        self.detail.update(status="waiting_merge", delivery_mode="sichuan_auto_review",
                           repository_states=[blocked, eligible],
                           recovery_context={"verified_commits": {"library": source, "frontend": source}})
        self.detail["policy_snapshot"].update(project_key="tianfu-section", tfs_collection_url="https://tfs.test/DefaultCollection")
        store = self.worker.store
        store.detail.return_value = self.detail
        runner = Worker(store)
        self.tfs.get_pull_request.side_effect = lambda _path, pr_id: {
            **self.pr, "id": pr_id, "reviewer_approved": False, "auto_complete_enabled": False,
        }
        self.tfs.approve_pull_request.side_effect = [TfsReviewPermissionError("需要公共库审核组"), True]
        with patch("app.orchestrator.TfsClient", return_value=self.tfs), patch.object(runner, "_check_cancelled"), patch.object(
            runner, "_schedule_next_poll"
        ):
            runner.poll_merge("job")
        self.assertEqual([call.args[1] for call in self.tfs.approve_pull_request.call_args_list], [12, 13])
        self.assertEqual(blocked["pr_validation"]["review_permission_error"], "需要公共库审核组")
        self.assertEqual(blocked["pr_validation"]["review_permission_source"], source)
        self.assertNotIn("review_permission_error", eligible["pr_validation"])
        store.queue_tianfu_review_notice.assert_called_once_with("job")

    def test_changed_remote_source_stays_read_only(self) -> None:
        self.pr["source_commit"] = "d" * 40
        self.assertIn("核对", self.maintain())
        self.tfs.pull_request_policies.assert_not_called()
        self.tfs.approve_pull_request.assert_not_called()

    def test_interrupted_push_is_reconciled_only_when_tfs_confirms_the_commit(self) -> None:
        self.state["pr_validation"] = {"pending_commit": self.fixed, "build_id": 21}
        self.assertFalse(self.recovery.reconcile_pushed_repair(
            self.worker, self.detail, [self.state], self.state, self.original,
        ))
        self.assertTrue(self.recovery.reconcile_pushed_repair(
            self.worker, self.detail, [self.state], self.state, self.fixed,
        ))
        self.assertEqual(self.state["commit_hash"], self.fixed)
        self.assertEqual(self.state["pr_validation"]["phase"], "pushed")

    def test_sonar_failure_uses_findings_for_this_pr(self) -> None:
        with patch.object(self.recovery, "_sonar_details", return_value="src/Feature.java:12 java:S1192") as details:
            kind, evidence = self.recovery._diagnose(self.pr, ["[ERROR] QUALITY GATE STATUS: FAILED"])
        self.assertEqual(kind, "sonar")
        self.assertIn("java:S1192", evidence)
        self.assertEqual(details.call_args.args[0], 12)

    def test_sonar_failure_resumes_after_two_repairs_and_only_after_its_retry_time(self) -> None:
        from datetime import UTC, datetime, timedelta

        self.tfs.failed_pull_request_build_log.return_value = ["[ERROR] QUALITY GATE STATUS: FAILED"]
        retry = {"build_id": 21, "kind": "sonar", "phase": "retry", "attempts": 2, "sonar_attempts": 2,
                 "retry_at": (datetime.now(UTC) + timedelta(minutes=1)).isoformat(),
                 "message": "第 2 次修复等待重试"}
        self.state["pr_validation"] = retry
        with patch.object(self.recovery, "_sonar_details", return_value="src/Feature.java:1 java:S120"), \
             patch.object(self.recovery, "_repair_source", side_effect=RuntimeError("本地编译失败")) as repair:
            self.assertIn("等待重试", self.maintain())
            repair.assert_not_called()
            retry["retry_at"] = "2020-01-01T00:00:00+00:00"
            self.assertIn("继续重试", self.maintain())
            repair.assert_called_once()
        self.assertEqual(retry["phase"], "retry")

    def test_java_package_move_tracks_only_the_verified_source_and_can_be_restored(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = "src/main/java/Legacy/Feature.java"
        destination = "src/main/java/auth/interceptor/Feature.java"
        source = root / path
        source.parent.mkdir(parents=True)
        source.write_bytes(b"package Legacy;\nclass Feature {}\n")
        files = self.recovery._read_repair_sources(root, {path})
        replacements = [{"path": path, "old": "package Legacy;", "new": "package auth.interceptor;"}]
        plan = self.recovery._planned_patch(root, files, {
            "replacements": replacements, "renames": [{"from": path, "to": destination}],
        })
        self.recovery._write_patch(root, plan)
        self.assertFalse(source.exists())
        self.assertEqual((root / destination).read_bytes(), b"package auth.interceptor;\nclass Feature {}\n")
        self.recovery._write_patch(root, plan, restore=True)
        self.assertEqual(source.read_bytes(), b"package Legacy;\nclass Feature {}\n")
        self.assertFalse((root / destination).exists())
        with self.assertRaises(RuntimeError):
            self.recovery._planned_patch(root, files, {
                "replacements": replacements, "renames": [{"from": path, "to": "../outside/Feature.java"}],
            })

    def test_sonar_log_cannot_direct_requests_to_another_host(self) -> None:
        with patch.object(self.recovery.httpx, "Client") as http:
            result = self.recovery._sonar_details(12, "http://example.test/dashboard?id=repo&pullRequest=12")
        self.assertEqual(result, "")
        http.assert_not_called()
