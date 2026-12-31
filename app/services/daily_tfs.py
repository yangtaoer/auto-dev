"""TFS operations for personal reports. No service credentials or parent writes."""

from __future__ import annotations

import html
import re
from datetime import date, timedelta
from urllib.parse import quote

from .daily_calendar import work_period
from .intake import public_text, render_acceptance
from .intake_brain import IntakeError
from .intake_tfs import StoryTfs, UnconfirmedWrite, paths
from .tfs import TfsError

ACTIVITY = "Microsoft.VSTS.Common.Activity"
SCHEDULE = "Microsoft.VSTS.Scheduling."


class DailyTfs(StoryTfs):
    def __init__(self, project, client):
        if client is None or project.get("simulation_mode"):
            raise IntakeError("每日填报需要使用本人 TFS 凭据和正式项目")
        super().__init__(project, client)
        self._mapping = None
        self.legacy_feature_id = None

    def use_team(self, team):
        # Resolve within the personal client's authorized collection only.
        if team and team != self.team:
            super().__init__({**self.project, "tfs_project": team}, self.client)
            self._mapping = None

    def mapping(self):
        if self._mapping is None:
            self._mapping = super().mapping()
        return self._mapping

    def ids(self, condition):
        query = (
            "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject]=@Project AND "
            + condition
        )
        rows = self.client._request(
            "POST",
            self.api + "wiql?api-version=2.0",
            json={"query": query + " ORDER BY [System.ChangedDate] DESC"},
        )["workItems"]
        return [int(row["id"]) for row in rows]

    def parent(self, wid, kind):
        if not wid:
            raise IntakeError("请填写父级用户情景编号")
        params = {"api-version": "2.0"}
        if kind == "任务":
            params["fields"] = (
                "System.Title,System.WorkItemType,System.TeamProject,System.AreaPath,System.State"
            )
        result = self.client._request(
            "GET",
            f"{self.collection}/_apis/wit/workitems/{int(wid)}",
            params=params,
        )
        f = result["fields"]
        team, parent_kind = f.get("System.TeamProject"), f.get("System.WorkItemType")
        # Previously approved story schedules may still point to a feature.
        legacy = (
            kind == "用户情景"
            and parent_kind == "特性"
            and wid == self.legacy_feature_id
        )
        if (
            int(result["id"]) != wid
            or not team
            or (parent_kind != "用户情景" and not legacy)
        ):
            raise IntakeError("请提供有效的父级用户情景编号")
        if f.get("System.State") in {
            "已删除",
            "已移除",
            "已关闭",
            "已废弃",
            "已取消",
            "已拒绝",
        }:
            raise IntakeError("父级已关闭或不可用，请重新选择")
        self.use_team(team)
        parent = {
            "id": wid,
            "title": public_text(f["System.Title"], 255),
            "type": parent_kind,
            "team": team,
            "state": f.get("System.State", ""),
            "area": f.get("System.AreaPath") or team,
        }
        if kind == "用户情景" and not legacy:
            mapping = self.mapping()
            parent["defaults"] = {
                name: f[mapping[name]]
                for name in (
                    "所属地区部",
                    "所属省份",
                    "产品名称",
                    "所属产品线",
                    "负责开发部门",
                )
                if f.get(mapping.get(name))
            }
        return parent

    def lookup(self, kind, search):
        term = search.strip().lstrip("#")
        if term.isdecimal() and len(term) <= 10:
            return [self.parent(int(term), kind)]
        expected = "用户情景"
        condition = f"[System.WorkItemType]='{expected}' AND [System.State] NOT IN ('已关闭','已移除','已删除')"
        if term:
            condition += (
                " AND [System.Title] CONTAINS '" + term.replace("'", "''") + "'"
            )
        elif kind == "任务":
            # Suggest the most recent parent used by this identity, not a global account.
            recent = self.ids(
                "[System.WorkItemType]='任务' AND [System.AssignedTo]=@Me"
            )
            for wid in recent[:5]:
                for rel in self.client.get_work_item(wid)["relations"]:
                    if rel.get("rel") == "System.LinkTypes.Hierarchy-Reverse":
                        try:
                            return [
                                self.parent(int(rel["url"].rsplit("/", 1)[-1]), kind)
                            ]
                        except (ValueError, IntakeError, TfsError):
                            continue
        ids = self.ids(condition)[:12]
        if not ids:
            return []
        batch = self.client._request(
            "GET",
            self.collection + "/_apis/wit/workitems",
            params={
                "ids": ",".join(map(str, ids)),
                "fields": "System.Title,System.State",
                "api-version": "2.0",
            },
        )
        return [
            {
                "id": int(v["id"]),
                "title": public_text(v["fields"]["System.Title"], 255),
                "state": v["fields"]["System.State"],
                "type": expected,
            }
            for v in batch["value"]
        ]

    def task_iteration(self, day):
        nodes = paths(
            self.read("classificationnodes/iterations", **{"$depth": 6}), self.team
        )
        matches = [
            p
            for p, a in nodes
            if a.get("startDate")
            and a.get("finishDate")
            and a["startDate"][:10] <= day <= a["finishDate"][:10]
        ]
        if not matches:
            raise IntakeError("填报日期未匹配到 TFS 迭代，请核对迭代日历")
        return max(matches, key=lambda p: p.count("\\"))

    def activities(self):
        url = self.api + "workitemtypes/" + quote("任务") + "/fields/" + ACTIVITY
        return self.client._request(
            "GET", url, params={"api-version": "4.1-preview.2", "$expand": "All"}
        ).get("allowedValues", [])

    def find_created(self, entry):
        tag = "AutoDev-Daily-" + entry["id"]
        ids = self.ids(f"[System.Tags] CONTAINS '{tag}'")
        if len(ids) > 1:
            raise UnconfirmedWrite("有多个可能的创建回执，请在 TFS 核对，未重复提交")
        if not ids:
            return None
        wid = ids[0]
        item = self.client._request(
            "GET",
            f"{self.collection}/_apis/wit/workitems/{wid}",
            params={"$expand": "relations", "api-version": "2.0"},
        )
        f = item["fields"]
        parents = [
            r.get("url", "").rsplit("/", 1)[-1]
            for r in item.get("relations", [])
            if r.get("rel") == "System.LinkTypes.Hierarchy-Reverse"
        ]
        if (
            f.get("System.TeamProject") != self.team
            or f.get("System.WorkItemType") != entry["options"]["kind"]
            or tag not in [v.strip() for v in f.get("System.Tags", "").split(";")]
            or str(entry["options"]["parent"]) not in parents
        ):
            raise UnconfirmedWrite("原工单的类型或父级已更改，请在 TFS 核对")
        return {
            "item_id": wid,
            "item_url": self.link(wid),
            "state": "closed" if f.get("System.State") == "已关闭" else "created",
        }

    def inspect(self, entry, *, activating=False):
        options, doc, day = entry["options"], entry["document"], entry["day"]
        kind = options["kind"]
        identity = self.identity()
        parent = self.parent(options["parent"], kind)
        area = parent["area"]
        hours = options["hours"]
        start, finish, period = work_period(day, hours)
        extra = {
            SCHEDULE + "StartDate": start.isoformat(),
            SCHEDULE + "FinishDate": finish.isoformat(),
            SCHEDULE + "TargetDate": finish.isoformat(),
        }
        if kind == "任务":
            choices = self.activities()
            if not options["activity"] or (
                choices and options["activity"] not in choices
            ):
                raise IntakeError("请选择当前项目允许的任务活动")
            iteration = self.task_iteration(day)
            extra[ACTIVITY] = options["activity"]
            extra[SCHEDULE + "OriginalEstimate"] = hours
            extra[SCHEDULE + "RemainingWork"] = hours
        else:
            if parent.get("type") == "用户情景":
                # Never infer province/product from the runner's routing preset.
                self.project = {
                    **self.project,
                    "name": parent["title"],
                    "project_key": "",
                    "productName": parent.get("defaults", {}).get("产品名称"),
                }
            fields = self.story_fields(
                parent, date.fromisoformat(day), owner=identity["name"]
            )["fields"]
            iteration = fields["迭代路径"]
            mapping = self.mapping()
            fields.update(parent.get("defaults", {}))
            extra.update(
                {
                    mapping[k]: v
                    for k, v in fields.items()
                    if k
                    not in ("迭代路径", "区域路径", "开始日期", "目标日期", "完成日期")
                }
            )
            hour_field = (
                mapping.get("情景任务工时")
                or mapping.get("工时")
                or mapping.get("初始估计")
            )
            if not hour_field:
                raise IntakeError(
                    "当前 TFS 用户情景缺少可写入的工时字段，请核对字段配置"
                )
            extra[hour_field] = hours
            extra["Microsoft.VSTS.Common.AcceptanceCriteria"] = render_acceptance(
                doc["checks"]
            )
        if not iteration:
            raise IntakeError("填报日期未匹配到 TFS 迭代")
        title = doc["title"]
        if kind == "用户情景":
            prefix = re.match(r"^【[^】]+】", parent["title"])
            if prefix or parent.get("type") == "特性":
                label = prefix[0] if prefix else f"【{self.project['name']}】"
                title = label + re.sub(r"^(?:【[^】]*】\s*)+", "", title)
        if len(title) > 255:
            raise IntakeError("TFS 标题过长，请精简")
        if not activating:
            escaped = title.replace("'", "''")
            tomorrow = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
            similar = self.ids(
                f"[System.WorkItemType]='{kind}' AND [System.AssignedTo]=@Me "
                f"AND [System.Title]='{escaped}' AND [{SCHEDULE}StartDate] >= '{day}' "
                f"AND [{SCHEDULE}StartDate] < '{tomorrow}'"
            )
            if similar:
                raise IntakeError(
                    f"当日已有同名工作项 #{similar[0]}，请先核对原单，未重复创建"
                )
        info = {
            "parent": parent,
            "identity": identity,
            "area": area,
            "iteration": iteration,
            "title": title,
            "hours": hours,
            "period": period,
        }
        values = {
            "System.Title": title,
            "System.AssignedTo": identity["name"],
            "System.AreaPath": area,
            "System.IterationPath": iteration,
            "System.Tags": "AutoDev-Daily-" + entry["id"],
            "System.Description": "<div>"
            + html.escape(doc["body"]).replace("\n", "<br>")
            + "</div>",
            **extra,
        }
        return info, values

    def submit(self, entry, info, fields):
        patch = [
            {"op": "add", "path": "/fields/" + k, "value": v} for k, v in fields.items()
        ]
        patch.append(
            {
                "op": "add",
                "path": "/relations/-",
                "value": {
                    "rel": "System.LinkTypes.Hierarchy-Reverse",
                    "url": f"{self.collection}/_apis/wit/workItems/{info['parent']['id']}",
                },
            }
        )
        try:
            data = self.client._request(
                "POST",
                self.api
                + "workitems/$"
                + quote(entry["options"]["kind"])
                + "?api-version=2.0",
                json=patch,
                headers={"Content-Type": "application/json-patch+json"},
            )
            wid = int(data["id"])
            if wid <= 0:
                raise ValueError()
        except Exception as err:
            if isinstance(err, TfsError) and re.search(
                r"返回 (?:400|401|403|404|422):", str(err)
            ):
                raise IntakeError(
                    "TFS 拒绝创建，请核对本人权限、父级及必填字段"
                ) from None
            raise UnconfirmedWrite(
                "TFS 创建回执未确认，请核对原单，禁止重复提交"
            ) from None
        return {"item_id": wid, "item_url": self.link(wid), "state": "created"}

    def close(self, receipt, options):
        if (
            options["kind"] != "任务"
            or not options["close_task"]
            or receipt["state"] == "closed"
        ):
            return receipt
        patch = [
            {
                "op": "add",
                "path": "/fields/" + SCHEDULE + "CompletedWork",
                "value": options["hours"],
            },
            {"op": "remove", "path": "/fields/" + SCHEDULE + "RemainingWork"},
            {"op": "add", "path": "/fields/System.State", "value": "已关闭"},
        ]
        try:
            updated = self.client._request(
                "PATCH",
                f"{self.collection}/_apis/wit/workitems/{receipt['item_id']}?api-version=2.0",
                json=patch,
                headers={"Content-Type": "application/json-patch+json"},
            )
            if updated.get("fields", {}).get("System.State") != "已关闭":
                raise ValueError()
        except Exception:
            return {
                **receipt,
                "state": "close_failed",
                "message": "任务已创建，关闭结果待核对。只需重试关闭。",
            }
        return {**receipt, "state": "closed"}
