"""Credential-free release previews derived from the executor's actual pipeline catalog."""
from __future__ import annotations

import hashlib
import logging
import os
from typing import Annotated

from pydantic import BaseModel, Field

from ..config import settings
from . import tfs_pipeline_runner as pipeline
from .deployment_links import registry
from .pipeline_release import TfsPipelineReleaseService


logger = logging.getLogger("autodev.system_release")
PlanFingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Branch = Annotated[str, Field(min_length=1, max_length=200)]
DefinitionId = Annotated[int, Field(gt=0)]


class ReleaseTarget(BaseModel, extra="forbid"):
    sha256: PlanFingerprint
    branches: list[Branch] = Field(min_length=1, max_length=32)
    delivery_definitions: list[DefinitionId] = Field(max_length=32)
    test_definitions: list[DefinitionId] = Field(max_length=32)
    tfs_auto_deploy: bool
    integrity_required: bool


def build_targets(projects: list[dict]) -> dict[str, dict]:
    catalog = {}
    if any(project.get("enabled", True) and not project.get("simulation_mode", True) for project in projects):
        try:
            catalog = pipeline.load_json(pipeline.default_catalog_path())
        except (OSError, ValueError):
            logger.warning("发版项目目录暂不可用")
    adapter = TfsPipelineReleaseService()
    base_url = os.getenv("TFS_BASE_URL", pipeline.DEFAULT_BASE_URL)
    targets = {}
    for project in projects:
        if not project.get("enabled", True):
            continue
        if project.get("simulation_mode", True):
            if settings.seed_demo:
                branch = str(project.get("base_branch") or "dev").strip().removeprefix("refs/heads/") or "dev"
                token = hashlib.sha256(f"simulation:{project['project_key']}:{branch}".encode("utf-8")).hexdigest()
                targets[project["project_key"]] = ReleaseTarget(
                    sha256=token, branches=[branch], delivery_definitions=[], test_definitions=[],
                    tfs_auto_deploy=False, integrity_required=False,
                ).model_dump()
            continue
        if str(project.get("tfs_collection_url") or "").rstrip("/").casefold() != base_url.rstrip("/").casefold():
            continue
        try:
            configured = pipeline.resolve_project(catalog, adapter.catalog_name(project["name"]))
            plans = pipeline.configured_plans(configured, pipeline.resolve_pipelines(configured, None), base_url)
            deliveries = [plan for plan in plans if plan["purpose"] == "delivery"]
            if not deliveries:
                continue
            test_targets = pipeline.test_environment_targets(configured, deliveries)
            targets[project["project_key"]] = ReleaseTarget(
                sha256=pipeline.workflow_fingerprint(configured, plans, base_url, test_targets),
                branches=list(dict.fromkeys(plan["sourceBranch"].removeprefix("refs/heads/") for plan in plans)),
                delivery_definitions=[plan["definitionId"] for plan in deliveries],
                test_definitions=list(test_targets),
                tfs_auto_deploy=any(_has_automatic_deployment(plan) for plan in deliveries),
                integrity_required=bool(configured.get("releaseIntegrity")),
            ).model_dump()
        except (KeyError, TypeError, ValueError):
            # Other enabled AutoDev projects can use local packaging rather than a system release pipeline.
            continue
    return targets


def _has_automatic_deployment(plan: dict) -> bool:
    audit = plan.get("deploymentAudit")
    if isinstance(audit, dict):
        return audit.get("status") == "linked-releases-found" and any(
            release.get("automaticTrigger") is True
            and any(env.get("automaticApproval") is True for env in release.get("environments", []))
            for release in audit.get("releases", [])
        )
    return any(
        definition["definitionId"] == plan["definitionId"] and definition["tfsProject"] == plan["tfsProject"]
        for definition in registry()["pipelines"]
    )
