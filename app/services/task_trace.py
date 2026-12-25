"""Persisted task evidence for the workspace. Build and deployment are distinct."""
from __future__ import annotations

from ..db import json_value, rows
from .deployment_links import safe_url
from .release_policy import release_event_outputs, release_event_result


EVENTS = (
    "request.created", "tfs.validated", "tfs.attachments_prepared", "tfs.attachments_partial",
    "workspace.prepared", "workspace.planning", "workspace.plan_recorded",
    "git.pushed", "pr.created", "pr.waiting_merge", "pr.merged", "pr.validation_failed", "build.started", "build.completed",
    "release.started", "release.completed", "release.shared", "release.failed", "release.build_observed",
    "delivery.started", "tfs.delivery_completed", "mail.delivery_sent", "delivery.completed", "analysis.sync_pending",
)

# These notifications indicate model activity. The current phase's own message
# and actual output are more informative on the dashboard.
ACTIVITY_FILTER = "event_type NOT IN ('devcore.event', 'devcore.thread')"


def activity(message: str | None, at: str | None, event_type: str | None) -> dict:
    from .command_logs import progress_text
    return {"message": progress_text(message or ""), "at": at,
            "stage": "deploy" if event_type == "deployment.output" else ""}


def current_activity(request_id: str, steps: list[dict], current_step: str | None) -> dict:
    from ..db import row

    latest = row(
        f"""SELECT message,created_at,event_type FROM delivery_events
            WHERE request_id=? AND {ACTIVITY_FILTER} ORDER BY id DESC LIMIT 1""",
        (request_id,),
    )
    if latest:
        return activity(latest["message"], latest["created_at"], latest["event_type"])
    step = next((step for step in steps if step["step_code"] == current_step), {})
    return activity(step.get("message"), step.get("finished_at") or step.get("started_at"), None)


def sonar_repairs(request_id: str) -> list[dict]:
    """Keep every attempt even when live output has displaced older events."""
    from .command_logs import progress_text

    attempts = {}
    for event in rows(
        """SELECT message,metadata,created_at FROM delivery_events
           WHERE request_id=? AND event_type='pr.sonar_repair' ORDER BY id""",
        (request_id,),
    ):
        data = json_value(event["metadata"], {})
        if not isinstance(data, dict) or not data.get("pr_id") or not data.get("attempt"):
            continue
        key = (data["pr_id"], data["attempt"])
        item = attempts.setdefault(key, {
            "pr_id": data["pr_id"], "repository": data.get("repository"), "attempt": data["attempt"],
            "build_id": data.get("build_id"), "timeline": [],
        })
        if data.get("rules"):
            item["rules"] = data["rules"]
        if data.get("diagnostics"):
            item["diagnostics"] = progress_text(data["diagnostics"], 1500)
        if data.get("paths"):
            item["paths"] = data["paths"]
        item["timeline"].append({"status": data.get("status"), "message": progress_text(event["message"]),
                                 "at": event["created_at"], "commit": data.get("commit")})
    return list(reversed(attempts.values()))


def for_request(request_id: str) -> dict:
    placeholders = ",".join("?" for _ in EVENTS)
    observed = rows(
        f"""SELECT id,event_type,message,metadata,created_at FROM delivery_events
            WHERE id IN (
                SELECT MAX(id) FROM delivery_events WHERE request_id=? AND event_type IN ({placeholders})
                GROUP BY event_type
            ) ORDER BY id DESC""",
        (request_id, *EVENTS),
    )
    milestones, release = {}, {}
    timing_receipt = {}
    identity = {}
    identity_keys = ("buildId", "definitionId", "tfsProject")
    for event in observed:
        kind = event["event_type"]
        milestones.setdefault(kind, {"at": event["created_at"], "message": event["message"]})
        if kind == "release.build_observed":
            timing_receipt = json_value(event["metadata"], {})
            continue
        if kind not in {"release.completed", "release.shared", "release.failed"} or release:
            continue
        result = release_event_result(event)
        identity = {key: result.get(key) for key in identity_keys}
        deployment = result.get("deployment14") or {}
        release = {
            "at": event["created_at"],
            "shared": kind == "release.shared",
            "build_id": result.get("buildId"),
            "build_started_at": result.get("buildStartedAt"),
            "build_finished_at": result.get("buildFinishedAt"),
            "result": result.get("result") or ("failed" if kind == "release.failed" else ""),
            "results_url": safe_url(result.get("resultsUrl")),
        }
        outputs = result.get("builds", []) if result.get("queryFailure") else release_event_outputs(event)
        if len(outputs) > 1:
            release["deliveries"] = [
                {"build_id": item.get("buildId"), "pipeline_name": item.get("pipelineName"),
                 "result": item.get("result"), "results_url": safe_url(item.get("resultsUrl"))}
                for item in outputs
            ]
        if isinstance(deployment, dict):
            release["deployment_status"] = deployment.get("status")
            release["deployment_reason"] = deployment.get("reason") if deployment.get("eligible") else None
            release["deployment_started_at"] = deployment.get("startedAt")
            release["deployment_finished_at"] = deployment.get("finishedAt")
            runtime = deployment.get("runtime")
            if isinstance(runtime, dict):
                release["runtime_started_at"] = runtime.get("startedAt")
    if identity and all(identity.values()) and isinstance(timing_receipt, dict):
        if all(timing_receipt.get(key) == value for key, value in identity.items()):
            release["build_started_at"] = release["build_started_at"] or timing_receipt.get("buildStartedAt")
            release["build_finished_at"] = release["build_finished_at"] or timing_receipt.get("buildFinishedAt")
    return {"milestones": milestones, "release": release}


def dashboard_previews(request_ids: list[str]) -> dict[str, dict]:
    if not request_ids:
        return {}
    placeholders = ",".join("?" for _ in request_ids)
    previews = {request_id: {"steps": []} for request_id in request_ids}
    for step in rows(
        f"SELECT request_id,step_code,status FROM delivery_steps WHERE request_id IN ({placeholders})",
        tuple(request_ids),
    ):
        previews[step.pop("request_id")]["steps"].append(step)
    for item in rows(
        f"""SELECT r.id,e.message,
                   (SELECT MAX(id) FROM delivery_events WHERE request_id=r.id AND event_type='workspace.planning') planning,
                   (SELECT MAX(id) FROM delivery_events WHERE request_id=r.id AND event_type='workspace.plan_recorded') planned
            FROM delivery_requests r LEFT JOIN delivery_events e
            ON e.id=(SELECT MAX(id) FROM delivery_events WHERE request_id=r.id
                AND event_type IN ('devcore.reply','devcore.summary','workspace.plan_recorded'))
            WHERE r.id IN ({placeholders})""",
        tuple(request_ids),
    ):
        if item["message"]:
            previews[item["id"]]["latest_reply"] = item["message"]
        previews[item["id"]]["planning_repository_scope"] = (item["planning"] or 0) > (item["planned"] or 0)
        previews[item["id"]]["repository_plan_recorded"] = bool(item["planned"])
    return previews
