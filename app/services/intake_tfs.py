"""Prepare project parents and create a user story only after explicit confirmation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, date
from difflib import SequenceMatcher
import html
import re
from urllib.parse import quote

from ..project_catalog import matching_project_terms
from .intake import blockers, document, public_text, render_acceptance, render_description
from .intake_brain import IntakeError
from .intake_knowledge import keywords
from .intake_parents import StoryParents
from .tfs import STORY_TAG_PREFIX, TfsClient, TfsError


class UnconfirmedWrite(IntakeError):
    pass


def text(raw):
    raw = re.sub(r"(?i)<(?:br|/p|/li|/div|/tr)\b[^>]*>", "\n", raw or "")
    return public_text(html.unescape(re.sub(r"<[^>]*>", "", raw)), 12000)


def paths(root, project, stem=""):
    for child in root.get("children") or []:
        location = stem + "\\" + child["name"]
        yield project + location, child.get("attributes") or {}
        yield from paths(child, project, location)


def similar(title, candidates):
    def core(s):
        return re.sub(r"【[^】]*】|[\s\W_]+", "", s).casefold()

    target = core(title)
    grams = keywords(target)

    def similarity(item):
        other = core(item["title"])
        return max(
            SequenceMatcher(None, target, other).ratio(),
            len(grams & keywords(other)) / max(1, len(grams)),
        )

    return [
        v
        for v in sorted(candidates, key=similarity, reverse=True)
        if similarity(v) >= 0.44
    ][:8]


class StoryTfs:
    def __init__(self, project, client=None):
        self.project = project
        self.team = project["tfs_project"]
        self.collection = project["tfs_collection_url"].rstrip("/")
        self.api = self.collection + "/" + quote(self.team, safe="") + "/_apis/wit/"
        self.client = client or TfsClient(self.collection)
        self.personal = client is not None

    def feature(self, wid):
        if type(wid) is not int or not 0 < wid <= 2147483647:
            raise IntakeError("请填写有效的特性编号")
        item = self.client._request(
            "GET",
            f"{self.collection}/_apis/wit/workitems/{wid}",
            params={
                "api-version": "2.0",
                "fields": "System.Title,System.WorkItemType,System.TeamProject,System.AreaPath,System.State",
            },
        )
        f = item["fields"]
        if (
            int(item["id"]) != wid
            or f["System.WorkItemType"] != "特性"
            or f["System.TeamProject"] != self.team
        ):
            raise IntakeError("该编号不是当前 TFS 团队项目中的特性，请核实后重新输入")
        return dict(
            id=wid,
            title=public_text(f["System.Title"], 255),
            area=f.get("System.AreaPath", ""),
            state=f["System.State"],
            url=self.link(wid),
        )

    def identity(self):
        current = (
            self.client._request(
                "GET",
                self.collection + "/_apis/connectionData",
                params={"connectOptions": 1, "lastChangeId": -1, "lastChangeId64": -1},
            ).get("authenticatedUser")
            or {}
        )
        name = current.get("providerDisplayName") or current.get("displayName")
        if not name or not current.get("id") or current.get("isActive") is False:
            raise IntakeError("无法确认 TFS 创建身份，请检查凭据")
        return {"id": current["id"], "name": name, "personal": self.personal}

    def read(self, resource, **params):
        return self.client._request(
            "GET", self.api + resource, params={"api-version": "2.0", **params}
        )

    def link(self, wid):
        return (
            self.collection
            + "/"
            + quote(self.team, safe="")
            + "/_workitems/edit/"
            + str(int(wid))
        )

    def import_story(self, job):
        from ..project_catalog import load_project_presets

        wid = job["payload"]["item"]
        raw = self.client._request(
            "GET", f"{self.collection}/_apis/wit/workitems/{wid}?api-version=2.0"
        )
        f = raw["fields"]
        title = f.get("System.Title", "")
        actor = job["actor"]
        creator = f.get("System.CreatedBy", "")
        identity = (
            creator.get("uniqueName", "")
            if isinstance(creator, dict)
            else creator.partition("<")[2].rstrip(">")
        )
        login = identity.rsplit("\\", 1)[-1].casefold()
        account = actor.get("username", "").casefold()
        if (
            f.get("System.TeamProject") != self.team
            or f.get("System.WorkItemType") != "用户情景"
            or not (
                actor["role"] == "admin"
                or self.personal
                or job["payload"].get("known")
                or (login and login == account)
            )
        ):
            raise IntakeError("只能导入本人创建、有权查看的本团队用户情景")
        hits = matching_project_terms(title, load_project_presets())
        if (hits and self.project["project_key"] not in hits) or (
            not hits and not job["payload"].get("known") and actor["role"] != "admin"
        ):
            raise IntakeError("标题匹配其他项目，请切换到原项目后导入")
        desc = text(f.get("System.Description", ""))
        ac = text(f.get("Microsoft.VSTS.Common.AcceptanceCriteria", ""))
        combined = desc + ("\n验收条件\n" + ac if ac and ac != desc else "")
        if len(combined) > 11500:
            raise IntakeError("原始需求过长，请按功能拆分或上传相关段落")
        task = document(
            {
                "title": title,
                "scope": self.project["name"],
                "background": desc[:2000],
                "checks": [],
            },
            self.project["name"],
        )
        return {
            "reply": "已读取原单，保留原始文字。请说明想补充或调整的内容，原单不会被改写。",
            "document": task,
            "pending": ["请核对原始需求和验收条件，补充本次调整目标"],
            "sources": [
                {"ref": f"TFS #{wid} · 修订 {raw.get('rev', '')}", "fact": combined}
            ],
            "import_text": combined,
        }

    def query(self, condition):
        body = (
            "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject]=@Project "
            "AND [System.WorkItemType]='用户情景' AND "
            + condition
            + " ORDER BY [System.ChangedDate] DESC"
        )
        return self.client._request(
            "POST", self.api + "wiql?api-version=2.0", json={"query": body}
        )["workItems"]

    def duplicates(self, doc):
        aliases = list(
            dict.fromkeys(
                [self.project["name"], *self.project.get("routing_title_keywords", [])]
            )
        )
        filters = [
            "[System.Title] CONTAINS '" + alias.replace("'", "''") + "'"
            for alias in aliases[:18]
            if len(alias) > 1
        ]
        ids = self.query(
            "[System.State] NOT IN ('已关闭','已解决','已移除') AND ("
            + " OR ".join(filters)
            + ")"
        )
        items = []
        for start in range(0, len(ids), 150):
            batch = self.client._request(
                "GET",
                self.collection + "/_apis/wit/workitems",
                params={
                    "ids": ",".join(
                        str(int(v["id"])) for v in ids[start : start + 150]
                    ),
                    "fields": "System.Title,System.State",
                    "api-version": "2.0",
                },
            )["value"]
            items.extend(
                dict(
                    id=int(v["id"]),
                    title=public_text(v["fields"]["System.Title"], 250),
                    state=v["fields"]["System.State"],
                    url=self.link(v["id"]),
                )
                for v in batch
            )
        return similar(doc["title"], items)

    def mapping(self):
        wit = self.read("workitemtypes/" + quote("用户情景", safe=""))
        return {v["name"]: v["referenceName"] for v in wit["fields"]}

    def review(self, doc, epic_fields=None):
        identity = self.identity()
        parent = StoryParents(self).ensure(details=epic_fields)
        today = datetime.now(timezone(timedelta(hours=8))).date()
        review = self.story_fields(parent, today)
        return {**review, "feature": parent, "identity": identity, "duplicates": self.duplicates(doc)}

    def story_fields(self, parent, today, owner=None):
        """Resolve fields without provisioning parents or writing to TFS."""
        nodes = list(
            paths(
                self.read("classificationnodes/iterations", **{"$depth": 6}), self.team
            )
        )
        dates = {
            path: (a["startDate"][:10], a["finishDate"][:10])
            for path, a in nodes
            if a.get("startDate") and a.get("finishDate")
        }
        chosen = next(
            (
                p
                for p, (start, end) in dates.items()
                if start <= today.isoformat() <= end
            ),
            "",
        )
        if not dates:
            raise IntakeError("TFS 没有可选的迭代日期，请先配置迭代")
        province = "重庆" if "重庆" in self.project["name"] else "四川"
        area = parent["area"]
        available = [
            p
            for p, a in paths(
                self.read("classificationnodes/areas", **{"$depth": 5}), self.team
            )
            if (
                p == area
                or p.startswith(area + "\\")
                and (area != self.team or province in p)
            )
        ]
        if area == self.team and available:
            area = available[0]
        product = self.project.get("productName") or (
            "有源配电网数字化调度管理"
            if self.project["project_key"] == "tianfu-section"
            else "主配网调度运行指挥系统"
            if "网络发令" in self.project["name"]
            else "临时项目交付"
        )
        start = today.isoformat()
        binary = [
            "是否合同要求内容",
            "是否已调研需求",
            "功能方案是否已与客户确认",
            "是否需要产品部支持",
            "是否需要上会研讨",
        ]
        fields = {
            "区域路径": area,
            "迭代路径": chosen,
            "开始日期": start,
            "目标日期": dates[chosen][1] if chosen else start,
            "所属地区部": "西南地区部",
            "所属省份": province,
            "产品名称": product,
            "所属产品线": "调度产品线",
            "负责开发部门": "地区部",
            "需求交付负责人": owner or self.project.get("intake_owner") or "杨涛(四川)",
            **{k: "否" for k in binary},
        }
        mapping = self.mapping()
        missing = [v for v in fields if v not in mapping]
        if missing:
            raise IntakeError("TFS 字段缺失，请核对" + "、".join(missing))
        return {
            "fields": fields,
            "choices": {
                "区域路径": available or [area],
                "迭代路径": list(reversed(dates)),
                **{k: ["否", "是"] for k in binary},
            },
            "dates": dates,
        }

    def create_confirmed(self, job):
        draft = job["draft"]
        doc = draft["document"]
        if blockers(doc, draft["pending"]) or not doc["title"].startswith(
            "【" + self.project["name"] + "】"
        ):
            raise IntakeError("需求尚未就绪，请重新核对")
        fields = job["payload"]["fields"]
        review = draft["review"]
        feature_id = job["payload"].get("feature_id")
        if not feature_id or review.get("feature", {}).get("id") != feature_id:
            raise IntakeError("请提供并核对所属特性编号")
        if self.identity() != review.get("identity"):
            raise IntakeError("TFS 创建身份已变更，请重新核对")
        if StoryParents(self).verified(feature_id) != review["feature"]:
            raise IntakeError("所属特性已变更，请重新核对")
        if (
            not review
            or set(fields) != set(review["fields"])
            or any(
                v not in review["choices"][k]
                for k, v in fields.items()
                if k in review["choices"]
            )
        ):
            raise IntakeError("提交字段与核对记录不符")
        try:
            if date.fromisoformat(fields["开始日期"]) > date.fromisoformat(
                fields["目标日期"]
            ):
                raise ValueError()
        except ValueError:
            raise IntakeError("请检查起止日期，目标日期不得早于开始日期")
        tag = STORY_TAG_PREFIX + draft["id"]
        previous = self.query("[System.Tags] CONTAINS '" + tag + "'")
        if previous:
            wid = previous[0]["id"]
            return {"id": wid, "url": self.link(wid)}
        if set(v["id"] for v in self.duplicates(doc)) - set(job["payload"]["approved"]):
            raise IntakeError("发现新的相似需求，请返回对话后重新核对")
        mapping = self.mapping()
        values = {
            "System.Title": doc["title"],
            "System.Description": render_description(doc, rich=True),
            "System.Tags": tag,
            "Microsoft.VSTS.Common.AcceptanceCriteria": render_acceptance(doc["checks"]),
        }
        for key, value in fields.items():
            values[mapping[key]] = (
                value + "T00:00:00+08:00" if key in ("开始日期", "目标日期") else value
            )
        patch = [
            {"op": "add", "path": "/fields/" + k, "value": v}
            for k, v in values.items()
            if k != "System.State"
        ]
        patch.append(
            {
                "op": "add",
                "path": "/relations/-",
                "value": {
                    "rel": "System.LinkTypes.Hierarchy-Reverse",
                    "url": f"{self.collection}/_apis/wit/workItems/{feature_id}",
                },
            }
        )
        # Never replay a timed-out POST. Only a definite validation failure unlocks edits.
        try:
            res = self.client._request(
                "POST",
                self.api
                + "workitems/$"
                + quote("用户情景", safe="")
                + "?api-version=2.0",
                json=patch,
                headers={"Content-Type": "application/json-patch+json"},
            )
            wid = int(res["id"])
        except Exception as exc:
            if isinstance(exc, TfsError) and re.search(
                r"返回 (?:400|401|403|404|422):", str(exc)
            ):
                raise IntakeError(
                    "TFS 拒绝创建，请核对产品、负责人、迭代和必填项或联系管理员"
                ) from exc
            raise UnconfirmedWrite(
                "TFS 创建回执未确认，请先查验原系统，禁止重复提交"
            ) from exc
        return {"id": wid, "url": self.link(wid)}
