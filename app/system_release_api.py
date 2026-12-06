"""Authenticated endpoints for the system release workspace and its executor."""
from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .main import current_user, learning_call, runner_auth
from .services import system_release
from .services.system_release_catalog import PlanFingerprint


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


class ClaimInput(BaseModel, extra="forbid"):
    runner_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{2,80}$")
    claim_token: UUID


class UpdateInput(ClaimInput):
    status: Literal["running", "succeeded", "failed", "interrupted"] = "running"
    stage: Literal["build", "verify", "deploy"] | None = None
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
    return {"release": learning_call(
        system_release.queue, actor, str(payload.id), payload.project_id, payload.plan_sha256,
    )}


@router.post("/api/runner/system-releases/claim", dependencies=[Depends(runner_auth)])
def claim(payload: ClaimInput, request: Request) -> dict:
    _verify_runner(request, payload.runner_id)
    return {"job": learning_call(system_release.claim, payload.runner_id, str(payload.claim_token))}


@router.patch("/api/runner/system-releases/{release_id}", dependencies=[Depends(runner_auth)])
def update(release_id: UUID, payload: UpdateInput, request: Request) -> dict:
    _verify_runner(request, payload.runner_id)
    fields = payload.model_dump(exclude={"runner_id", "claim_token"})
    return learning_call(system_release.update, str(release_id), payload.runner_id, str(payload.claim_token), **fields)
