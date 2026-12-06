"""Execute a claimed release through the same TFS workflow as request deliveries."""
from __future__ import annotations

import logging
import re
import subprocess
import time

from .command_logs import progress_text
from .pipeline_release import TfsPipelineReleaseError, TfsPipelineReleaseService
from .system_release import INTERRUPTED, LEASE_SECONDS


logger = logging.getLogger("autodev.system_release")
BUILD_PROGRESS = re.compile(r"build (\d+): status=(\w+) result=(\w+)")


def execute(store, job: dict, stop_event) -> None:
    last_report = time.monotonic()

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
        if stop_event.is_set():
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

    try:
        checkpoint()
        if job["simulation_mode"]:
            report(stage="verify", message="模拟构建与产物校验已完成")
            result = {}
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
        store.update_system_release(job, status="failed", error=progress_text(str(exc), 1600), result=exc.result)
    except Exception:
        logger.exception("系统发版运行中断 release_id=%s", job["id"])
        store.update_system_release(job, status="interrupted", error=INTERRUPTED)
    else:
        store.update_system_release(job, status="succeeded", result=result)
