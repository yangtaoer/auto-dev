"""Execute a claimed release through the same TFS workflow as request deliveries."""
from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

from ..config import settings
from ..project_catalog import load_project_presets
from .command_logs import progress_text
from .pipeline_release import TfsPipelineReleaseError, TfsPipelineReleaseService
from .system_release import INTERRUPTED, LEASE_SECONDS
from .system_release_catalog import package_inventory
from .system_release_packages import build_local, download_tfs, upload_packages
from .tfs_query import TfsQueryInterrupted


logger = logging.getLogger("autodev.system_release")
BUILD_PROGRESS = re.compile(r"build (\d+): status=(\w+) result=(\w+)")


def execute(store, job: dict, stop_event) -> None:
    last_report = time.monotonic()
    done, lost = Event(), Event()

    def report(**fields):
        nonlocal last_report
        try:
            response = store.update_system_release(job, **fields)
        except Exception:
            if time.monotonic() - last_report > LEASE_SECONDS - 30:
                raise InterruptedError(INTERRUPTED)
            logger.warning("系统发版进度暂时无法同步 release_id=%s", job["id"])
            return
        if response["status"] != "running":
            raise InterruptedError(INTERRUPTED)
        last_report = time.monotonic()

    def checkpoint():
        if stop_event.is_set() or lost.is_set():
            raise InterruptedError(INTERRUPTED)
        if time.monotonic() - last_report >= 20:
            report()

    def progress(line: str):
        match = BUILD_PROGRESS.fullmatch(line)
        if match:
            build_id, state, outcome = match.groups()
            label = {
                "notStarted": "等待构建代理", "inProgress": "正在构建",
                "completed": "构建成功" if outcome == "succeeded" else f"构建结果 {outcome}",
            }.get(state, state)
            report(stage="build", message=f"TFS Build #{build_id} · {label}")
        elif line.startswith("产物校验"):
            report(stage="verify", message=line)
        elif line.startswith("部署验证"):
            report(stage="deploy", message=line)
        else:
            report(message=line)

    def keep_lease():
        while not done.wait(20):
            try:
                checkpoint()
            except InterruptedError:
                lost.set()
                return

    heartbeat = None
    if job.get("target_key"):
        heartbeat = Thread(target=keep_lease, name="system-release-heartbeat", daemon=True)
        heartbeat.start()
    try:
        checkpoint()
        if job["simulation_mode"]:
            report(stage="verify", message="模拟构建与产物校验已完成")
            result = {}
        elif job.get("target_key"):
            result = package_and_deploy(store, job, report, progress, checkpoint)
        else:
            report(message="正在按项目配置启动发版流水线")
            service = TfsPipelineReleaseService(on_progress=progress, cancel_check=checkpoint)
            result = service.run(
                job["project_name"],
                require_integrity=job["plan"]["integrity_required"],
                expected_plan_sha256=job["plan"]["sha256"],
            )
    except (InterruptedError, subprocess.TimeoutExpired):
        store.update_system_release(job, status="interrupted", error=INTERRUPTED)
    except TfsPipelineReleaseError as exc:
        status = "interrupted" if exc.result.get("queryFailure") else "failed"
        store.update_system_release(job, status=status, error=progress_text(str(exc), 1600), result=exc.result)
    except TfsQueryInterrupted as exc:
        store.update_system_release(job, status="interrupted", error=progress_text(str(exc), 1600))
    except (RuntimeError, OSError, ValueError) as exc:
        store.update_system_release(job, status="failed", error=progress_text(str(exc), 1600))
    except Exception:
        logger.exception("系统发版运行中断 release_id=%s", job["id"])
        store.update_system_release(job, status="interrupted", error=INTERRUPTED)
    else:
        store.update_system_release(job, status="succeeded", result=result)
    finally:
        done.set()
        if heartbeat:
            heartbeat.join(timeout=1)


def package_and_deploy(store, job: dict, report, progress, checkpoint) -> dict:
    option = package_inventory(load_project_presets()).get(job["target_key"])
    if not option or option.target.sha256 != job["plan"]["sha256"]:
        raise RuntimeError("本机打包配置已更新，请刷新后重新发起")
    storage = store.system_release_storage()
    if storage is None:
        raise RuntimeError("本机执行器未配置 OSS，无法交付打包产物")
    target = option.target
    deliveries = []
    service = TfsPipelineReleaseService(on_progress=progress, cancel_check=checkpoint)
    settings.worktree_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="pkg-", dir=settings.worktree_dir) as scratch:
        workspace = Path(scratch).resolve()

        def upload(files):
            report(stage="upload", message="正在上传交付包到 OSS")
            return upload_packages(storage, job["id"], files, checkpoint)

        if option.recipe:
            report(stage="build", message=f"正在隔离工作区打包{target.component}")
            packages = build_local(option.recipe, workspace, job["id"], progress=progress, checkpoint=checkpoint,
                                   consume=upload)
        else:
            report(stage="build", message=f"正在运行 {target.pipeline_name}")
            result = service.run(
                target.name, require_integrity=target.integrity_required,
                expected_plan_sha256=target.sha256, delivery_definition_id=target.delivery_definitions[0],
            )
            deliveries = result["deliveries"]
            report(stage="verify", message="正在下载已校验的 TFS 管道产物")
            packages = upload([p for build in deliveries for p in download_tfs(build, workspace, checkpoint)])

    deployment = ({"status": "pending", "message": "交付包已上传，正在部署测试环境。"} if target.test_definitions else
                  {"status": "external", "message": "TFS 自动部署状态以 TFS 为准。"} if target.tfs_auto_deploy else
                  {"status": "none"})
    result = {"deliveries": deliveries, "packages": packages, "deployment": deployment}
    stage = "deploy" if target.test_definitions else "upload"
    snapshot = store.update_system_release(job, stage=stage, message="OSS 交付包已就绪", result=result)
    if snapshot["status"] != "running":
        raise InterruptedError(INTERRUPTED)
    if not target.test_definitions:
        return result
    try:
        for build in deliveries:
            if build["definitionId"] in target.test_definitions:
                receipt = service.retry_deployment(target.name, definition_id=build["definitionId"], build_id=build["buildId"])
                build["deployment14"] = receipt["deployment14"]
        result["deployment"] = {"status": "deployed", "message": "测试环境部署成功。"}
    except (InterruptedError, subprocess.TimeoutExpired):
        result["deployment"] = {"status": "unknown", "message": "部署结果待核对，交付包已上传。"}
    except TfsPipelineReleaseError as exc:
        status = "unknown" if exc.result.get("queryFailure") else "failed"
        result["deployment"] = {"status": status, "message": progress_text(str(exc), 650)}
    except Exception as exc:
        result["deployment"] = {"status": "failed", "message": progress_text(str(exc), 650)}
    return result
