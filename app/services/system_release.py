"""System releases have their own queue and history without a TFS work item."""
from __future__ import annotations

import hmac
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from .. import db
from ..config import settings
from . import system_release_mail
from .command_logs import progress_text
from .deployment_links import safe_url, services_for_result
from .release_policy import verified
from .system_release_catalog import build_targets, package_inventory


LEASE_SECONDS = 180
INTERRUPTED = "执行器连接中断，请核对 TFS 构建及部署结果。"
RELEASES_WITH_REQUESTER = """SELECT s.*,u.display_name AS requester FROM system_releases s
                             JOIN users u ON u.id=s.requester_id"""


def _notify(conn, job, completed_at: str) -> None:
    identifier = job["id"]
    if job["batch_id"]:
        batch = conn.execute(
            """SELECT MIN(id) AS first_id,SUM(status IN ('queued','running')) AS active
               FROM system_releases WHERE batch_id=?""", (job["batch_id"],),
        ).fetchone()
        if batch["active"]:
            return
        identifier = batch["first_id"]
    system_release_mail.queue(conn, identifier, job["requester_id"], completed_at)


def expire_claims(conn) -> None:
    now = db.utc_now()
    expired = conn.execute(
        """UPDATE system_releases SET
             status=CASE WHEN packages<>'[]' THEN 'succeeded' ELSE 'interrupted' END,
             error_message=CASE WHEN packages<>'[]' THEN '' ELSE ? END,
             deployment=CASE WHEN packages<>'[]' AND stage='deploy' THEN ? ELSE deployment END,
             completed_at=?,lease_until=NULL
           WHERE status='running' AND lease_until<=? RETURNING id,requester_id,batch_id""",
        (INTERRUPTED, json.dumps({"status": "unknown", "message": INTERRUPTED}, ensure_ascii=False), now, now),
    ).fetchall()
    for job in expired:
        _notify(conn, job, now)


def _targets(conn, project_id: int | None = None) -> list[dict]:
    query = """SELECT p.id,p.project_key,p.name,p.enabled,p.simulation_mode,p.runner_id,p.base_branch,
                      p.tfs_collection_url,r.detail AS runner_detail
               FROM projects p LEFT JOIN runners r ON r.runner_id=p.runner_id
               WHERE p.enabled=1"""
    projects = [dict(item) for item in conn.execute(
        query + (" AND p.id=?" if project_id is not None else " ORDER BY p.name"),
        (project_id,) if project_id is not None else (),
    )]
    local_projects = [project for project in projects if project["runner_id"] == settings.runner_id]
    local = build_targets(local_projects) if settings.worker_enabled and local_projects else {}
    active = {item[0] for item in conn.execute(
        "SELECT project_id FROM system_releases WHERE status IN ('queued','running')"
    )}
    ready = []
    for project in projects:
        key = project["project_key"]
        remote = db.json_value(project.pop("runner_detail"), {}).get("system_release_targets", {})
        plan = local.get(key) or remote.get(key)
        # An old heartbeat may still describe a project after it was reconfigured as a simulation.
        if not plan or bool(plan["delivery_definitions"]) == bool(project["simulation_mode"]):
            continue
        ready.append({**project, "plan": plan, "active": project["id"] in active})
    return ready


def _preview(plan: dict, simulated: bool) -> dict:
    environments = []
    if plan["test_definitions"]:
        environments.append("14 测试环境")
    if plan["tfs_auto_deploy"]:
        environments.append("TFS 自动部署")
    return {
        "branches": plan["branches"],
        "environment": "、".join(environments) if environments else ("模拟演示" if simulated else "仅构建产物"),
        "has_deployment": bool(environments),
        "simulated": simulated,
    }


def _package_targets(conn) -> dict[tuple[str, str], dict]:
    registered = {(p["runner_id"], p["project_key"]): p["id"] for p in conn.execute(
        "SELECT id,runner_id,project_key FROM projects WHERE enabled=1",
    )}
    plans = {}
    for runner in conn.execute("SELECT runner_id,detail FROM runners"):
        plans[runner["runner_id"]] = db.json_value(runner["detail"], {}).get("system_package_targets", {})
    if settings.worker_enabled:
        from ..project_catalog import load_project_presets
        projects = load_project_presets()
        if not projects and settings.seed_demo:
            projects = [dict(item) for item in conn.execute("SELECT * FROM projects WHERE simulation_mode=1")]
        plans[settings.runner_id] = {key: option.target.model_dump() for key, option in package_inventory(projects).items()}
    jobs = list(conn.execute(
        "SELECT project_id,runner_id,target_key FROM system_releases WHERE status IN ('queued','running')",
    ))
    busy = {(job["runner_id"], job["target_key"]) for job in jobs if job["target_key"]}
    legacy = {job["project_id"] for job in jobs if not job["target_key"]}
    result = {}
    for runner_id, targets in plans.items():
        for key, plan in targets.items():
            project_id = registered.get((runner_id, plan["project_key"]))
            pair = (runner_id, key)
            result[pair] = {
                "key": key, "runner_id": runner_id, "project_id": project_id, "plan": plan,
                "active": pair in busy or (project_id is not None and project_id in legacy),
            }
    return result


def _records(value: str) -> list[dict]:
    items = db.json_value(value, [])
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _public(job, *, detail=False) -> dict:
    item = {key: job[key] for key in (
        "id", "project_id", "project_name", "status", "stage", "created_at", "started_at", "completed_at",
        "requester", "runner_id",
    )}
    plan = db.json_value(job["plan"], {})
    builds = _records(job["builds"])
    packages = _records(job["packages"])
    output = _records(job["output"]) if detail or job["status"] == "running" else []
    item.update(_preview(plan, bool(job["simulation_mode"])))
    item.update(channel=plan.get("channel", ""), component=plan.get("component", ""),
                pipeline_name=plan.get("pipeline_name", ""), batch_id=job["batch_id"],
                deployment=db.json_value(job["deployment"], {}))
    if detail:
        item.update(
            output=output,
            builds=builds,
            packages=packages,
            error_message=job["error_message"],
        )
    else:
        item.update(
            activity=progress_text(job["error_message"] or (output[-1].get("message") if output else "") or "", 200),
            builds=[{key: build.get(key) for key in ("id", "pipeline", "results_url", "artifacts_url")} for build in builds],
            packages=[{key: asset.get(key) for key in ("name", "url", "size", "expires_at")} for asset in packages],
        )
    return item


def workspace(actor: dict) -> dict:
    with db.transaction() as conn:
        expire_claims(conn)
        projects = [
            {
                "id": project["id"], "name": project["name"], "active": project["active"],
                "plan_sha256": project["plan"]["sha256"],
                **_preview(project["plan"], bool(project["simulation_mode"])),
            }
            for project in _targets(conn)
        ]
        targets = sorted(_package_targets(conn).values(),
                         key=lambda item: (item["plan"]["channel"], item["plan"]["name"], item["plan"]["component"]))
        packages = [{
            "key": entry["key"], "runner_id": entry["runner_id"], "active": entry["active"],
            "plan_sha256": entry["plan"]["sha256"],
            **{field: entry["plan"][field] for field in ("name", "channel", "component", "pipeline_name")},
            **_preview(entry["plan"], entry["plan"]["channel"] == "demo"),
        } for entry in targets]
        scoped = actor["role"] != "admin"
        recent = conn.execute(
            RELEASES_WITH_REQUESTER + (" WHERE s.requester_id=?" if scoped else "")
            + " ORDER BY s.created_at DESC,s.id DESC LIMIT 80",
            (actor["id"],) if scoped else (),
        )
        return {"projects": projects, "targets": packages, "releases": [_public(job) for job in recent]}


def detail(actor: dict, release_id: str) -> dict:
    with db.transaction() as conn:
        expire_claims(conn)
        job = conn.execute(
            RELEASES_WITH_REQUESTER + " WHERE s.id=?",
            (release_id,),
        ).fetchone()
        if not job:
            raise LookupError("发版记录不存在")
        if actor["role"] != "admin" and actor["id"] != job["requester_id"]:
            raise PermissionError("无权访问该发版记录")
        return _public(job, detail=True)


def queue(actor: dict, release_id: str, project_id: int, plan_sha256: str) -> dict:
    with db.transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        now = db.utc_now()
        expire_claims(conn)
        existing = conn.execute(RELEASES_WITH_REQUESTER + " WHERE s.id=?", (release_id,)).fetchone()
        if existing:
            if (existing["requester_id"] != actor["id"] or existing["project_id"] != project_id
                    or db.json_value(existing["plan"], {})["sha256"] != plan_sha256):
                raise RuntimeError("发版请求标识已被使用")
            return _public(existing)
        targets = _targets(conn, project_id)
        if not targets:
            raise LookupError("该系统暂无可用发版配置")
        project = targets[0]
        if project["plan"]["sha256"] != plan_sha256:
            raise RuntimeError("发版配置已更新，请核对最新配置后重新发起")
        if project["active"]:
            raise RuntimeError("该系统已有发版任务正在排队或执行")
        conn.execute(
            """INSERT INTO system_releases (
                   id,project_id,project_name,requester_id,runner_id,simulation_mode,plan,status,created_at
               ) VALUES (?,?,?,?,?,?,?,'queued',?)""",
            (release_id, project_id, project["name"], actor["id"], project["runner_id"],
             project["simulation_mode"], json.dumps(project["plan"], ensure_ascii=False), now),
        )
        return _public(conn.execute(RELEASES_WITH_REQUESTER + " WHERE s.id=?", (release_id,)).fetchone())


def queue_batch(actor: dict, batch_id: str, selected: list[dict]) -> dict:
    identifiers = {(item["runner_id"], item["target_key"]): item["plan_sha256"] for item in selected}
    if not identifiers or len(identifiers) != len(selected):
        raise ValueError("请选择不同的打包目标")
    with db.transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        expire_claims(conn)
        previous = conn.execute(RELEASES_WITH_REQUESTER + " WHERE s.batch_id=? ORDER BY s.id", (batch_id,)).fetchall()
        if previous:
            original = {(row["runner_id"], row["target_key"]): db.json_value(row["plan"], {})["sha256"] for row in previous}
            if original != identifiers or any(row["requester_id"] != actor["id"] for row in previous):
                raise RuntimeError("发版批次标识已被使用")
            return {"releases": [_public(row) for row in previous]}
        current = _package_targets(conn)
        jobs = []
        now = db.utc_now()
        for pair, sha256 in identifiers.items():
            target = current.get(pair)
            if not target or target["plan"]["sha256"] != sha256:
                raise RuntimeError("打包目标配置已更新，请刷新后重新选择")
            plan = target["plan"]
            if target["active"]:
                raise RuntimeError(f"{plan['name']} · {plan['component']} 已有发版任务")
            jobs.append((str(uuid5(UUID(batch_id), "/".join(pair))), target["project_id"], plan["name"],
                         actor["id"], target["runner_id"], int(plan["channel"] == "demo"),
                         json.dumps(plan, ensure_ascii=False), now, target["key"], batch_id))
        conn.executemany(
            """INSERT INTO system_releases(id,project_id,project_name,requester_id,runner_id,simulation_mode,
                  plan,status,created_at,target_key,batch_id) VALUES(?,?,?,?,?,?,?,'queued',?,?,?)""", jobs,
        )
        return {"releases": [_public(row) for row in conn.execute(
            RELEASES_WITH_REQUESTER + " WHERE s.batch_id=? ORDER BY s.id", (batch_id,),
        )]}


def claim(runner_id: str, token: str, *, supports_packages: bool = False) -> dict | None:
    with db.transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        expire_claims(conn)
        prior = conn.execute(
            "SELECT * FROM system_releases WHERE claim_token=?", (token,)
        ).fetchone()
        if prior:
            if prior["runner_id"] != runner_id:
                raise PermissionError("发版执行令牌无效")
            return _job(prior) if prior["status"] == "running" else None
        job = conn.execute(
            """SELECT s.*,p.enabled AS project_enabled,p.runner_id AS project_runner,
                      p.simulation_mode AS project_simulation,p.name AS current_project_name,u.active AS requester_active
               FROM system_releases s LEFT JOIN projects p ON p.id=s.project_id JOIN users u ON u.id=s.requester_id
               WHERE s.runner_id=? AND s.status='queued' AND (? OR s.target_key='') AND NOT EXISTS (
                   SELECT 1 FROM release_batches b JOIN delivery_requests r ON r.id=b.owner_id
                   WHERE b.project_id=s.project_id AND b.status='running'
                       AND r.status NOT IN ('delivered','failed','rejected','cancelled')
               )
               ORDER BY s.created_at,s.id LIMIT 1""",
            (runner_id, supports_packages),
        ).fetchone()
        if not job:
            return None
        now = db.utc_now()
        if not job["requester_active"] or (job["project_id"] is not None and (
            not job["project_enabled"] or job["project_runner"] != runner_id
            or job["project_simulation"] != job["simulation_mode"]
            or (not job["target_key"] and job["current_project_name"] != job["project_name"])
        )):
            conn.execute(
                "UPDATE system_releases SET status='failed',error_message=?,completed_at=? WHERE id=?",
                ("发版系统或发起人已变更，请重新选择系统发版。", now, job["id"]),
            )
            _notify(conn, job, now)
            return None
        conn.execute(
            """UPDATE system_releases SET status='running',stage='build',claim_token=?,lease_until=?,started_at=?
               WHERE id=?""",
            (token, _lease_until(), now, job["id"]),
        )
        return _job({**dict(job), "claim_token": token})


def _lease_until() -> str:
    return (datetime.now(UTC) + timedelta(seconds=LEASE_SECONDS)).isoformat()


def _job(record) -> dict:
    return {
        "id": record["id"], "claim_token": record["claim_token"], "project_name": record["project_name"],
        "target_key": record["target_key"],
        "plan": db.json_value(record["plan"], {}), "simulation_mode": bool(record["simulation_mode"]),
    }


def _receipt(build: dict) -> dict:
    return {
        "id": build.get("buildId"), "pipeline": progress_text(build.get("pipelineName") or "", 200),
        "result": str(build.get("result") or "")[:40],
        "results_url": safe_url(build.get("resultsUrl")),
        "artifacts_url": safe_url(build.get("artifactsUrl")) if (
            build.get("expectedArtifactFound") is True and build.get("artifactValid") is not False
            and build.get("purpose") != "dependency"
        ) else "",
        "deployments": services_for_result(build),
    }


def _deployed(build: dict) -> bool:
    deployment = build.get("deployment14") or {}
    return (
        deployment.get("eligible") is True and deployment.get("buildId") == build["buildId"]
        and deployment.get("status") in {"deployed", "already-current"}
    )


def _completion(job, status: str, result: dict, error: str, *, require_deployment: bool = True) -> tuple[str, list[dict], str]:
    builds = result.get("deliveries") or result.get("builds") or ([result] if result.get("buildId") else [])
    builds = [build for build in builds if isinstance(build, dict) and build.get("buildId")]
    receipts = [_receipt(build) for build in builds]
    if status != "succeeded" or job["simulation_mode"]:
        return status, receipts, error
    plan = db.json_value(job["plan"], {})
    packaged = {
        build.get("definitionId") for build, receipt in zip(builds, receipts)
        if build.get("result") == "succeeded" and receipt["artifacts_url"]
        and (not plan["integrity_required"] or verified(build))
    }
    deployed = {build.get("definitionId") for build in builds if _deployed(build)}
    if not packaged or set(plan["delivery_definitions"]) != packaged:
        return "failed", receipts, "预期发版产物未全部通过校验。"
    if require_deployment and not set(plan["test_definitions"]).issubset(deployed):
        return "failed", receipts, "测试环境部署回执未通过校验。"
    return status, receipts, error


def _packages(result: dict) -> list[dict]:
    packages = []
    for asset in result.get("packages") or []:
        if not isinstance(asset, dict):
            continue
        url = safe_url(asset.get("url"))
        size = asset.get("size")
        if url and asset.get("name") and isinstance(size, int) and size > 0:
            packages.append({
                "url": url, "name": progress_text(asset["name"], 240), "size": size,
                "sha256": str(asset.get("sha256") or "")[:64], "expires_at": str(asset.get("expires_at") or "")[:40],
            })
    return packages


def _package_result(job, status: str, result: dict, error: str) -> tuple[str, list, list, dict, str]:
    previous = db.json_value(job["packages"], [])
    packages = previous or _packages(result)
    deployment = db.json_value(job["deployment"], {})
    outcome = result.get("deployment") or {}
    if outcome.get("status") in {"pending", "deployed", "failed", "unknown", "external", "none"}:
        deployment = {"status": outcome["status"], "message": progress_text(outcome.get("message") or "", 650)}
    if previous and not result.get("deliveries"):
        receipts = db.json_value(job["builds"], [])
    else:
        receipts = _completion(job, "failed", result, "")[1]
    if job["simulation_mode"]:
        return status, receipts, packages, deployment, error
    if previous:
        if deployment.get("status") == "pending" and status != "running":
            deployment = {"status": "unknown", "message": "部署结果待核对，交付包已上传。"}
        return ("running" if status == "running" else "succeeded"), receipts, packages, deployment, ""
    if status not in {"succeeded", "running"}:
        return status, receipts, [], deployment, error
    if not packages:
        return "failed", receipts, [], deployment, "交付包尚未上传到 OSS。"
    if db.json_value(job["plan"], {})["channel"] == "tfs":
        outcome, receipts, reason = _completion(job, "succeeded", result, error, require_deployment=False)
        if outcome != "succeeded":
            return "failed", receipts, [], deployment, reason
    return status, receipts, packages, deployment, ""


def update(release_id: str, runner_id: str, token: str, *, status="running", stage=None,
           message="", error="", result=None) -> dict:
    with db.transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        expire_claims(conn)
        job = conn.execute("SELECT * FROM system_releases WHERE id=?", (release_id,)).fetchone()
        if not job:
            raise LookupError("发版任务不存在")
        if job["runner_id"] != runner_id or not hmac.compare_digest(job["claim_token"] or "", token):
            raise PermissionError("发版执行令牌无效")
        if job["status"] != "running":
            return {"status": job["status"]}
        if status == "running":
            output = db.json_value(job["output"], [])
            message = progress_text(message)
            if message and (not output or output[-1]["message"] != message):
                output.append({"at": db.utc_now(), "message": message})
            if job["target_key"] and result and result.get("packages"):
                eligible, receipts, packages, deployment, reason = _package_result(job, "running", result, "")
                if eligible != "running":
                    raise ValueError(reason)
                conn.execute(
                    "UPDATE system_releases SET builds=?,packages=?,deployment=? WHERE id=?",
                    (json.dumps(receipts, ensure_ascii=False), json.dumps(packages, ensure_ascii=False),
                     json.dumps(deployment, ensure_ascii=False), release_id),
                )
            conn.execute(
                "UPDATE system_releases SET stage=?,output=?,lease_until=? WHERE id=?",
                (stage or job["stage"], json.dumps(output[-60:], ensure_ascii=False), _lease_until(), release_id),
            )
        else:
            error = progress_text(error, 1600)
            if job["target_key"]:
                status, builds, packages, deployment, error = _package_result(job, status, result or {}, error)
            else:
                status, builds, error = _completion(job, status, result or {}, error)
                packages, deployment = [], {}
            completed_at = db.utc_now()
            conn.execute(
                """UPDATE system_releases SET status=?,builds=?,packages=?,deployment=?,error_message=?,completed_at=?,lease_until=NULL
                   WHERE id=?""",
                (status, json.dumps(builds, ensure_ascii=False), json.dumps(packages, ensure_ascii=False),
                 json.dumps(deployment, ensure_ascii=False), error, completed_at, release_id),
            )
            _notify(conn, job, completed_at)
            conn.execute(
                """UPDATE delivery_requests SET next_poll_at=NULL
                   WHERE project_id=? AND status='waiting_release'""", (job["project_id"],),
            )
        return {"status": status}
