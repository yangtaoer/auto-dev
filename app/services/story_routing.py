"""Resolve enabled project names before a draft, file or model job is created."""

from __future__ import annotations

import re
import unicodedata

from app.project_catalog import matching_project_terms


def normalized(value: str) -> str:
    return re.sub(r"[\s._－-]", "", unicodedata.normalize("NFKC", value).casefold())


def identify(text: str, projects: list[dict]) -> dict:
    """Explicit project labels and aliases take priority over contextual hints."""
    catalog = []
    for p in projects:
        if not p.get("enabled", True):
            continue
        terms = [
            normalized(v)
            for v in (p["name"], p["project_key"], *p.get("routing_title_keywords", []))
            if v
        ]
        if "网络发令" in p["name"]:
            terms += [
                v.replace("网络发令", "发令")
                for v in terms
                if "网络发令" in v and not v.endswith("app")
            ]
            terms += [
                v.replace("网络发令", "下令")
                for v in terms
                if "网络发令" in v and not v.endswith("app")
            ]
        catalog.append(
            dict(
                project_key=p["project_key"],
                name=normalized(p["name"]),
                routing_title_keywords=list(dict.fromkeys(terms)),
            )
        )
    raw = normalized(text)
    # A reference or an explicitly excluded region is not another change target.
    target = re.sub(
        r"(?:参考|参照|沿用|不要改|不修改|不影响|不改|排除|不涉及|不动|不包含|不是)[^，,。；;、]{0,60}",
        " ",
        raw,
    )
    target = re.sub(
        r"(?:网络发令|网络下令)(?:移动端|手机版|手机端)", "网络发令app", target
    )
    target = re.sub(r"的(?=app|网络发令|网络下令|自巡航|调度日志|检修巡航)", "", target)
    target = re.sub(r"(?<=省调)(?:调度|运行)?日志", "调度日志", target)
    names = {p["project_key"]: p["name"] for p in catalog}
    by_key = {p["project_key"]: p for p in catalog}

    def result(matches):
        keys = list(dict.fromkeys(matches))
        return {
            "project_key": keys[0] if len(keys) == 1 else "",
            "candidates": keys,
            "question": ""
            if len(keys) == 1
            else (
                "这次提到了多个项目，请确认先整理哪个项目的需求？"
                if keys
                else "这次需求涉及哪个项目？请告诉我项目名称或地区和系统。"
            ),
        }

    def match(s):
        try:
            return list(matching_project_terms(s, catalog, min_length=2))
        except RuntimeError:
            return [
                k
                for k in names
                if any(t and t in s for t in by_key[k]["routing_title_keywords"])
            ]

    explicit = match(target)
    if explicit and not (
        "省调调度日志" in target and not any("日志" in names[key] for key in explicit)
    ):
        return result(explicit)
    # A known regional qualifier plus an unambiguous product can also disambiguate
    # wording such as “成都的网络下令” or “巴中的自巡航”.
    regions = {}
    for key, name in names.items():
        city = (
            re.split("网络发令|调度日志|自巡航|断面", name)[0]
            .replace("四川省调", "省调")
            .replace("重庆市调", "重庆")
        )
        if len(city) >= 2 and city in target:
            regions.setdefault(city, []).append(key)
    candidates = [key for keys in regions.values() for key in keys]
    app = [k for k, v in names.items() if v.endswith("app") and "网络发令" in v]
    if (
        app
        and re.search("app|手机端|移动端", target)
        and (
            re.search("发令|下令|操作票|签收|复诵|回令|厂站|打卡", target)
            or any("网络发令" in names[k] for k in candidates)
        )
    ):
        return result(app)
    for word, product in [
        ("自巡航|巡航系统", "自巡航"),
        ("调度日志|阿坝日志", "调度日志"),
        ("断面", "断面"),
        ("发令|下令|操作票|复诵|回令", "网络发令"),
    ]:
        if re.search(word, target):
            matches = [k for k in candidates if product in names[k]]
            if matches:
                return result(matches)
    if not candidates:
        return result([])
    if len(candidates) == 1 and target in regions:
        return result(candidates)
    return {
        "project_key": "",
        "candidates": candidates,
        "question": "请确认一下，这次改动涉及哪个系统？",
    }
