"""Trusted Java advice plus numeric evidence from prior Sonar scans. Never replay logs."""
from __future__ import annotations

import json
import re
from collections import defaultdict

RULE = re.compile(r"java:S[1-9]\d{1,5}", re.ASCII)
RULE_HINTS = {
    "java:S1192": "同一字符串出现 3 次时，按语义提取常量，复用已有定义",
    "java:S3776": "方法认知复杂度上限 15，用守卫条件和职责明确的小方法减少分支与嵌套",
    "java:S3358": "拆开嵌套三元表达式，保留短路求值顺序",
    "java:S1659": "每个变量单独声明",
    "java:S1905": "移除多余强制转换，保留影响精度或重载选择的转换",
    "java:S1602": "单表达式 lambda 省去多余大括号",
    "java:S3252": "通过实际声明类访问静态成员",
    "java:S135": "一个循环内 break 和 continue 合计至多一处",
    "java:S4488": "明确单一 HTTP 方法时使用对应的组合映射注解",
    "java:S120": "Java 包名使用小写并同步 import",
    "java:S5411": "包装 Boolean 显式处理 null，按语义使用 Boolean.TRUE.equals",
    "java:S2259": "对可空返回值先判空再解引用，保留业务异常语义",
    "java:S3077": "共享可变对象要保证内部状态的线程安全，不能只给引用加 volatile",
    "java:S2184": "运算前提升操作数类型，避免先发生整数溢出或截断",
    "java:S4926": "仅在需要序列化的类中声明 serialVersionUID",
    "java:S1598": "包声明与源根下的目录层级保持一致",
    "java:S1874": "核对当前依赖版本，使用未废弃的等价 API",
    "java:S1075": "可变 URI 和路径从项目配置获取",
    "java:S112": "抛出语义明确的具体异常并保留原因",
    "java:S1319": "声明集合时优先使用 List、Map 等接口",
    "java:S100": "方法名用小写字母开头的驼峰形式",
    "java:S2589": "核查恒真或恒假条件，消除无效分支并覆盖边界输入",
}


def rule_ids(values) -> list[str]:
    if not isinstance(values, list):
        return []
    return sorted({v for v in values if isinstance(v, str) and RULE.fullmatch(v)})


def diagnostic_rules(text: str) -> list[str]:
    # Legacy receipts store a bounded excerpt. Only accept rule tokens in issue positions.
    return rule_ids(re.findall(r"(?m)^.*?\.java:(?:\d+|\?)\s+(java:S\d+)\b", text))


def summarize(events, project_id: int) -> list[dict]:
    """One vote per PR and rule, even when several builds or patch retries were needed."""
    hits, local = defaultdict(set), defaultdict(set)
    submitted, merged = set(), set()
    for row in events:
        try:
            data = json.loads(row["metadata"])
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        event = row["event_type"]
        own = row["project_id"] == project_id
        if event == "development.sonar_preflight":
            if own and data.get("status") == "blocked":
                for rule in rule_ids(data.get("rules")):
                    local[rule].add(row["request_id"])
            continue
        pr = data.get("pr_id") or data.get("prId")
        build = data.get("build_id") or data.get("buildId")
        if type(pr) is not int or pr <= 0 or type(build) is not int or build <= 0:
            continue
        identity = (row["project_id"], pr)
        if event == "pr.sonar_repair":
            status = data.get("status")
            commit = data.get("commit")
            if status in ("submitted", "merged") and isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit):
                (submitted if status == "submitted" else merged).add((identity, row["request_id"], build, commit))
            if status != "started":
                continue
            rules = rule_ids(data.get("rules"))
        elif event == "pr.validation_failed":
            excerpt = str(data.get("diagnostics") or "")
            if data.get("kind") != "sonar" and not (
                not data.get("kind") and re.search(r"(?m)^new_(?:bugs|vulnerabilities|code_smells)=\d+", excerpt)
            ):
                continue
            rules = rule_ids(data.get("rules")) or diagnostic_rules(excerpt)
        elif event == "maintenance.pr_quality_gate":
            rules = rule_ids([data.get("rule")])
        else:
            continue
        for rule in rules:
            hits[rule].add(identity)

    closed = {entry[0] for entry in submitted & merged}
    result = []
    for rule in hits.keys() | local.keys():
        own_hits = {key for key in hits[rule] if key[0] == project_id}
        # Only aggregate counts for standard rules travel between projects.
        if not own_hits and not local[rule] and rule not in RULE_HINTS:
            continue
        result.append({"rule": rule, "project_prs": len(own_hits), "merged_prs": len(own_hits & closed),
                       "local_tasks": len(local[rule]), "platform_prs": len(hits[rule])})
    return sorted(result, key=lambda r: (-r["project_prs"], -r["platform_prs"], -r["local_tasks"], r["rule"]))[:64]


def history(conn, request: dict) -> list[dict]:
    events = conn.execute("""
        SELECT e.event_type,e.metadata,e.request_id,r.project_id
        FROM delivery_events e JOIN delivery_requests r ON r.id=e.request_id
        WHERE e.event_type IN ('pr.sonar_repair','pr.validation_failed','maintenance.pr_quality_gate',
                               'development.sonar_preflight')
          AND e.request_id<>? AND r.task_type='development'
        ORDER BY e.id DESC LIMIT 4000""", (request["id"],))
    return summarize(events, request["project_id"])


def instructions(history: list[dict]) -> str:
    section = [
        "公司 Sonar 增量门禁要求新增缺陷、漏洞、代码异味均为 0。安全热点交人工复核，覆盖率和重复率单独观察。",
        "编码时先检查以下规则。仅重构本次涉及的逻辑，保留业务语义、接口和测试，不用 NOSONAR、抑制注解或改扫描范围绕开检查。",
    ]
    priority = {}
    for item in history:
        key = item["rule"]
        if RULE.fullmatch(key):
            priority[key] = (f"本项目 {int(item['project_prs'])} 个 PR 命中，其中 {int(item['merged_prs'])} 个有修复合入记录，"
                             f"本地提前拦截 {int(item['local_tasks'])} 个任务，平台共 {int(item['platform_prs'])} 个 PR 命中")
    for key in dict.fromkeys([*list(priority)[:12], *RULE_HINTS]):
        hint = RULE_HINTS.get(key, "按正式扫描规则复核新增代码")
        section.append(f"{key} {hint}" + (f"（{priority[key]}）" if key in priority else ""))
    return "\n".join(section)
