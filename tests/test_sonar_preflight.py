import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class SonarPreflightTests(unittest.TestCase):
    def setUp(self):
        from app.services import sonar_preflight, sonar_learning
        self.scanner = sonar_preflight
        self.learning = sonar_learning

    def test_pinned_rules_and_historical_patterns_are_aligned(self):
        profile = (self.scanner.TOOLS / "sonar-java.tsv").read_text(encoding="utf-8").splitlines()
        keys = {line.split("\t")[0] for line in profile}
        self.assertEqual(len(keys), 356)
        self.assertTrue(set(self.learning.RULE_HINTS).issubset(keys))
        self.assertIn("java:S1192\tthreshold\t3", profile)
        self.assertIn("java:S3776\tThreshold\t15", profile)
        self.assertIn("java:S107\tmax\t7\tconstructorMax\t7", profile)

    def test_refuse_corrupt_tool_and_never_execute_it(self):
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.object(self.scanner.httpx, "get", return_value=Mock(content=b"bad jar")), \
             self.assertRaisesRegex(RuntimeError, "校验失败"):
            self.scanner._artifact(cache, *self.scanner._JARS[0])
        self.assertEqual(list(cache.iterdir()), [])

    def test_receipt_requires_all_files_and_separates_gate_and_review_findings(self):
        def enc(value):
            return base64.b64encode(value.encode()).decode()

        trees = {"baseline": {}, "candidate": {"Job.java": b"class Job {}"}}
        kinds = ["BUG", "VULNERABILITY", "CODE_SMELL", "SECURITY_HOTSPOT"]
        lines = [f"issue\tcandidate\tjava:S1192\t{kind}\t2\t{enc('Job.java')}\t{enc('private literal')}\t5,7"
                 for kind in kinds]
        keys = {"java:S1192", "java:S99999"}
        required = {"java:S1192"}
        for incomplete in ("", "done\tcandidate\t2", "missing\tjava:S1192\ndone\tcandidate\t1"):
            with self.assertRaises(RuntimeError):
                self.scanner._results(incomplete, trees, keys, required)
        receipt = "\n".join(lines + ["missing\tjava:S99999", "done\tcandidate\t1"])
        _, current, meta = self.scanner._results(receipt, trees, keys, required)
        self.assertEqual([f["severity"] for f in current], ["error", "error", "error", "warning"])
        self.assertEqual(meta["unsupported_rules"], ["java:S99999"])
        self.assertNotIn("private literal", str(current))
        self.assertEqual(current[0]["_related"], (5, 7))

    def test_changed_secondary_location_and_duplicate_occurrence_are_not_hidden(self):
        from app.services.java_code_checks import _introduced

        i = {"tool": "SonarJava", "rule": "java:S3776", "message": "complex", "line": 1, "path": "A.java"}
        before = {"A.java": b"method\nif(a)\n"}
        after = {"A.java": b"other\nmethod\nif(b)\n"}
        old, moved = {**i, "_related": (2,)}, {**i, "line": 2, "_related": (3,)}
        self.assertEqual(_introduced([moved], [old], before, after), [{**i, "line": 2}])
        self.assertEqual(_introduced([i, i], [i], before, before), [i])
        old = {**i, "rule": "java:S1192", "_occurrences": 4, "_related": (2, 3, 4)}
        self.assertFalse(_introduced([{**old, "_occurrences": 3, "_related": (2, 3)}], [old], before, before))
        self.assertEqual(len(_introduced([{**old, "_occurrences": 5}], [old], before, before)), 1)

    def test_offline_dependency_fallback_keeps_source_analysis(self):
        with patch.object(self.scanner.shutil, "which", return_value="mvn"), \
             patch.object(self.scanner, "_classpath", side_effect=RuntimeError("offline")) as resolve:
            read = Mock(return_value=b"<project/>")
            result = self.scanner.libraries({"base_commit": "base", "worktree_path": "."},
                                            {"mod/src/main/java/Job.java": b""}, read)
        self.assertEqual(result, ([], "source"))
        self.assertEqual(resolve.call_args.args[1], "mod")
        self.assertEqual([c.args[1:] for c in read.call_args_list], [("base", "mod/pom.xml"), ("base", "pom.xml")])

    def test_learning_deduplicates_retries_and_uses_only_matched_merges(self):
        events = []

        def add(event="pr.sonar_repair", project=1, pr_id=4, **metadata):
            events.append(dict(event_type=event, project_id=project, request_id="x",
                               metadata=json.dumps(dict(pr_id=pr_id, build_id=7, **metadata))))

        add("pr.validation_failed", kind="sonar_ce", rules=["java:S100"])
        add("pr.validation_failed", kind="unknown", rules=["java:S100"])
        add("pr.validation_failed", pr_id=9,
            diagnostics="new_code_smells=1\nJob.java:12 java:S120 private text")
        for _ in range(8):
            add(status="started", rules=["java:S1192", "java:S1192", "java:S123456", "java:S100\nbad"])
        add(status="submitted", commit="a" * 40)
        add(status="merged", commit="a" * 40)
        add(pr_id=5, status="started", rules=["java:S1192"])
        add(pr_id=5, status="submitted", commit="b" * 40)
        add(pr_id=5, status="merged", commit="c" * 40)
        add(project=2, status="started", rules=["java:S1192", "java:S99999"])
        add("development.sonar_preflight", status="blocked", rules=["java:S135"])
        add("development.sonar_preflight", status="blocked", rules=["java:S135"])
        add("development.sonar_preflight", project=2, status="blocked", rules=["java:S100"])
        history = self.learning.summarize(events, 1)
        self.assertEqual(history[0], dict(rule="java:S1192", project_prs=2, merged_prs=1, platform_prs=3, local_tasks=0))
        self.assertEqual({r["rule"] for r in history}, {"java:S1192", "java:S120", "java:S135", "java:S123456"})
        self.assertEqual(history[-1]["local_tasks"], 1)
        prompt = self.learning.instructions(history)
        self.assertIn("java:S123456", prompt)
        self.assertNotIn("private text", prompt)
        self.assertNotIn("bad", prompt)
        self.assertIn("java:S3776", self.learning.instructions([]))

    def test_rule_collection_precedes_diagnostic_truncation_and_excludes_unrelated_issues(self):
        from app.services import pr_validation_recovery as recovery
        client = Mock()
        gate = Mock()
        gate.json.return_value = {"projectStatus": {"status": "ERROR"}}
        issues = Mock()
        issues.json.return_value = {"issues": [
            {"component": "key:A.java", "line": 1, "rule": "java:S135", "message": "X" * 9000},
            {"component": "key:B.java", "line": 2, "rule": "java:S1192"},
            {"component": "key:C.java", "rule": "java:S100", "pullRequest": 77},
            {"component": "key:D.java", "rule": "java:S101", "resolution": "FIXED"},
        ]}
        client.get.side_effect = [gate, issues]
        rules = []
        with patch.object(recovery.httpx, "Client") as http:
            http.return_value.__enter__.return_value = client
            message = recovery._sonar_details(12, recovery.settings.tfs_sonar_url + "/dashboard?id=key&pullRequest=12", rules)
        self.assertEqual(rules, ["java:S1192", "java:S135"])
        self.assertLessEqual(len(message), 6800)
