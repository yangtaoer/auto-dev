"""The control plane must not call an unverified package a completed release."""
from __future__ import annotations

import json
import re


def requires_integrity(project: dict) -> bool:
    return not project.get("simulation_mode") and (
        project.get("project_key") == "guangan-network-command"
        or bool(((project.get("quality_profile") or {}).get("release_integrity") or {}).get("required")))


def verified(result: dict) -> bool:
    proof = result.get("releaseIntegrity") or {}
    modules = proof.get("modules") if isinstance(proof, dict) else None
    return (isinstance(proof, dict) and proof.get("status") == "verified" and proof.get("preEncryptionModulesVerified") is True
            and proof.get("postEncryptionResourcesVerified") is True and bool(proof.get("modules"))
            and isinstance(modules, list) and all(isinstance(p, dict) and p.get("verified") is True for p in modules))


def commits_for_release(details: list[dict]) -> dict[str, list[str]]:
    result: dict[str, set[str]] = {}
    for detail in details:
        policy = detail.get("policy_snapshot") or {}
        companions = {item["name"] for item in (policy.get("quality_profile") or {}).get("companion_repositories", [])}
        for state in detail.get("repository_states") or []:
            if state["name"] in companions:
                continue
            for key in ("commit_hash", "merge_commit"):
                commit = state.get(key)
                if not commit:
                    continue
                if not re.fullmatch(r"[a-f0-9]{40}", commit):
                    raise RuntimeError("待发版需求存在无法核对的提交，未执行构建")
                result.setdefault(state["name"], set()).add(commit)
    return {name: sorted(commits) for name, commits in sorted(result.items())}


def release_outputs(result: dict) -> list[dict]:
    if "deliveries" not in result:
        return [result] if result else []
    outputs = result["deliveries"]
    if not isinstance(outputs, list) or not outputs or any(not isinstance(item, dict) for item in outputs):
        raise ValueError("流水线没有返回完整的交付产物列表")
    return outputs


def release_event_result(event: dict) -> dict:
    result = event.get("metadata") or {}
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return {}
    if isinstance(result, dict) and event["event_type"] == "release.shared":
        result = result.get("result")
    return result if isinstance(result, dict) else {}


def release_event_outputs(event: dict) -> list[dict]:
    try:
        return release_outputs(release_event_result(event))
    except ValueError:
        return []


def recorded_workflow(detail: dict) -> dict | None:
    urls = {item["external_url"] for item in detail.get("artifacts") or [] if item.get("kind") == "release_artifact"}
    for event in detail.get("events") or []:
        if event.get("event_type") not in {"release.completed", "release.shared"}:
            continue
        items = release_event_outputs(event)
        if len(items) > 1 and all(item.get("artifactsUrl") in urls for item in items):
            return release_event_result(event)
    return None


def existing_proof(detail: dict, artifact_url: str) -> dict:
    for event in detail.get("events") or []:
        if event.get("event_type") not in {"release.completed", "release.shared"}:
            continue
        result = release_event_result(event)
        if result.get("artifactsUrl") == artifact_url and verified(result):
            return result
    raise RuntimeError("已有交付包缺少目标提交和依赖校验证据，不能继续将旧产物标记为已交付")
