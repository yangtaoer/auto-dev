"""Shared status presentation and the next action for a task."""
from __future__ import annotations

from ..db import json_value
from ..domain import status_label


EXECUTING = {"validating", "developing", "submitting", "building", "releasing", "capturing", "delivering", "routing"}
STATUS_LABELS = {
    "waiting_runner": "等待执行器上线",
    "runner_disconnected": "执行器离线，待核对",
    "waiting_stage_recovery": "等待阶段恢复",
}


def _merge_validation(item: dict) -> tuple[str, str, str] | None:
    records = item.get("repository_states")
    repositories = json_value(records, []) if isinstance(records, str) else records
    if not isinstance(repositories, list):
        return None
    checks = [repository["pr_validation"] for repository in repositories
              if isinstance(repository, dict) and repository.get("status") != "completed"
              and isinstance(repository.get("pr_validation"), dict)]
    for check in checks:
        if check.get("phase") in {"repairing", "pending_push", "retry"} and check.get("check_status") == "failed":
            label = {"repairing": "代码检查修复中", "pending_push": "修复提交待确认", "retry": "代码检查修复待重试"}[check["phase"]]
            return label, "executing", "执行器"
    for check in checks:
        if check.get("check_status") == "failed":
            if check.get("phase") == "needs_review":
                return "Sonar 修复待核对", "attention", "研发人员"
            if check.get("kind") == "sonar_ce":
                return "Sonar 扫描执行异常", "attention", "Sonar 扫描服务"
            if check.get("kind") == "sonar_pending":
                return "等待 Sonar 违规明细", "attention", "扫描服务"
            return "PR 检查失败待处理", "attention", "执行器"
    if any(check.get("check_status") == "comments" for check in checks):
        return "PR 讨论待解决", "attention", "PR 参与者"
    for check in checks:
        if check.get("check_status") == "checking":
            label = "扫描重跑中" if check.get("phase") == "requeued" else "PR 检查中"
            return label, "waiting", "TFS 检查"
    return None


def display_state(item: dict, online: bool, last_seen: str | None) -> None:
    actual = item["status"]
    visible = actual
    if not online and actual == "queued":
        visible = "waiting_runner"
    elif not online and actual in EXECUTING:
        visible = "runner_disconnected"
    item["runner_online"] = online
    item["display_status"] = visible
    item["status_label"] = STATUS_LABELS.get(visible) or status_label(item.get("task_type", "development"), visible)
    if visible == "waiting_merge" and (validation := _merge_validation(item)):
        item["status_label"] = validation[0]
    item["last_confirmed_at"] = (last_seen if visible == "runner_disconnected" else None) or item.get("updated_at")
    if visible == "waiting_runner":
        item["display_message"] = item["current_activity"] = "执行器当前离线。任务已登记，待执行器上线后继续"
    elif visible == "runner_disconnected":
        item["display_message"] = item["current_activity"] = "最近一次心跳后尚未确认执行状态。执行器上线后会核对检查点。"


def handoff(item: dict, user: dict, *, acceptance: dict | None = None, recovery: dict | None = None) -> dict | None:
    """Describe the current actor and action on a task."""
    actual = item["status"]
    shown = item.get("display_status") or actual
    mine = item.get("requester_id") == user["id"]
    manager = mine or user["role"] == "admin"
    requester = item.get("requester_name") or "需求提出人"
    confirmed = item.get("last_confirmed_at") or item.get("updated_at")

    def assignment(lane, actor, action, stage=None, operation=None):
        return {"lane": lane, "actor": actor, "label": action, "stage": stage,
                "operation": operation, "confirmed_at": confirmed}

    if actual == "delivered":
        if not acceptance or acceptance["status"] == "accepted" or acceptance.get("repair_request_id"):
            return None
        owner = item.get("acceptance_owner_id") or item.get("requester_id")
        if item.get("joint_status") not in {None, "", "delivered", "failed", "cancelled"}:
            return assignment("waiting", "联合项目", "查看交付", "delivery")
        if owner == user["id"]:
            if acceptance["status"] == "changes_requested":
                return assignment("attention", "我", "查看返修", "acceptance")
            return assignment("acceptance", "我", "提交验收", "acceptance")
        if manager:
            return assignment("waiting", item.get("acceptance_owner_name") or "指定验收人", "查看验收", "acceptance")
        return None
    if actual == "waiting_input":
        return assignment("supplement" if mine else "waiting", "我" if mine else requester,
                          "补充信息" if manager else "查看待补充", "development")
    if actual == "waiting_merge":
        if validation := _merge_validation(item):
            _, lane, actor = validation
            return assignment(lane, actor, "查看 PR 检查", "merge")
        reviewer = "四川审核人" if item.get("delivery_mode") in {"sichuan_auto_review", "sichuan_review_local_package"} else "产品审核人"
        return assignment("waiting", reviewer, "查看 PR", "merge")
    if actual == "waiting_approval":
        return assignment("attention" if user["role"] == "admin" else "waiting", "管理员", "查看待确认", None)
    if shown == "runner_disconnected":
        return assignment("queue", "执行器", "查看检查点")
    if actual == "failed" or (actual == "waiting_analysis_sync" and recovery):
        if recovery and manager:
            return assignment("attention", "我", recovery["label"], recovery["stage"], recovery["action"])
        if actual == "failed":
            return assignment("attention", "需求提出人或管理员", "查看异常")
    if shown in EXECUTING:
        return assignment("executing", "执行器", "查看进度")
    if actual not in {"cancelled", "rejected"}:
        return assignment("queue", "执行器", "查看进度")
    return None
