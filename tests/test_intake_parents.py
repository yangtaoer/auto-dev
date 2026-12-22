"""Project-scoped TFS parent provisioning without a network or real work items."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote

from app.services import intake_parents as parents
from app.services.intake_tfs import StoryTfs


class ParentTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(parents, "settings", data_dir=folder))
        self.client = Mock()
        self.client._request.side_effect = self.request
        self.project = dict(
            project_key="north",
            name="北区巡检",
            tfs_collection_url="https://example.org/collection",
            tfs_project="Demo",
            tfs_area_path="Demo\\北区",
        )
        self.tfs = StoryTfs(self.project, self.client)
        self.registry = parents.StoryParents(self.tfs)
        self.writes = []
        self.items = {}
        self.lost = False

    def seed(self, wid, kind="长篇故事", **fields):
        self.items[wid] = {
            "id": wid,
            "fields": {
                "System.Title": "北区巡检",
                "System.WorkItemType": kind,
                "System.TeamProject": "Demo",
                "System.AreaPath": "Demo\\北区",
                "System.State": "新建",
                **fields,
            },
            "relations": [],
        }

    def request(self, method, url, **kw):
        if method == "GET":
            if "workitemtypes/" in url:
                return {
                    "fields": [
                        {"name": name, "referenceName": "Custom." + name}
                        for name in parents.PROJECT_FIELDS
                    ]
                }
            return self.items[int(url.split("/")[-1])]
        if "wiql?" in url:
            query = kw["json"]["query"]
            self.assertIn("[System.TeamProject]=@Project", query)
            kind = "长篇故事" if "='长篇故事'" in query else "特性"
            return {
                "workItems": [
                    {"id": k}
                    for k, v in self.items.items()
                    if v["fields"]["System.WorkItemType"] == kind
                ]
            }
        self.assertEqual(method, "POST")
        kind = unquote(url.split("$")[-1].split("?")[0])
        self.assertIn(kind, ["特性", "长篇故事"])
        fields = {
            v["path"].split("/")[-1]: v["value"]
            for v in kw["json"]
            if v["path"].startswith("/fields/")
        }
        self.assertNotIn("System.State", fields)
        self.writes.append(kind)
        wid = len(self.items) + 10
        self.seed(wid, kind, **fields)
        self.items[wid]["relations"] = [
            v["value"] for v in kw["json"] if v["path"] == "/relations/-"
        ]
        if self.lost:
            raise TimeoutError()
        return {"id": wid}

    def test_reuse_checked_parent_and_recover_from_missing_local_binding(self):
        self.seed(123)
        result = self.registry.ensure(epic_id=123)
        self.assertEqual(result["epic"]["id"], 123)
        self.assertEqual(result["title"], "【北区巡检】自动研发平台需求")
        self.assertEqual(self.registry.ensure(), result)
        self.registry.path.unlink()
        self.assertEqual(parents.StoryParents(self.tfs).ensure(), result)
        self.assertEqual(self.writes, ["特性"])
        self.items[result["id"]]["relations"][0]["url"] = (
            "https://example.org/collection/_apis/wit/workItems/999"
        )
        with self.assertRaises(parents.IntakeError):
            self.registry.verified(result["id"])
        self.assertEqual(self.writes, ["特性"])

    def test_create_missing_epic_only_with_actual_registration(self):
        with self.assertRaises(parents.NeedProjectFields):
            self.registry.ensure()
        self.assertEqual(self.writes, [])
        result = self.registry.ensure(
            details={
                "项目编号": "P-123",
                "项目类型": "预实施项目",
                "项目名称": "北区巡检",
            }
        )
        self.assertEqual(self.writes, ["长篇故事", "特性"])
        self.assertEqual(
            self.items[result["epic"]["id"]]["fields"]["Custom.项目编号"], "P-123"
        )
        self.assertNotIn("Custom.项目编号", self.items[result["id"]]["fields"])
        self.assertEqual(self.registry.verified(result["id"]), result)

    def test_unknown_response_does_not_replay_write_even_with_stale_search(self):
        self.seed(100)
        self.lost = True
        with self.assertRaises(parents.IntakeError):
            self.registry.ensure()
        remote = self.items.pop(11)
        with self.assertRaises(parents.IntakeError):
            self.registry.ensure()
        self.items[11] = remote
        self.assertEqual(self.registry.ensure()["id"], 11)
        self.assertEqual(self.writes, ["特性"])

    def test_never_guess_ambiguous_or_cross_project_parents(self):
        self.seed(100)
        self.seed(101)
        with self.assertRaises(parents.IntakeError):
            self.registry.ensure()
        for field, value in [
            ("System.AreaPath", "Demo\\北区2"),
            ("System.TeamProject", "Other"),
            ("System.State", "已关闭"),
            ("System.WorkItemType", "用户情景"),
        ]:
            self.seed(100, **{field: value})
            with self.assertRaises(parents.IntakeError):
                self.registry.ensure(epic_id=100)
        self.assertFalse(self.writes)

    def test_binding_cannot_be_used_for_another_project_or_feature(self):
        self.seed(100)
        self.registry.ensure()
        with self.assertRaises(parents.IntakeError):
            self.registry.verified(99)
        other = parents.StoryParents(
            StoryTfs(dict(self.project, project_key="south"), self.client)
        )
        self.assertNotEqual(self.registry.path, other.path)
        with self.assertRaises(parents.IntakeError):
            other.ensure()
        self.assertEqual(self.writes, ["特性"])
