"""Apply only SQL belonging to the task whose verified build is active on 14."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import re

from ..config import settings
from .deployment_links import _build_identity, registry, server14_services
from .release_policy import release_event_outputs, release_outputs
from .sql14_policy import REGIONS, Sql14Error, plan, sources

# The SSH command is constant. All source, SQL and credentials stay out of argv.
_BOOT = """import sys, json, types
packet=json.load(sys.stdin)
worker=types.ModuleType("worker14")
exec(compile(packet.pop("worker"),"worker14","exec"),worker.__dict__)
sql=types.ModuleType("sql14")
exec(compile(packet.pop("executor"),"sql14","exec"),sql.__dict__)
print(json.dumps(sql.serve(packet,worker),ensure_ascii=False))
"""


def remote_apply(payload: dict) -> dict:
    from .netorder_14 import Server, read_config
    config = read_config()
    target = payload["target"]
    if (target not in config["projects"] or target.get("deferredByUser")
            or target["standardName"] in config["excludedProjects"]):
        raise Sql14Error("14 目标不在当前启用的部署清单内")
    folder = Path(__file__).parent
    data = {**payload, "worker": (folder / "netorder_14_remote.py").read_text("utf8"),
            "executor": (folder / "sql14_remote.py").read_text("utf8"),
            "bridge": (folder / "Sql14Jdbc.java").read_text("utf8")}
    command = "python3 -c \"import base64;exec(base64.b64decode('" + base64.b64encode(_BOOT.encode()).decode() + "'))\""
    server = Server(config)
    try:
        stdin, stdout, _ = server.client.exec_command(command, timeout=600)
        stdin.write(json.dumps(data, ensure_ascii=False).encode("utf8"))
        stdin.flush()
        stdin.channel.shutdown_write()
        reply = json.loads(stdout.read(16384).decode("utf8"))
        if stdout.channel.recv_exit_status() != 0:
            raise Sql14Error("14 执行进程异常退出，请核对执行记录")
        if reply.get("status") != "verified":
            raise Sql14Error(reply.get("error") or "14 SQL 未完成")
        return reply
    finally:
        server.close()


def receipt(detail, result, definition_id):
    if result is not None:
        candidates = release_outputs(result)
    else:
        urls = {a.get("external_url") for a in detail.get("artifacts") or [] if a.get("kind") == "release_artifact"}
        candidates = [i for event in detail.get("events") or []
                      if event.get("event_type") in ("release.completed", "release.shared")
                      for i in release_event_outputs(event) if i.get("artifactsUrl") in urls]
    return next((i for i in candidates if i.get("definitionId") == definition_id), None)


def deploy_sql(worker, request_id, detail, project, *, result=None):
    if (project.get("simulation_mode") or detail.get("task_type") == "analysis"
            or "auto_release" not in (detail.get("delivery_options") or [])):
        return
    region = next((r for r in registry()["server14Projects"]
                   if r["projectKey"] == project.get("project_key")), None)
    if not region or region["directory"] not in REGIONS:
        return
    if not any(a.get("kind") == "sql" for a in detail.get("artifacts", [])) and not any(
            x.get("kind") == "sql" for x in (detail.get("quality_gate_result") or {}).get("delivery_assets") or []):
        return
    build = receipt(detail, result, region["definitionId"])
    if not build:
        raise Sql14Error("存在交付 SQL 但无法匹配 14 部署回执，未执行")
    dep = build.get("deployment14") or {}
    if not dep.get("eligible"):
        if dep.get("status") in {"not-applicable", "skipped-by-user", "directory-absent"}:
            return
        raise Sql14Error("没有可验证的 14 部署结果，未执行交付 SQL")
    build_id = build.get("buildId")
    area = region["directory"]
    context = dict(buildId=build_id, definitionId=region["definitionId"], directory=area)
    try:
        if (str(detail["id"]) != request_id or (detail.get("policy_snapshot") or {}).get("project_key") != region["projectKey"]
                or build.get("result") != "succeeded" or build.get("expectedArtifactFound") is not True
                or build.get("artifactValid") is False or build.get("tfsProject") != "DCS"
                or dep.get("buildId") != build_id or type(build_id) is not int
                or _build_identity(build.get("artifactsUrl")) != ("dcs", build_id)
                or not server14_services(build, ("dcs", build_id))):
            raise Sql14Error("缺少匹配本项目和构建的 14 部署回执")
        scripts = sources(detail, settings.delivery_dir, settings.max_artifact_mb * 1024 * 1024)
        if not scripts:
            worker.store.add_event(request_id, "sql14.skipped", "本次交付没有数据库脚本", metadata=context)
            return
        files, ignored = plan(scripts, area)
        context.update(ignored=ignored, files=[{"name": f["name"], "sha256": f["sha256"]} for f in files])
        if not files:
            worker.store.add_event(request_id, "sql14.skipped", "本次没有适用的正向 SQL", metadata=context)
            return
        runtime = dep.get("runtime") or {}
        sha = dep.get("packageSha256") or ""
        if (runtime.get("health") != "healthy" or runtime.get("httpStatus") not in (200, 302)
                or not re.fullmatch(r"[0-9a-f]{64}", sha) or runtime.get("actualPackageSha256") != sha):
            raise Sql14Error("14 运行包健康或摘要未通过核对")
        from .netorder_14 import read_config, target_for
        try:
            target, _ = target_for({"standardName": region["standardName"]}, build, read_config())
        except (OSError, ValueError, KeyError):
            raise Sql14Error("本机 14 部署清单不可用") from None
        if not target or target.get("directory") != area:
            raise Sql14Error("本机部署清单与项目不匹配")
        worker._check_cancelled(request_id)
        worker.store.add_event(request_id, "sql14.started",
                               f"核对 14 的 Build #{build_id}，准备执行 {len(files)} 份正向 SQL", metadata=context)
        try:
            summary = remote_apply(dict(target=target, build=build_id, jarSha256=sha,
                                        schemas=REGIONS[area], files=files))
        except Sql14Error:
            raise
        except Exception:
            raise Sql14Error("连接或回执异常，请检查 14 上的执行记录，避免重复执行") from None
        message = (f"14 数据库已核验，执行 {summary.get('applied',0)} 份、{summary.get('statements',0)} 条 SQL，"
                   f"复用 {summary.get('reused',0)} 份，排除 {len(ignored)} 份")
        worker.store.add_event(request_id, "sql14.completed", message, metadata={**context, **summary})
        return message
    except Sql14Error as exc:
        from .stage_recovery import failed_release_metadata
        worker.store.add_event(request_id, "sql14.failed", f"14 应用已部署，数据库脚本未完成。{exc}",
                               level="error", metadata=context)
        failure = failed_release_metadata(build)
        failure["deployment14"].update(status="failed", sqlFailed=True)
        worker.store.add_event(request_id, "release.failed", "数据库交付未完成，可使用原构建重试部署",
                               level="error", metadata=failure)
        raise
