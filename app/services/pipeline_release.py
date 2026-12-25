from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from ..config import settings
from .command_logs import capture_progress, decode_output
from .process_env import sanitized_process_env


class TfsPipelineReleaseError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        transient: bool = False,
        result: dict[str, Any] | None = None,
        diagnostics: str = "",
    ) -> None:
        super().__init__(message)
        self.transient = transient
        self.result = result or {}
        self.diagnostics = diagnostics


class TfsPipelineReleaseService:
    """Adapter for the locally installed tfs-run-pipeline skill."""

    PROJECT_NAME_OVERRIDES = {
        "资阳网络发令": "资阳调度运行指挥平台",
    }
    TRANSIENT_FAILURE_MARKERS = (
        "malformed \\uxxxx encoding",
    )

    def __init__(self, script_path=None, *, on_progress=None, cancel_check=None) -> None:
        self.script_path = script_path or settings.tfs_pipeline_skill_script
        self.on_progress = on_progress
        self.cancel_check = cancel_check

    def catalog_name(self, project_name: str) -> str:
        return self.PROJECT_NAME_OVERRIDES.get(project_name.strip(), project_name.strip())

    def resolve_plan(self, project_name: str) -> dict[str, Any]:
        payload = self._invoke(project_name, [])
        stages = (payload.get("workflow") or {}).get("stages") or []
        if stages:
            plans = [p for stage in stages for p in stage.get("pipelines", [])]
            delivery = next((p for p in reversed(plans) if p.get("purpose") == "delivery"), {})
            payload = {**delivery, **payload, "workflowSummary": " → ".join(
                "阶段 " + str(stage["stage"]) + "：" + "、".join(
                    f"{p['pipelineName']} (ID {p['definitionId']})" for p in stage.get("pipelines", [])) for stage in stages)}
        return payload

    @staticmethod
    def validate_delivery_plan(plan: dict[str, Any], result: dict[str, Any]) -> None:
        from collections import Counter
        from .release_policy import release_outputs

        fields = ("tfsProject", "definitionId", "sourceBranch")

        def identity(pipeline):
            return tuple(pipeline.get(field) for field in fields)

        expected = Counter(
            identity(pipeline)
            for stage in (plan.get("workflow") or {}).get("stages", [])
            for pipeline in stage.get("pipelines", [])
            if pipeline.get("purpose") == "delivery"
        )
        if expected.total() > 1 and Counter(map(identity, release_outputs(result))) != expected:
            raise TfsPipelineReleaseError("流水线返回的产物与发版计划不一致，无法完成交付")

    def run(
        self, project_name: str, *, required_commits: dict | None = None,
        require_integrity: bool = False, expected_plan_sha256: str = "",
        delivery_definition_id: int | None = None,
    ) -> dict[str, Any]:
        if not settings.tfs_pat:
            raise TfsPipelineReleaseError("未配置 TFS_PAT，无法执行自动发版")
        retry_history: list[dict[str, Any]] = []
        payload: dict[str, Any] | None = None
        for attempt in range(2):
            try:
                with tempfile.TemporaryDirectory(prefix="autodev-release-") as directory:
                    arguments = [
                        "--confirm-run",
                        "--timeout-seconds",
                        str(settings.tfs_pipeline_timeout_seconds),
                    ]
                    if expected_plan_sha256:
                        arguments.extend(["--expected-plan-sha256", expected_plan_sha256])
                    if delivery_definition_id is not None:
                        arguments.extend(["--delivery-definition-id", str(delivery_definition_id), "--package-stage"])
                    if required_commits is not None:
                        context = Path(directory) / "required-commits.json"
                        context.write_text(json.dumps({"commits": required_commits}), encoding="utf-8")
                        arguments.extend(["--required-commits", str(context)])
                    payload = self._invoke(project_name, arguments, require_pat=True,
                                           timeout=settings.tfs_pipeline_timeout_seconds + 90)
                break
            except TfsPipelineReleaseError as exc:
                if attempt or not exc.transient:
                    raise
                retry_history.append(
                    {
                        "buildId": exc.result.get("buildId"),
                        "resultsUrl": exc.result.get("resultsUrl"),
                        "reason": self._diagnostic_summary(exc.diagnostics or str(exc)),
                    }
                )
        if payload is None:
            raise TfsPipelineReleaseError("自动发版未返回执行结果")
        from .release_policy import release_outputs, verified
        try:
            deliveries = release_outputs(payload)
        except ValueError as exc:
            raise TfsPipelineReleaseError(str(exc)) from exc
        if not deliveries:
            raise TfsPipelineReleaseError("流水线未返回交付产物")
        result = dict(deliveries[-1])
        for delivery in deliveries:
            if delivery.get("result") != "succeeded":
                raise TfsPipelineReleaseError(
                    f"自动发版未成功：build {delivery.get('buildId', '—')} / {delivery.get('result', 'unknown')}",
                    result=delivery,
                )
            if (not delivery.get("expectedArtifactFound") or not delivery.get("artifactsUrl")
                    or delivery.get("artifactValid") is False):
                raise TfsPipelineReleaseError("自动发版完成但未找到预期发布产物", result=delivery)
            if require_integrity and not verified(delivery):
                raise TfsPipelineReleaseError("发布包缺少本轮依赖与包内文件校验，不能标记为已交付", result=delivery)
        if retry_history:
            result = {
                **result,
                "retryCount": len(retry_history),
                "retryHistory": retry_history,
            }
        from .deployment_links import enrich_result
        if expected_plan_sha256 or len(deliveries) > 1:
            result = {**result, "deliveries": [enrich_result(delivery) for delivery in deliveries]}
        return enrich_result(result)

    def retry_deployment(self, project_name: str, *, definition_id: int, build_id: int) -> dict[str, Any]:
        result = self._delivery_result(self._invoke(
            project_name, ["--definition-id", str(definition_id), "--build-id", str(build_id), "--deploy-14", "--retry-deployment"],
            require_pat=True, timeout=settings.tfs_pipeline_timeout_seconds + 90,
        ))
        deployment = result.get("deployment14") or {}
        if (result.get("buildId") != build_id or result.get("definitionId") != definition_id
                or result.get("result") != "succeeded" or result.get("expectedArtifactFound") is not True
                or not result.get("artifactsUrl") or deployment.get("eligible") is not True
                or deployment.get("buildId") != build_id
                or deployment.get("status") not in {"deployed", "already-current"}):
            raise TfsPipelineReleaseError("原构建的部署验证尚未通过", result=result)
        from .deployment_links import enrich_result
        return enrich_result(result)

    def _invoke(
        self,
        project_name: str,
        arguments: list[str],
        *,
        require_pat: bool = False,
        timeout: int = 60,
    ) -> dict[str, Any]:
        if not self.script_path.is_file():
            raise TfsPipelineReleaseError(
                f"未安装 tfs-run-pipeline skill：{self.script_path}"
            )
        command = [
            sys.executable,
            str(self.script_path),
            "--project-name",
            self.catalog_name(project_name),
            *arguments,
        ]
        env = sanitized_process_env()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        if require_pat:
            env["TFS_PAT"] = settings.tfs_pat
        if require_pat and self.on_progress:
            completed = capture_progress(
                command, env=env, timeout=timeout, on_output=self.on_progress,
                cancel_check=self.cancel_check, stderr_only=True,
            )
        else:
            completed = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        payload = self._load_payload(decode_output(completed.stdout))
        if completed.returncode:
            result = self._delivery_result(payload) if payload else {}
            diagnostics = decode_output(completed.stderr).strip()
            if result.get("action") == "query-interrupted":
                # Re-running --confirm-run here could enqueue builds a second time.
                raise TfsPipelineReleaseError(
                    result["message"], result=result, diagnostics=diagnostics
                )
            deployment = result.get("deployment14") or {}
            deployment_failure = deployment.get("eligible") and deployment.get("status") not in {"deployed", "already-current"}
            if result.get("result") != "succeeded" and not deployment_failure and not self._is_transient_failure(diagnostics):
                diagnostics = "\n".join(
                    item for item in (diagnostics, self._build_failure_diagnostics(result)) if item
                )
            if deployment_failure:
                details = ["部署失败（" + str(deployment.get("status") or "unknown") + "）",
                           str(deployment.get("reason") or "未返回部署原因")]
                if deployment.get("rollbackError"):
                    details.append("回滚失败：" + str(deployment["rollbackError"]))
                reason = "；".join(details)
                diagnostics = "\n".join(item for item in (diagnostics, reason) if item)
            else:
                reason = self._diagnostic_summary(
                    diagnostics or completed.stdout or "未知错误"
                )
            build_label = f"Build #{result['buildId']}" if result.get("buildId") else "流水线"
            if "--expected-plan-sha256" in arguments and payload:
                result["builds"] = [build for stage in payload.get("stages", []) for build in stage["builds"]]
            raise TfsPipelineReleaseError(
                f"自动发版失败：{build_label}；{reason}",
                transient=bool(result.get("buildId") and result.get("result") == "failed"
                               and not deployment_failure and self._is_transient_failure(diagnostics)),
                result=result,
                diagnostics=diagnostics,
            )
        if payload is None:
            raise TfsPipelineReleaseError("自动发版技能没有返回有效 JSON")
        if not isinstance(payload, dict):
            raise TfsPipelineReleaseError("自动发版技能返回格式不正确")
        return payload

    @staticmethod
    def _load_payload(output: str) -> dict[str, Any] | None:
        try:
            payload = json.loads(output)
        except (json.JSONDecodeError, TypeError):
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _delivery_result(payload: dict[str, Any]) -> dict[str, Any]:
        deliveries = payload.get("deliveries")
        if isinstance(deliveries, list) and deliveries:
            delivery = deliveries[-1]
            if isinstance(delivery, dict):
                return dict(delivery)
        return dict(payload)

    @classmethod
    def _is_transient_failure(cls, diagnostics: str) -> bool:
        normalized = diagnostics.casefold()
        return any(marker in normalized for marker in cls.TRANSIENT_FAILURE_MARKERS)

    @staticmethod
    def _diagnostic_summary(diagnostics: str) -> str:
        lines = [line.strip() for line in diagnostics.splitlines() if line.strip()]
        malformed = [line for line in lines if "malformed \\uxxxx encoding" in line.casefold()]
        errors = [line for line in lines if re.search(r"(?i)(##\[error\]|\[error\]|exception:|校验失败|过期的依赖|无法定位可执行文件)", line)]
        selected = malformed[-1:] or errors[-6:] or lines[-8:]
        summary = "；".join(selected)
        return summary[-1800:] or "未知错误"

    def _build_failure_diagnostics(self, result: dict[str, Any]) -> str:
        build_id = result.get("buildId")
        tfs_project = str(result.get("tfsProject") or "").strip()
        results_url = str(result.get("resultsUrl") or result.get("artifactsUrl") or "").strip()
        if not build_id or not tfs_project or not results_url or not settings.tfs_pat:
            return ""
        try:
            parsed = urlsplit(results_url)
            prefix = parsed.path.split("/_build/", 1)[0].rstrip("/")
            encoded_project = "/" + quote(tfs_project, safe="")
            if prefix.casefold().endswith(encoded_project.casefold()):
                prefix = prefix[: -len(encoded_project)]
            base_url = f"{parsed.scheme}://{parsed.netloc}{prefix}"
            timeline_url = (
                f"{base_url}/{quote(tfs_project, safe='')}/_apis/build/builds/{int(build_id)}"
                "/timeline?api-version=4.1"
            )
            with httpx.Client(
                auth=httpx.BasicAuth("", settings.tfs_pat),
                timeout=30,
                trust_env=False,
            ) as client:
                timeline_response = client.get(timeline_url)
                timeline_response.raise_for_status()
                records = timeline_response.json().get("records", [])
                failed_tasks = [record for record in records if str(record.get("result") or "").casefold() == "failed"
                                and (record.get("type") == "Task" or record.get("issues"))]
                failed_logs = [
                    int((record.get("log") or {}).get("id"))
                    for record in failed_tasks
                    if str(record.get("result") or "").casefold() == "failed"
                    and (record.get("log") or {}).get("id")
                ]
                outputs: list[str] = [str(issue.get("message") or "") for record in failed_tasks
                                      for issue in record.get("issues") or [] if issue.get("type") == "error"]
                for log_id in failed_logs[-4:]:
                    log_url = (
                        f"{base_url}/{quote(tfs_project, safe='')}/_apis/build/builds/{int(build_id)}"
                        f"/logs/{log_id}?api-version=4.1"
                    )
                    log_response = client.get(log_url)
                    log_response.raise_for_status()
                    try:
                        document = log_response.json()
                        lines = document.get("value", []) if isinstance(document, dict) else document
                    except ValueError:
                        lines = log_response.text.splitlines()
                    outputs.append("\n".join(lines)[-6000:])
                return "\n".join(outputs)[-12000:]
        except (ValueError, TypeError, httpx.HTTPError, json.JSONDecodeError):
            return ""
