from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx


class TfsPullRequestTests(unittest.TestCase):
    collection = "/DefaultCollection/DCS/_apis/git/repositories/repo-id/pullRequests"
    pr_path = f"{collection}/123"
    reviewer_path = f"{pr_path}/reviewers/reviewer-id"
    active = {"pullRequestId": 123, "status": "active", "createdBy": {"id": "creator-id"}}
    completed = {"pullRequestId": 123, "status": "completed"}
    not_editable = (400, {"message": "TF401181: PR state does not allow editing."})

    def setUp(self) -> None:
        from app.services import tfs

        self.tfs_module = tfs
        self.tfs = tfs.TfsClient("https://tfs.test/DefaultCollection", pat="author-pat")
        self.repo = tfs.RepositoryInfo("DCS", "repo", "repo-id", "project-id")
        self.enterContext(patch.object(self.tfs, "repository_info", return_value=self.repo))
        self.link = self.enterContext(patch.object(self.tfs, "_ensure_work_item_link", return_value=True))
        self.client = self.enterContext(patch.object(self.tfs, "_client"))
        self.enterContext(patch(
            "app.services.tfs.settings",
            SimpleNamespace(tfs_reviewer_id="reviewer-id", tfs_reviewer_pat="reviewer-pat"),
        ))

    def respond(self, *responses) -> None:
        self.requests = []
        replies = iter(responses)

        def send(request):
            self.requests.append(request)
            status, payload = next(replies)
            return httpx.Response(status, json=payload)

        self.client.side_effect = lambda _pat: httpx.Client(transport=httpx.MockTransport(send))

    def assert_requests(self, *expected) -> None:
        self.assertEqual([(r.method, r.url.path) for r in self.requests], list(expected))

    def test_auto_review_links_and_votes_before_auto_complete(self) -> None:
        self.respond((200, {"value": []}), (201, self.active), (200, self.active), (200, {"vote": 10}),
                     (200, self.completed))
        pr = self.tfs.create_pull_request("repo", "feature/123", "dev", "Title", 123, "Description",
                                          auto_complete=False)
        self.assertFalse(pr["AutoCompleteEnabled"])
        self.link.assert_called_once_with(self.repo, 123, 123)
        self.assertTrue(self.tfs.approve_pull_request("repo", 123))
        self.assert_requests(
            ("GET", self.collection), ("POST", self.collection), ("GET", self.pr_path),
            ("PUT", self.reviewer_path), ("PATCH", self.pr_path),
        )
        self.assertEqual(json.loads(self.requests[3].content), {"vote": 10})
        self.assertEqual(self.client.call_args_list[3].args, ("reviewer-pat",))
        self.assertEqual(json.loads(self.requests[4].content), {
            "autoCompleteSetBy": {"id": "creator-id"},
            "completionOptions": {"deleteSourceBranch": True},
        })

    def configure_chongqing(self):
        tfs = self.tfs_module
        self.tfs.base_url = "http://dev.tellhowsoft.com/DefaultCollection"
        self.tfs.review_project = tfs.CHONGQING_REVIEW_PROJECT
        self.repo.name = "dcsd-direct-ui-chongqing"
        tfs.settings.tfs_chongqing_reviewer_id = "cq-id"
        tfs.settings.tfs_chongqing_reviewer_pat = "cq-pat"
        return {**self.active, "targetRefName": "refs/heads/dev", "lastMergeSourceCommit": {"commitId": "a" * 40}}

    def test_chongqing_uses_own_identity_and_author_auto_complete(self):
        pr = self.configure_chongqing()
        self.respond((200, pr), (200, {"authenticatedUser": {"id": "cq-id"}}), (200, pr),
                     (200, {"id": "cq-id", "vote": 10}), (200, pr), (200, self.completed))
        self.assertTrue(self.tfs.approve_pull_request("repo", 123, expected_source="a" * 40))
        self.assertEqual([call.args[0] for call in self.client.call_args_list], [None, "cq-pat", "cq-pat", "cq-pat", None, None])
        self.assertEqual(self.requests[3].url.path, self.pr_path + "/reviewers/cq-id")
        self.assertEqual(self.requests[-1].method, "PATCH")
        self.tfs.review_project = "sichuan-dispatch-network-command"
        self.assertEqual(self.tfs._review_credentials(), ("reviewer-id", "reviewer-pat"))

    def test_chongqing_scope_and_identity_must_match_before_vote(self):
        pr = self.configure_chongqing()
        for repo, branch in [("dcsd-direct-ui-sichuan", "dev"), ("dcsd-springboot-starter", "sichuan"),
                             ("dcsd-notice-srv-chongqing", "other")]:
            self.repo.name = repo
            self.respond((200, {**pr, "targetRefName": "refs/heads/" + branch}))
            with self.assertRaisesRegex(self.tfs_module.TfsError, "仓库及目标分支"):
                self.tfs.approve_pull_request("repo", 123, expected_source="a" * 40)
            self.assert_requests(("GET", self.pr_path))
        self.repo.name = "dcsd-notice-srv-chongqing"
        self.respond((200, pr), (200, {"authenticatedUser": {"id": "other"}}))
        with self.assertRaisesRegex(self.tfs_module.TfsError, "实际身份"):
            self.tfs.approve_pull_request("repo", 123, expected_source="a" * 40)
        self.tfs_module.settings.tfs_chongqing_reviewer_pat = ""
        self.respond((200, pr))
        with self.assertRaisesRegex(self.tfs_module.TfsError, "独立审核账号"):
            self.tfs.approve_pull_request("repo", 123, expected_source="a" * 40)
        self.assert_requests(("GET", self.pr_path))

    def test_default_creation_still_enables_auto_complete(self) -> None:
        enabled = {
            **self.active, "autoCompleteSetBy": {"id": "creator-id"},
            "completionOptions": {"deleteSourceBranch": True},
        }
        self.respond((200, {"value": []}), (201, self.active), (200, enabled))
        pr = self.tfs.create_pull_request("repo", "feature/123", "dev", "Title", 123, "Description")
        self.assertTrue(pr["AutoCompleteEnabled"])
        self.assertTrue(pr["DeleteSourceBranch"])
        self.assert_requests(("GET", self.collection), ("POST", self.collection), ("PATCH", self.pr_path))

    def test_already_merged_pr_needs_no_vote(self) -> None:
        self.respond((200, self.completed))
        self.assertFalse(self.tfs.approve_pull_request("repo", 123))
        self.assert_requests(("GET", self.pr_path))

    def test_existing_vote_restores_auto_complete_without_recasting(self) -> None:
        source = "a" * 40
        approved = {**self.active, "reviewers": [{"id": "reviewer-id", "vote": 10}],
                    "lastMergeSourceCommit": {"commitId": source}}
        enabled = {**approved, "autoCompleteSetBy": {"id": "creator-id"}}
        self.respond((200, approved), (200, enabled))
        self.assertTrue(self.tfs.approve_pull_request("repo", 123, expected_source=source))
        self.assert_requests(("GET", self.pr_path), ("PATCH", self.pr_path))

    def test_approval_stops_if_the_reviewed_source_has_changed(self) -> None:
        self.respond((200, {**self.active, "lastMergeSourceCommit": {"commitId": "b" * 40}}))
        with self.assertRaisesRegex(self.tfs_module.TfsError, "源提交已变化"):
            self.tfs.approve_pull_request("repo", 123, expected_source="a" * 40)
        self.assert_requests(("GET", self.pr_path))

    def test_tianfu_approval_uses_only_its_verified_reviewer_and_checked_source(self) -> None:
        tfs = self.tfs_module
        self.tfs.base_url = "http://dev.tellhowsoft.com/DefaultCollection"
        self.tfs.review_project = tfs.TIANFU_REVIEW_PROJECT
        self.repo.project = "DCOMS"
        self.repo.name = "th-oms-po-limit-vue"
        tfs.settings.tfs_tianfu_reviewer_id = "tianfu-id"
        tfs.settings.tfs_tianfu_reviewer_pat = "tianfu-pat"
        source = "a" * 40
        merge = "b" * 40
        reviewed = {**self.active, "lastMergeSourceCommit": {"commitId": source},
                    "lastMergeCommit": {"commitId": merge},
                    "reviewers": [{"id": "reviewer-id", "vote": 10}]}
        self.respond((200, reviewed), (200, {"authenticatedUser": {"id": "tianfu-id"}}),
                     (200, reviewed), (200, {"vote": 10}), (200, reviewed), (200, self.completed))
        self.assertTrue(self.tfs.approve_pull_request(self.repo.name, 123, expected_source=source, expected_merge=merge))
        calls = [(item.method, item.url.path) for item in self.requests]
        self.assertEqual([method for method, _ in calls], ["GET", "GET", "GET", "PUT", "GET", "PATCH"])
        self.assertTrue(calls[3][1].endswith("/reviewers/tianfu-id"))
        self.assertEqual([call.args for call in self.client.call_args_list],
                         [(None,), ("tianfu-pat",), (None,), ("tianfu-pat",), (None,), (None,)])

    def test_tianfu_reviewer_cannot_vote_with_the_default_pat_or_outside_registered_repositories(self) -> None:
        tfs = self.tfs_module
        self.tfs.base_url = "http://dev.tellhowsoft.com/DefaultCollection"
        self.tfs.review_project = tfs.TIANFU_REVIEW_PROJECT
        source = "a" * 40
        reviewed = {**self.active, "lastMergeSourceCommit": {"commitId": source}}
        self.respond((200, reviewed))
        with self.assertRaisesRegex(tfs.TfsError, "登记的 DCOMS 仓库"):
            self.tfs.approve_pull_request(self.repo.name, 123, expected_source=source)
        self.repo.project = "DCOMS"
        self.repo.name = "th-oms-po-limit"
        tfs.settings.tfs_tianfu_reviewer_pat = ""
        tfs.settings.tfs_tianfu_reviewer_id = ""
        self.respond((200, reviewed))
        with self.assertRaisesRegex(tfs.TfsError, "独立审核账号"):
            self.tfs.approve_pull_request(self.repo.name, 123, expected_source=source)
        self.assertEqual([item.method for item in self.requests], ["GET"])

    def test_tianfu_missing_required_group_does_not_cast_a_vote(self) -> None:
        tfs = self.tfs_module
        self.tfs.base_url = "http://dev.tellhowsoft.com/DefaultCollection"
        self.tfs.review_project = tfs.TIANFU_REVIEW_PROJECT
        self.repo.project = "DCOMS"
        self.repo.name = "th-oms-tile-starter"
        tfs.settings.tfs_tianfu_reviewer_id = "tianfu-id"
        tfs.settings.tfs_tianfu_reviewer_pat = "tianfu-pat"
        source = "a" * 40
        reviewed = {**self.active, "lastMergeSourceCommit": {"commitId": source}, "reviewers": [
            {"id": "required-group", "isRequired": True, "vote": 0, "displayName": "公共库审核组"},
        ]}
        directory = {"value": [
            {"id": "tianfu-id", "descriptor": "person"},
            {"id": "required-group", "descriptor": "group", "members": ["another-person"]},
        ]}
        self.respond((200, reviewed), (200, {"authenticatedUser": {"id": "tianfu-id"}}),
                     (200, reviewed), (200, directory))
        with self.assertRaisesRegex(tfs.TfsReviewPermissionError, "公共库审核组"):
            self.tfs.approve_pull_request(self.repo.name, 123, expected_source=source)
        self.assertEqual([item.method for item in self.requests], ["GET"] * 4)

        directory["value"][1]["members"].append("person")
        self.respond((200, reviewed), (200, {"authenticatedUser": {"id": "tianfu-id"}}),
                     (200, reviewed), (200, directory), (200, reviewed), (200, {"vote": 10}),
                     (200, reviewed), (200, self.completed))
        self.assertTrue(self.tfs.approve_pull_request(self.repo.name, 123, expected_source=source))
        self.assertEqual([item.method for item in self.requests],
                         ["GET", "GET", "GET", "GET", "GET", "PUT", "GET", "PATCH"])

    def test_tianfu_vote_denial_is_distinct_from_an_author_read_denial(self) -> None:
        tfs = self.tfs_module
        self.tfs.base_url = "http://dev.tellhowsoft.com/DefaultCollection"
        self.tfs.review_project = tfs.TIANFU_REVIEW_PROJECT
        self.repo.project = "DCOMS"
        self.repo.name = "th-oms-po-limit-vue"
        tfs.settings.tfs_tianfu_reviewer_id = "tianfu-id"
        tfs.settings.tfs_tianfu_reviewer_pat = "tianfu-pat"
        source = "a" * 40
        denied = (403, {"message": "access denied"})
        self.respond(denied)
        with self.assertRaises(tfs.TfsPermissionError):
            self.tfs.approve_pull_request(self.repo.name, 123, expected_source=source)
        reviewed = {**self.active, "lastMergeSourceCommit": {"commitId": source}}
        self.respond((200, reviewed), (200, {"authenticatedUser": {"id": "tianfu-id"}}), (200, reviewed), denied)
        with self.assertRaises(tfs.TfsReviewPermissionError):
            self.tfs.approve_pull_request(self.repo.name, 123, expected_source=source)
        self.assertEqual([item.method for item in self.requests], ["GET", "GET", "GET", "PUT"])

    def test_tianfu_formal_sonar_requirement_applies_only_to_the_configured_branch(self) -> None:
        from app.services import tfs_merge_checks

        project = {"quality_profile": {"tfs_merge_builds": [
            {"repository": "th-oms-po-limit", "target_branch": "dev", "definition_ids": [10348]},
        ]}}
        self.assertEqual(tfs_merge_checks.required_build_definitions(
            project, {"name": "th-oms-po-limit", "base_branch": "dev"},
        ), (10348,))
        self.assertEqual(tfs_merge_checks.required_build_definitions(
            project, {"name": "th-oms-po-limit", "base_branch": "dev-limit"},
        ), ())

    def test_validation_diagnostics_require_the_exact_pr_merge_preview(self) -> None:
        build = {"status": "completed", "result": "failed", "sourceBranch": "refs/pull/123/merge",
                 "sourceVersion": "b" * 40, "definition": {"id": 17}}
        pr = {"project": "DCS", "id": 123, "merge_commit": "a" * 40}
        self.respond((200, build))
        self.assertIsNone(self.tfs.failed_pull_request_build_log(pr, 21, 17))
        self.assertEqual(len(self.requests), 1)

        build["sourceVersion"] = pr["merge_commit"]
        timeline = {"records": [{"type": "Job", "result": "failed", "log": {"id": 8}},
                                {"type": "Task", "result": "failed", "name": "Maven", "log": {"id": 9}}]}
        self.respond((200, build), (200, timeline), (200, {"value": ["[ERROR] COMPILATION ERROR"]}))
        self.assertEqual(self.tfs.failed_pull_request_build_log(pr, 21, 17),
                         ["构建步骤 Maven", "[ERROR] COMPILATION ERROR"])
        self.assertTrue(self.requests[2].url.path.endswith("/builds/21/logs/9"))

    def test_vote_conflict_only_recovers_a_confirmed_merge(self) -> None:
        for status in ("completed", "abandoned", "active"):
            with self.subTest(status=status):
                self.respond((200, self.active), self.not_editable, (200, {**self.active, "status": status}))
                if status == "completed":
                    self.assertFalse(self.tfs.approve_pull_request("repo", 123))
                else:
                    with self.assertRaisesRegex(self.tfs_module.TfsPullRequestNotEditableError, "TF401181"):
                        self.tfs.approve_pull_request("repo", 123)
                self.assert_requests(("GET", self.pr_path), ("PUT", self.reviewer_path), ("GET", self.pr_path))

    def test_merge_after_vote_preserves_successful_vote(self) -> None:
        self.respond((200, self.active), (200, {"vote": 10}), self.not_editable, (200, self.completed))
        self.assertTrue(self.tfs.approve_pull_request("repo", 123))
        self.assert_requests(
            ("GET", self.pr_path), ("PUT", self.reviewer_path), ("PATCH", self.pr_path), ("GET", self.pr_path),
        )

    def test_after_voting_auto_complete_revalidates_the_merge_preview(self) -> None:
        source, preview = "a" * 40, "b" * 40
        reviewed = {**self.active, "lastMergeSourceCommit": {"commitId": source},
                    "lastMergeCommit": {"commitId": preview}}
        changed = {**reviewed, "lastMergeCommit": {"commitId": "c" * 40}}
        self.respond((200, reviewed), (200, {"vote": 10}), (200, changed))
        with self.assertRaisesRegex(self.tfs_module.TfsError, "合并预览已变化"):
            self.tfs.approve_pull_request("repo", 123, expected_source=source, expected_merge=preview)
        self.assert_requests(("GET", self.pr_path), ("PUT", self.reviewer_path), ("GET", self.pr_path))

    def test_successful_build_must_match_the_pr_ref_commit_and_definition(self) -> None:
        preview = "a" * 40
        pr = {"id": 123, "project": "DCS", "merge_commit": preview}
        build = {"status": "completed", "result": "succeeded", "sourceBranch": "refs/pull/123/merge",
                 "sourceVersion": preview, "definition": {"id": 17}}
        for changes in (
            {"sourceBranch": "refs/heads/dev"}, {"sourceVersion": "b" * 40}, {"definition": {"id": 18}},
            {"result": "partiallySucceeded"}, {},
        ):
            with self.subTest(changes=changes):
                self.respond((200, {**build, **changes}))
                self.assertEqual(self.tfs.successful_pull_request_build(pr, 21, 17), not changes)

    def test_unconfirmed_vote_or_permission_failure_never_enables_auto_complete(self) -> None:
        for response, error in (((200, {"vote": 0}), "未确认"), ((403, {"message": "Forbidden"}), "403")):
            with self.subTest(response=response):
                self.respond((200, self.active), response)
                with self.assertRaisesRegex(self.tfs_module.TfsError, error):
                    self.tfs.approve_pull_request("repo", 123)
                self.assert_requests(("GET", self.pr_path), ("PUT", self.reviewer_path))
