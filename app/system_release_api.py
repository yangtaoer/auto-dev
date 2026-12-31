"""Authenticated endpoints for the system release workspace and its executor."""
from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import audit
from .main import current_user, learning_call, runner_auth
from .services import system_release
from .services.system_release_catalog import PlanFingerprint, TargetKey


router = APIRouter()


def release_actor(user: Annotated[dict, Depends(current_user)]) -> dict:
    if user["role"] not in {"pm", "admin"}:
        raise HTTPException(status_code=403, detail="系统发版仅向项目经理和管理员开放")
    return user


Actor = Annotated[dict, Depends(release_actor)]


class ReleaseInput(BaseModel, extra="forbid"):
    id: UUID
    project_id: int = Field(gt=0)
    plan_sha256: PlanFingerprint


class PackagePick(BaseModel, extra="forbid"):
    target_key: TargetKey
    runner_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{2,80}$")
    plan_sha256: PlanFingerprint


class BatchInput(BaseModel, extra="forbid"):
    id: UUID
    targets: list[PackagePick] = Field(min_length=1, max_length=500)


class ClaimInput(BaseModel, extra="forbid"):
    runner_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{2,80}$")
    claim_token: UUID
    supports_packages: bool = False


class UpdateInput(ClaimInput):
    status: Literal["running", "succeeded", "failed", "interrupted"] = "running"
    stage: Literal["build", "verify", "upload", "deploy"] | None = None
    message: str = Field(default="", max_length=440)
    error: str = Field(default="", max_length=1600)
    result: dict[str, Any] = Field(default_factory=dict)


def _verify_runner(request: Request, runner_id: str) -> None:
    if request.headers.get("X-AutoDev-Runner-Id") != runner_id:
        raise HTTPException(status_code=403, detail="执行器身份不匹配")


@router.get("/api/system-releases")
def workspace(actor: Actor, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return learning_call(system_release.workspace, actor)


@router.get("/api/system-releases/{release_id}")
def detail(release_id: UUID, actor: Actor, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {"release": learning_call(system_release.detail, actor, str(release_id))}


@router.post("/api/system-releases", status_code=201)
def queue(payload: ReleaseInput, actor: Actor) -> dict:
    audit.note(object=("release", str(payload.id)),subject=f"项目 #{payload.project_id}")
    return {"release": learning_call(
        system_release.queue, actor, str(payload.id), payload.project_id, payload.plan_sha256,
    )}


@router.post("/api/system-releases/batches", status_code=201)
def queue_batch(payload: BatchInput, actor: Actor) -> dict:
    audit.note(object=("release_batch",str(payload.id)),subject=f"{len(payload.targets)} 个打包目标")
    return learning_call(system_release.queue_batch, actor, str(payload.id), [pick.model_dump() for pick in payload.targets])


@router.post("/api/runner/system-releases/claim", dependencies=[Depends(runner_auth)])
def claim(payload: ClaimInput, request: Request) -> dict:
    _verify_runner(request, payload.runner_id)
    return {"job": learning_call(system_release.claim, payload.runner_id, str(payload.claim_token),
                                 supports_packages=payload.supports_packages)}


@router.patch("/api/runner/system-releases/{release_id}", dependencies=[Depends(runner_auth)])
def update(release_id: UUID, payload: UpdateInput, request: Request) -> dict:
    _verify_runner(request, payload.runner_id)
    fields = payload.model_dump(exclude={"runner_id", "claim_token", "supports_packages"})
    return learning_call(system_release.update, str(release_id), payload.runner_id, str(payload.claim_token), **fields)
