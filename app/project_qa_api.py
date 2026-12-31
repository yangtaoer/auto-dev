"""HTTP entry points for project Q&A and its authenticated runner."""

from __future__ import annotations

import json
import re
from typing import Annotated, Literal
from urllib.parse import quote, urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from starlette.concurrency import run_in_threadpool

from .config import settings
from .db import get_session_user, public_user
from .main import current_user, learning_call, runner_auth, templates
from .services import project_qa, project_qa_evidence, project_qa_material as material, ui_preferences


router = APIRouter()
Actor = Annotated[dict, Depends(current_user)]
PRIVATE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def return_query(request: Request) -> str:
    """Allow only the chat's project key and conversation UUID in login links."""
    params = {}
    project = request.query_params.get("project", "")
    if re.fullmatch(r"[\w.-]{1,96}", project):
        params["project"] = project
    conversation = request.query_params.get("conversation", "")
    if conversation:
        try:
            params["conversation"] = str(UUID(conversation))
        except ValueError:
            pass
    return urlencode(params)


class CreateConversation(BaseModel, extra="forbid"):
    id: UUID
    project_key: str = Field(default="", max_length=96)


class CreateGroup(BaseModel, extra="forbid"):
    name: str = Field(min_length=1, max_length=48)


class EditConversation(BaseModel, extra="forbid"):
    title: str = Field(min_length=1, max_length=100)
    group_id: UUID | None = None


class SendTurn(BaseModel, extra="forbid"):
    id: UUID
    question: str = Field(default="", max_length=12_000)
    project_key: str = Field(default="", max_length=96)
    assets: list[UUID] = Field(default_factory=list, max_length=material.MAX_INPUTS)
    imagegen: bool = False


class TurnAction(BaseModel, extra="forbid"):
    action: Literal["stop", "retry"]
    attempt: int = Field(ge=1)


class RunnerIdentity(BaseModel, extra="forbid"):
    runner_id: str = Field(min_length=1, max_length=100)


class LocalSource(BaseModel, extra="forbid"):
    number: int = Field(ge=1, le=99)
    kind: Literal["codex", "file", "skill", "database"]
    title: str = Field(min_length=1, max_length=240)
    locator: str = Field(default="", max_length=520)
    body: str = Field(max_length=3200)


LocalSources = Annotated[list[LocalSource], Field(max_length=24)]


class RunnerUpdate(RunnerIdentity):
    claim_token: str = Field(min_length=1, max_length=100)
    status: Literal["running", "completed", "failed", "stopped"] = "running"
    progress: str = Field(default="", max_length=240)
    answer: str | None = Field(default=None, max_length=32_000)
    error: str = Field(default="", max_length=400)
    local_sources: LocalSources | None = None


@router.get("/project-qa", response_class=HTMLResponse)
def page(request: Request):
    user = get_session_user(request.cookies.get("autodev_session"))
    if not user:
        query = return_query(request)
        return RedirectResponse("/login?project_qa=1" + ("&" + query if query else ""), status_code=303)
    return render_workspace(request, user)


def render_workspace(request: Request, user: dict, *, mobile: bool = False):
    from . import access
    access.require(user,"project-qa")
    if request.query_params.get("review")=="1" and user["role"]=="admin":
        access.require(user,"qa-review")
    appearance = ui_preferences.get(user["id"])
    theme_id = appearance["theme_id"]
    return templates.TemplateResponse(
        request, "project-qa.html",
        {
            "user": public_user(user), "app_version": settings.runner_version,
            "mobile_workspace": "qa" if mobile else "",
            "local_knowledge": project_qa_evidence.may_use_local(user),
            "appearance": appearance, "appearance_style": ui_preferences.style(theme_id, user["id"]),
            "appearance_theme": ui_preferences.theme(theme_id, user["id"]),
            "max_files": material.MAX_INPUTS, "max_bytes": material.MAX_FILE_BYTES,
            "image_accept": ",".join(material.IMAGE_TYPES),
            "document_accept": ",".join([".pdf", *material.OFFICE_TYPES, *sorted(material.TEXT_TYPES)]),
        },
        headers={**PRIVATE, "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"} if mobile else PRIVATE,
    )


@router.get("/api/project-qa/conversations")
def conversations(actor: Actor, response: Response,
                  search: Annotated[str, Query(max_length=140)] = "",
                  offset: Annotated[int, Query(ge=0)] = 0):
    response.headers.update(PRIVATE)
    return project_qa.list_conversations(actor, search, offset)


@router.get("/api/project-qa/review/conversations")
def review_conversations(actor: Actor, response: Response,
                         owner_id: Annotated[int | None, Query(gt=0)] = None,
                         search: Annotated[str, Query(max_length=140)] = "",
                         offset: Annotated[int, Query(ge=0)] = 0):
    response.headers.update(PRIVATE)
    return learning_call(project_qa.review_conversations, actor, owner_id, search, offset)


@router.get("/api/project-qa/review/conversations/{identifier}")
def review_detail(identifier: UUID, actor: Actor, response: Response):
    response.headers.update(PRIVATE)
    return learning_call(project_qa.review_detail, str(identifier), actor)


@router.post("/api/project-qa/conversations", status_code=201)
def create(payload: CreateConversation, actor: Actor):
    from . import audit
    audit.note(object=("conversation",str(payload.id)))
    return {"conversation": learning_call(project_qa.create_conversation, str(payload.id), actor, payload.project_key)}


@router.post("/api/project-qa/groups", status_code=201)
def create_group(payload: CreateGroup, actor: Actor):
    return {"group": learning_call(project_qa.create_group, actor, payload.name)}


@router.patch("/api/project-qa/conversations/{identifier}")
def edit(identifier: UUID, payload: EditConversation, actor: Actor):
    group_id = str(payload.group_id) if payload.group_id else None
    return {"conversation": learning_call(project_qa.edit_conversation, str(identifier), actor, payload.title, group_id)}


@router.get("/api/project-qa/conversations/{identifier}")
def detail(identifier: UUID, actor: Actor, response: Response):
    response.headers.update(PRIVATE)
    return learning_call(project_qa.conversation_detail, str(identifier), actor)


@router.post("/api/project-qa/conversations/{identifier}/turns", status_code=201)
async def send(identifier: UUID, payload: SendTurn, actor: Actor):
    turn = await run_in_threadpool(
        learning_call, project_qa.queue, str(identifier), actor, identifier=str(payload.id), question=payload.question,
        project_key=payload.project_key, asset_ids=[str(asset) for asset in payload.assets], imagegen=payload.imagegen,
    )
    return queued_response(turn)


def queued_response(turn):
    if turn["status"] == "queued":
        from .intake_api import wake_runner
        wake_runner(settings.runner_id)
    return {"turn": turn}


@router.post("/api/project-qa/conversations/{identifier}/turns/{turn_id}/actions")
async def action(identifier: UUID, turn_id: UUID, payload: TurnAction, actor: Actor):
    turn = await run_in_threadpool(
        learning_call, project_qa.action, str(identifier), actor, str(turn_id), payload.action, payload.attempt,
    )
    return queued_response(turn)


@router.put("/api/project-qa/conversations/{identifier}/assets/{asset_id}", status_code=201)
async def upload(identifier: UUID, asset_id: UUID, file: Annotated[UploadFile, File()], actor: Actor):
    raw = await file.read(material.MAX_FILE_BYTES + 1)
    return {"asset": await run_in_threadpool(
        learning_call, project_qa.upload, str(identifier), actor, str(asset_id), raw, file.filename or "",
    )}


@router.delete("/api/project-qa/conversations/{identifier}/assets/{asset_id}", status_code=204)
def remove(identifier: UUID, asset_id: UUID, actor: Actor):
    learning_call(project_qa.remove_upload, str(identifier), actor, str(asset_id))
    return Response(status_code=204)


@router.get("/api/project-qa/conversations/{identifier}/assets/{asset_id}/preview")
def preview(identifier: UUID, asset_id: UUID, actor: Actor, response: Response, review: bool = False):
    response.headers.update(PRIVATE)
    asset = learning_call(project_qa.user_asset, str(identifier), actor, str(asset_id), review=review)
    return {"text": asset["preview"], "note": asset["preview_note"]}


@router.get("/api/project-qa/conversations/{identifier}/assets/{asset_id}")
def media(identifier: UUID, asset_id: UUID, actor: Actor, download: bool = False, review: bool = False):
    asset = learning_call(project_qa.user_asset, str(identifier), actor, str(asset_id), content=True, review=review)
    disposition = "inline" if not download and asset["mime"] in material.IMAGE_TYPES.values() else "attachment"
    return Response(asset["content"], media_type=asset["mime"], headers={
        **PRIVATE, "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(asset['filename'], safe='')}",
    })


@router.post("/api/runner/project-qa/claim", dependencies=[Depends(runner_auth)])
def claim(payload: RunnerIdentity):
    return {"job": learning_call(project_qa.claim, payload.runner_id)}


@router.patch("/api/runner/project-qa/{turn_id}", dependencies=[Depends(runner_auth)])
def update(turn_id: UUID, payload: RunnerUpdate):
    return learning_call(
        project_qa.runner_update, str(turn_id), payload.runner_id, payload.claim_token,
        status=payload.status, progress=payload.progress, answer=payload.answer, error=payload.error,
        local_sources=[item.model_dump() for item in payload.local_sources] if payload.local_sources else None,
    )


@router.get("/api/runner/project-qa/{turn_id}/assets/{asset_id}", dependencies=[Depends(runner_auth)])
def runner_image(turn_id: UUID, asset_id: UUID, runner_id: str, claim_token: str):
    asset = learning_call(project_qa.runner_asset, str(turn_id), runner_id, claim_token, str(asset_id))
    return Response(asset["content"], media_type=asset["mime"], headers=PRIVATE)


@router.post("/api/runner/project-qa/{turn_id}/complete-image", dependencies=[Depends(runner_auth)])
async def complete_image(turn_id: UUID, runner_id: Annotated[str, Form(max_length=100)],
                         claim_token: Annotated[str, Form(max_length=100)],
                         answer: Annotated[str, Form(max_length=32_000)], file: Annotated[UploadFile, File()],
                         local_sources: Annotated[str, Form(max_length=115_000)] = ""):
    raw = await file.read(material.MAX_FILE_BYTES + 1)
    try:
        sources = TypeAdapter(LocalSources).validate_python(json.loads(local_sources)) if local_sources else []
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail="本机资料引用无效。") from exc
    return await run_in_threadpool(
        learning_call, project_qa.runner_update, str(turn_id), runner_id, claim_token,
        status="completed", answer=answer, image=raw, local_sources=[item.model_dump() for item in sources],
    )
