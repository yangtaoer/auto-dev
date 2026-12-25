"""TFS operations for personal reports. No service credentials or parent writes."""

from __future__ import annotations

import html
import re
from datetime import date, timedelta
from urllib.parse import quote

from .intake import public_text, render_acceptance
from .intake_brain import IntakeError
from .intake_tfs import StoryTfs, UnconfirmedWrite, paths
from .tfs import TfsError

ACTIVITY = "Microsoft.VSTS.Common.Activity"
SCHEDULE = "Microsoft.VSTS.Scheduling."


def parent_type(kind):
    return "用户情景" if kind == "任务" else "特性"


class DailyTfs(StoryTfs):
    def __init__(self, project, client):
        if client is None or project.get("simulation_mode"):
            raise IntakeError("每日填报需要使用本人 TFS 凭据和正式项目")
        super().__init__(project, client)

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
        expected = parent_type(kind)
        if not wid:
            raise IntakeError(f"请选择父级{expected}")
        result = self.client._request(
            "GET",
            f"{self.collection}/_apis/wit/workitems/{int(wid)}",
            params={
                "api-version": "2.0",
                "fields": "System.Title,System.WorkItemType,System.TeamProject,System.AreaPath,System.State",
            },
        )
        f = result["fields"]
        if (
            int(result["id"]) != wid
            or f["System.TeamProject"] != self.team
            or f["System.WorkItemType"] != expected
        ):
            raise IntakeError(f"请提供当前 TFS 项目中的{expected}编号")
        if f.get("System.State") in {
            "已删除",
            "已移除",
            "已关闭",
            "已废弃",
            "已取消",
            "已拒绝",
        }:
            raise IntakeError("父级已关闭或不可用，请重新选择")
        return {
            "id": wid,
            "title": public_text(f["System.Title"], 255),
            "type": expected,
            "state": f.get("System.State", ""),
            "area": f.get("System.AreaPath") or self.team,
        }

    def lookup(self, kind, search):
        term = search.strip().lstrip("#")
        if term.isdecimal() and len(term) <= 10:
            return [self.parent(int(term), kind)]
        expected = parent_type(kind)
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
        area = self.project.get("tfs_area_path") or parent["area"]
        if kind == "任务":
            choices = self.activities()
            if not options["activity"] or (
                choices and options["activity"] not in choices
            ):
                raise IntakeError("请选择当前项目允许的任务活动")
            iteration = self.task_iteration(day)
            extra = {
                ACTIVITY: options["activity"],
                SCHEDULE + "OriginalEstimate": options["hours"],
                SCHEDULE + "RemainingWork": options["hours"],
                SCHEDULE + "StartDate": day + "T08:30:00+08:00",
                SCHEDULE + "FinishDate": day + "T17:30:00+08:00",
            }
        else:
            fields = self.story_fields(
                parent, date.fromisoformat(day), owner=identity["name"]
            )["fields"]
            iteration, area = fields.pop("迭代路径"), fields.pop("区域路径")
            mapping = self.mapping()
            extra = {
                mapping[k]: v + "T00:00:00+08:00"
                if k in ("开始日期", "目标日期")
                else v
                for k, v in fields.items()
            }
            extra["Microsoft.VSTS.Common.AcceptanceCriteria"] = render_acceptance(
                doc["checks"]
            )
        if not iteration:
            raise IntakeError("填报日期未匹配到 TFS 迭代")
        title = doc["title"]
        if kind == "用户情景":
            title = f"【{self.project['name']}】" + re.sub(
                r"^(?:【[^】]*】\s*)+", "", title
            )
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
