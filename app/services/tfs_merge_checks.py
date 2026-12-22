"""Read official TFS validation for one exact PR source and merge preview."""
from __future__ import annotations

import re

from .java_code_checks import required_merge_builds


_SHA = re.compile(r"[0-9a-fA-F]{40}")
_COMMENT_RESOLUTION = "c6a1889d-b943-4856-b76f-9e46bb6b0df2"


def unresolved_comments(evaluations: list[dict]) -> bool:
    for item in evaluations:
        config = item.get("configuration") or {}
        policy = config.get("type") or {}
        if (config.get("isEnabled") and config.get("isBlocking") and item.get("status") == "rejected"
                and str(policy.get("id")).lower() == _COMMENT_RESOLUTION):
            return True
    return False


def required_build_definitions(project: dict, state: dict) -> tuple[int, ...]:
    definitions = list(required_merge_builds(project, state))
    if project.get("simulation_mode"):
        return ()
    configured = (project.get("quality_profile") or {}).get("tfs_merge_builds") or []
    if not isinstance(configured, list) or any(not isinstance(profile, dict) for profile in configured):
        raise RuntimeError("TFS 合并验证须按仓库及目标分支配置")
    for profile in configured:
        if profile.get("repository") != state.get("name") or profile.get("target_branch") != state.get("base_branch"):
            continue
        ids = profile.get("definition_ids")
        if not isinstance(ids, list) or not ids or any(type(item) is not int or item <= 0 for item in ids):
            raise RuntimeError("TFS 合并验证流水线编号无效")
        definitions.extend(ids)
    return tuple(dict.fromkeys(definitions))


def current_build_policies(tfs, pr: dict, *, evaluations: list[dict] | None = None) -> list[dict]:
    source, merge = pr.get("source_commit") or "", pr.get("merge_commit") or ""
    if not _SHA.fullmatch(source) or not _SHA.fullmatch(merge):
        return []
    result = []
    if evaluations is None:
        evaluations = tfs.pull_request_policies(pr)
    for item in evaluations:
        config = item.get("configuration") or {}
        context = item.get("context") or {}
        definition = str((config.get("settings") or {}).get("buildDefinitionId") or "")
        build = str(context.get("buildId") or "")
        if (config.get("isEnabled") and config.get("isBlocking") and definition.isdecimal() and int(definition) > 0
                and build.isdecimal() and int(build) > 0 and context.get("lastMergeSourceCommitId") == source
                and context.get("lastMergeCommitId") == merge
                and not context.get("buildIsNotCurrent") and not context.get("isExpired")):
            result.append({"definition_id": int(definition), "build_id": int(build),
                           "status": item.get("status") or "unknown",
                           "evaluation_id": str(item.get("evaluationId") or ""),
                           "name": str(context.get("buildDefinitionName") or "TFS 构建验证")})
    return result


def evaluate(tfs, pr: dict, definitions: tuple[int, ...]) -> dict:
    policies = current_build_policies(tfs, pr)
    receipt = {"pr_id": pr["id"], "source_commit": pr.get("source_commit"), "merge_commit": pr.get("merge_commit"),
               "target_commit": pr.get("target_commit"), "builds": policies, "status": "observed"}
    if not definitions:
        return receipt
    receipt["status"] = "pending"
    receipt["required_build_definitions"] = list(definitions)
    current = []
    for definition in definitions:
        found = [item for item in policies if item["definition_id"] == definition]
        if len(found) == 1:
            current.append(found[0])
    if any(build["status"] == "rejected" for build in current):
        receipt["status"] = "rejected"
    elif len(current) == len(definitions) and all(
        build["status"] == "approved"
        and tfs.successful_pull_request_build(pr, build["build_id"], build["definition_id"])
        for build in current
    ):
        receipt["status"] = "passed"
    return receipt


def waiting_message(receipt: dict) -> str:
    if receipt["status"] == "rejected":
        return f"PR #{receipt['pr_id']} 当前合并预览的正式构建扫描未通过"
    return f"PR #{receipt['pr_id']} 正在等待当前源提交和合并预览的正式扫描回执"
