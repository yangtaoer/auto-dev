"""Credential-free release previews derived from the executor's actual pipeline catalog."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from ..config import ROOT, settings
from . import tfs_pipeline_runner as pipeline
from .companion_repositories import specifications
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


TargetKey = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,96}$")]


class PackageTarget(ReleaseTarget):
    name: str = Field(min_length=1, max_length=160)
    channel: Literal["tfs", "local", "demo"]
    component: str = Field(min_length=1, max_length=120)
    project_key: str = Field(default="", max_length=80)
    pipeline_name: str = Field(default="", max_length=240)


@dataclass(frozen=True)
class LocalRecipe:
    repositories: tuple[tuple[Path, str], ...]
    command: str
    patterns: tuple[str, ...]
    component: str
    workspace_root: bool
    artifact_policy: dict
    boot_jar: bool = False


@dataclass(frozen=True)
class PackageOption:
    target: PackageTarget
    recipe: LocalRecipe | None = None


def _local_option(project, label: str, recipe: LocalRecipe) -> PackageOption:
    policy = {
        "repositories": [(str(path), branch) for path, branch in recipe.repositories],
        "command": recipe.command, "patterns": recipe.patterns, "component": recipe.component,
        "workspace_root": recipe.workspace_root, "artifact_policy": recipe.artifact_policy, "boot_jar": recipe.boot_jar,
    }
    fingerprint = hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
    return PackageOption(PackageTarget(
        sha256=fingerprint, branches=list(dict.fromkeys(branch for _, branch in recipe.repositories)),
        delivery_definitions=[], test_definitions=[], tfs_auto_deploy=False, integrity_required=False,
        name=project["name"], channel="local", component=label, project_key=project["project_key"],
    ), recipe)


def _powershell_script(name: str, arguments: str = "") -> str:
    script = str(ROOT / "local-runner/project-scripts" / name).replace("'", "''")
    encoded = base64.b64encode(f"& '{script}' {arguments}".encode("utf-16-le")).decode("ascii")
    return "pwsh.exe -NoProfile -EncodedCommand " + encoded


def _local_packages(project: dict) -> dict[str, PackageOption]:
    paths = project.get("repository_paths") or [project.get("repository_path")]
    configured = {str(key).casefold(): value for key, value in (project.get("repository_base_branches") or {}).items()}
    repos = {}
    for raw in filter(None, paths):
        path = Path(raw)
        branch = str(configured.get(str(path).casefold()) or configured.get(path.name.casefold())
                     or project.get("base_branch") or "dev").removeprefix("refs/heads/")
        repos[path.name] = (path, branch)
    available = {name: repo for name, repo in repos.items() if (repo[0] / ".git").exists()}
    key = project["project_key"]
    results = {}
    policy = project.get("artifact_policy") or {}
    command = str(project.get("build_command") or "").strip()
    patterns = tuple(project.get("package_patterns") or ())
    if command and patterns and project.get("delivery_mode") in {"local_package", "sichuan_review_local_package"}:
        if key == "network-command-app":
            sides = {"frontend": ("前端", "dcsd-app-ui", "release/ddyxzhyy.zip"),
                     "backend": ("后端", "dcsd-app-starter", "release/dcsd-app-starter*.jar")}
            for component, (label, repo, pattern) in sides.items():
                if repo in available:
                    recipe = LocalRecipe((available[repo],), _powershell_script("network-command-app-package.ps1"),
                                         (pattern,), component, True, policy)
                    results[f"local-{key}-{component}"] = _local_option(project, label, recipe)
        elif repos and len(available) == len(repos):
            closure = tuple(available.values())
            split_scripts = {"aba-self-developed": "aba-package.ps1", "bazhong-self-developed": "bazhong-package.ps1"}
            if key in split_scripts and len(closure) == 1:
                command = _powershell_script(split_scripts[key])
                for component, label in (("frontend", "前端"), ("backend", "后端")):
                    recipe = LocalRecipe(closure, command, patterns, component, False, policy)
                    results[f"local-{key}-{component}"] = _local_option(project, label, recipe)
            else:
                recipe = LocalRecipe(closure, command, patterns, "all", len(closure) > 1, policy)
                results[f"local-{key}"] = _local_option(project, "整包", recipe)
    for spec in specifications(project):
        repo = available.get(spec["name"])
        profile = str(spec.get("maven_profile") or "")
        branch = str(spec.get("target_branch") or "")
        if not repo or repo[1] != branch or (profile and not re.fullmatch(r"[a-zA-Z0-9_.-]+", profile)):
            continue
        script = _powershell_script("interface-package.ps1", f"-MavenProfile '{profile}'")
        recipe = LocalRecipe((repo,), script, ("target/*.jar",), "companion", False, policy, boot_jar=True)
        identifier = hashlib.sha256(f"{key}:{spec['name']}:{branch}".encode()).hexdigest()[:24]
        results[f"local-interface-{identifier}"] = _local_option(project, spec["module"], recipe)
    return results


def package_inventory(projects: list[dict]) -> dict[str, PackageOption]:
    """Enumerate delivery definitions and available local recipes, including catalog-only systems."""
    options = {}
    adapter = TfsPipelineReleaseService()
    base_url = os.getenv("TFS_BASE_URL", pipeline.DEFAULT_BASE_URL)
    try:
        catalog = pipeline.load_json(pipeline.default_catalog_path())
    except (OSError, ValueError):
        catalog = {}
    presets = {}
    for project in projects:
        if not project.get("simulation_mode", True):
            if project.get("enabled", True):
                options.update(_local_packages(project))
            try:
                configured = pipeline.resolve_project(catalog, adapter.catalog_name(project["name"]))
                presets[configured["standardName"]] = project
            except ValueError:
                pass
        elif project.get("enabled", True) and settings.seed_demo:
            plan = build_targets([project])[project["project_key"]]
            options[f"demo-{project['project_key']}"] = PackageOption(PackageTarget(
                **plan, name=project["name"], component="演示", channel="demo", project_key=project["project_key"],
            ))
    if not settings.tfs_pat:
        return options
    for configured in catalog.get("projects", []):
        name = configured["standardName"]
        current = presets.get(name, {})
        if not current.get("enabled", True):
            continue
        for definition in configured.get("pipelines") or []:
            if definition.get("purpose") != "delivery":
                continue
            try:
                definition_id = int(definition["definitionId"])
                selected = pipeline.delivery_workflow(configured, definition_id)
                plans = pipeline.configured_plans(configured, selected, base_url)
                delivery = next(p for p in plans if p["definitionId"] == definition_id)
                deployments = pipeline.test_environment_targets(configured, [delivery])
                fingerprint = pipeline.workflow_fingerprint(configured, plans, base_url, deployments)
                identifier = hashlib.sha256(f"{name}:{delivery['tfsProject']}:{definition_id}".encode()).hexdigest()[:24]
                component = {"backend": "后端", "frontend": "前端"}.get(
                    str(delivery.get("deliverable") or "").casefold(), "整包",
                )
                options[f"tfs-{identifier}"] = PackageOption(PackageTarget(
                    sha256=fingerprint, name=name, channel="tfs", component=component,
                    project_key=current.get("project_key", ""), pipeline_name=delivery["pipelineName"],
                    branches=list(dict.fromkeys(p["sourceBranch"].removeprefix("refs/heads/") for p in plans)),
                    delivery_definitions=[definition_id], test_definitions=list(deployments),
                    tfs_auto_deploy=_has_automatic_deployment(delivery),
                    integrity_required=bool(configured.get("releaseIntegrity")),
                ))
            except (KeyError, StopIteration, TypeError, ValueError):
                logger.warning("无法读取发版流水线 %s / %s", name, definition.get("definitionId"))
    return options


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
