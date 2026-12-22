"""Runner-owned TFS hierarchy. Chat text is never a work item identifier or a patch."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import threading
from urllib.parse import quote

from ..config import settings
from .intake import public_text
from .intake_brain import IntakeError
from .tfs import TfsError

_LOCK = threading.RLock()
PROJECT_FIELDS = ("项目编号", "项目名称", "项目类型")
REVERSE = "System.LinkTypes.Hierarchy-Reverse"


class NeedProjectFields(IntakeError):
    """The TFS process requires actual project registration details."""


def quoted(value):
    return "'" + value.replace("'", "''") + "'"


class StoryParents:
    def __init__(self, tfs):
        self.tfs = tfs
        project = tfs.project
        self.name = project["name"]
        self.key = project["project_key"]
        scope = [tfs.collection.casefold(), tfs.team.casefold(), self.key]
        digest = hashlib.sha256(json.dumps(scope).encode()).hexdigest()[:24]
        self.path = settings.data_dir / "intake-parents" / (digest + ".json")
        self.tag = "AutoDev-Intake-" + digest
        self.title = f"【{self.name}】自动研发平台需求"
        self.area = project.get("tfs_area_path") or tfs.team

    def _binding(self):
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text("utf-8"))
        if data.get("project") != self.key or data.get("name") != self.name:
            raise IntakeError("项目目录已改变，请管理员核对 TFS 归属")
        return data

    def _item(self, wid, kind):
        if type(wid) is not int or not 0 < wid <= 2147483647:
            raise IntakeError("项目关联编号无效，请管理员检查配置")
        item = self.tfs.client._request(
            "GET",
            f"{self.tfs.collection}/_apis/wit/workitems/{wid}",
            params={"api-version": "2.0", "$expand": "relations"},
        )
        fields = item["fields"]
        if (
            item["id"] != wid
            or fields["System.TeamProject"] != self.tfs.team
            or fields["System.WorkItemType"] != kind
        ):
            raise IntakeError(f"TFS #{wid} 的团队或类型与项目归属不符")
        if fields["System.State"] in {
            "已关闭",
            "已删除",
            "已移除",
            "Removed",
            "Closed",
        } or (kind == "特性" and fields["System.State"] in {"已解决", "Resolved"}):
            raise IntakeError(f"TFS {kind} #{wid} 已停用，请管理员核对项目归属")
        area = fields["System.AreaPath"]
        if area != self.area and not area.startswith(self.area + "\\"):
            raise IntakeError(f"TFS {kind} #{wid} 不属于当前项目区域")
        return item

    def _summary(self, item):
        f = item["fields"]
        return dict(
            id=item["id"],
            title=public_text(f["System.Title"], 255),
            state=f["System.State"],
            area=f["System.AreaPath"],
            url=self.tfs.link(item["id"]),
        )

    def _verify(self, feature, epic_id):
        f = feature["fields"]
        if f["System.Title"] != self.title or self.tag.lower() not in {
            tag.strip().lower() for tag in f.get("System.Tags", "").split(";")
        }:
            raise IntakeError("项目专属特性标识已改变，请管理员核对")
        parents = [
            r["url"].rstrip("/").split("/")[-1]
            for r in feature.get("relations", [])
            if r["rel"] == REVERSE
        ]
        if (
            len(parents) != 1
            or not parents[0].isdecimal()
            or (epic_id and str(epic_id) != parents[0])
        ):
            raise IntakeError("项目特性的长篇故事已改变，请重新核对归属")
        epic = self._item(int(parents[0]), "长篇故事")
        if epic["fields"]["System.AreaPath"] != f["System.AreaPath"]:
            raise IntakeError("特性与长篇故事区域不同，请管理员核对")
        return {**self._summary(feature), "epic": self._summary(epic)}

    def verified(self, feature_id):
        binding = self._binding()
        if not binding.get("epic") or binding.get("feature") != feature_id:
            raise IntakeError("项目默认特性已改变，请重新核对")
        return self._verify(self._item(feature_id, "特性"), binding["epic"])

    def _lookup(self, kind, condition):
        wiql = (
            "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject]=@Project "
            f"AND [System.WorkItemType]={quoted(kind)} AND ({condition})"
        )
        hits = self.tfs.client._request(
            "POST", self.tfs.api + "wiql?api-version=2.0", json={"query": wiql}
        )["workItems"]
        if len(hits) > 1:
            raise IntakeError(f"找到多个匹配的{kind}，请管理员核对项目归属，未重复创建")
        return self._item(hits[0]["id"], kind) if hits else None

    def _mapping(self, kind):
        data = self.tfs.read("workitemtypes/" + quote(kind, safe=""))
        return {v["name"]: v["referenceName"] for v in data["fields"]}

    def _create(self, kind, values, parent=None):
        patch = [
            {"op": "add", "path": "/fields/" + k, "value": v} for k, v in values.items()
        ]
        if parent:
            patch.append(
                {
                    "op": "add",
                    "path": "/relations/-",
                    "value": {
                        "rel": REVERSE,
                        "url": f"{self.tfs.collection}/_apis/wit/workItems/{parent}",
                    },
                }
            )
        # A lost response is ambiguous. Only a read by the stable tag may recover it.
        marker = self.path.with_suffix(
            ".feature-pending" if parent else ".epic-pending"
        )
        try:
            marker.touch(exist_ok=False)
        except FileExistsError as exc:
            raise IntakeError(
                f"上次{kind}创建尚未核实，已阻止重复提交，请稍后重新核对"
            ) from exc
        try:
            result = self.tfs.client._request(
                "POST",
                self.tfs.api
                + "workitems/$"
                + quote(kind, safe="")
                + "?api-version=2.0",
                headers={"Content-Type": "application/json-patch+json"},
                json=patch,
            )
            item = self._item(result["id"], kind)
        except Exception as exc:
            if isinstance(exc, TfsError) and re.search(
                r"POST \S+ 返回 (?:400|401|403|404|422):", str(exc)
            ):
                marker.unlink(missing_ok=True)
                raise IntakeError(f"TFS 拒绝创建{kind}，请核对项目资料与权限") from exc
            raise IntakeError(
                f"TFS {kind}创建结果未确认，请重新核对，系统不会重复写入"
            ) from exc
        return item

    def _epic(self, details, mapping):
        project = self.tfs.project
        registration = project.get("intake_epic_fields") or details or {}
        code = str(registration.get("项目编号", "")).strip()
        title = f"【{self.name}】自动研发平台"
        query = f"[System.Tags] CONTAINS {quoted(self.tag)} OR [System.Title] = {quoted(title)}"
        query += f" OR [System.Title] = {quoted(self.name)}"
        query += f" OR [System.Title] CONTAINS {quoted('【' + self.name + '】')}"
        if code:
            query += f" OR [{mapping['项目编号']}] = {quoted(code)}"
        epic = self._lookup("长篇故事", query)
        if epic:
            fields = epic["fields"]
            if code and (
                fields.get(mapping["项目编号"]) != code
                or fields.get(mapping["项目名称"]) != registration.get("项目名称")
            ):
                raise IntakeError("长篇故事的项目资料不一致，请重新核对")
            return epic
        if any(not str(registration.get(k, "")).strip() for k in PROJECT_FIELDS):
            raise NeedProjectFields(
                "首次建立长篇故事需要 TFS 项目编号、项目名称和项目类型"
            )
        values = {
            "System.Title": title,
            "System.AreaPath": self.area,
            "System.Tags": self.tag,
        }
        values.update({mapping[k]: registration[k].strip() for k in PROJECT_FIELDS})
        return self._create("长篇故事", values)

    def ensure(self, *, epic_id=None, details=None):
        """Only the trusted runner preset or the operator provisioning tool supplies an epic ID."""
        if self.tfs.project.get("simulation_mode") or not self.tfs.project.get(
            "enabled", True
        ):
            raise IntakeError("演示或停用项目不能操作 TFS")
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            binding = self._binding()
            epic_id = epic_id or self.tfs.project.get("intake_epic_id")
            if binding:
                if epic_id and binding["epic"] != epic_id:
                    raise IntakeError("本机已记录其他长篇故事，未更改项目归属")
                return self.verified(binding["feature"])
            feature = self._lookup(
                "特性",
                f"[System.Tags] CONTAINS {quoted(self.tag)} OR [System.Title] = {quoted(self.title)}",
            )
            if not feature:
                epic = (
                    self._item(epic_id, "长篇故事")
                    if epic_id
                    else self._epic(details, self._mapping("长篇故事"))
                )
                epic_id = epic["id"]
                fields = epic["fields"]
                # TFS derives project number, type and name from the parent. They are read-only on features.
                values = {
                    "System.Title": self.title,
                    "System.AreaPath": fields["System.AreaPath"],
                    "System.Tags": self.tag,
                    "System.Description": f"<p>用于归集自动研发平台创建的{html.escape(self.name)}用户情景。</p>",
                }
                feature = self._create("特性", values, epic_id)
            verified = self._verify(feature, epic_id)
            data = dict(
                project=self.key,
                name=self.name,
                epic=verified["epic"]["id"],
                feature=verified["id"],
            )
            tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
            for ext in (".feature-pending", ".epic-pending"):
                self.path.with_suffix(ext).unlink(missing_ok=True)
            return verified
