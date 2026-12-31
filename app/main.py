from __future__ import annotations

import json
import html
import hmac
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Cookie, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field, field_validator

from .config import ROOT, settings
from .db import (
    create_delivery_request,
    create_joint_delivery_requests,
    create_request_intake,
    claim_request_intake,
    add_artifact,
    add_event,
    create_session,
    remember_session,
    delete_session,
    get_session_user,
    init_db,
    json_value,
    project_for_api,
    prior_request_history,
    public_user,
    queue_task_start_email,
    replace_user_emails,
    request_detail,
    request_intake_detail,
    row,
    rows,
    transaction,
    update_request,
    update_step,
    utc_now,
)
from .domain import (
    DEFAULT_DELIVERY_OPTIONS,
    DELIVERY_MODE_LABELS,
    DeliveryMode,
    PIPELINE_STEPS,
    TERMINAL_STATUSES,
    RunStatus,
    TaskType,
    TASK_TYPE_LABELS,
    status_label,
    visible_delivery_artifacts,
)
from .orchestrator import worker
from .live_stream import live_codex_streams
from .security import hash_password, verify_password
from .services.artifact_content import (
    ArtifactContentError, decode_artifact_text, read_oss_artifact, read_text_preview, text_artifact_previewable,
)
from .services.artifact_contract import changed_asset_kind
from .services.delivery import ArtifactService, Mailer
from .services.delivery_sql import JOINT_SQL_BUNDLE_NAME, delivery_script_problem, prefer_consolidated_sql
from .services.blocker_summary import summarize_blocker
from .services import task_execution, task_start_mail
from .services.tfs import TfsClient, recoverable_preflight_failure
from .services import official_assets, windows_distribution, voice, live_voice
from .services import business_logic_diagrams, project_learning, model_settings, release_coordination, stage_recovery, task_controls, task_workbench, request_followups, ui_preferences, ui_media
from .services.system_release_catalog import PackageTarget, ReleaseTarget, TargetKey


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    if settings.environment == "production" and not settings.runner_token:
        raise RuntimeError("生产环境必须通过 AUTODEV_RUNNER_TOKEN_FILE 配置本机执行器令牌")
    if settings.worker_enabled:
        worker.start()
    try:
        from .services import daily_scheduler
        with task_start_mail.dispatching(), daily_scheduler.dispatching():
            yield
    finally:
        worker.stop()


app = FastAPI(
    title="AutoDev · 自主研发交付",
    version="1.0-Beta.128",
    lifespan=lifespan,
    docs_url=None if settings.environment == "production" else "/docs",
    redoc_url=None if settings.environment == "production" else "/redoc",
    openapi_url=None if settings.environment == "production" else "/openapi.json",
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
from . import access, audit

templates = Jinja2Templates(directory=ROOT / "app" / "templates")
templates.env.globals.update(allowed=access.allowed, ui_media_url=ui_media.url, ui_media_bundle=ui_media.bundle)
OFFICIAL_SITE = ROOT / "app" / "official_site"
_official_catalog = json.loads((OFFICIAL_SITE / "releases.json").read_text(encoding="utf-8"))
OFFICIAL_DOCUMENT = official_assets.document(OFFICIAL_SITE, settings.ui_media_enabled)
OFFICIAL_PACKAGES = {**_official_catalog["archive"], **_official_catalog["packages"]}


@app.middleware("http")
async def measure_read(request: Request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    path = request.url.path
    if path.startswith(("/api/mobile/", "/api/desktop/", "/api/voice", "/api/admin/voice-settings")) or path in {"/", "/login", "/requirements", "/project-qa"}:
        response.headers["Cache-Control"] = "no-store"
    if path.startswith("/official/"):
        if path in {"/official/", "/official/index.html", "/official/releases.json"}:
            # Revalidate the entry document before selecting its versioned front-end modules.
            response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = OFFICIAL_DOCUMENT.csp
    if request.method == "GET" and (path.startswith("/api/") or path == "/"):
        timing = f"app;dur={(time.perf_counter()-started)*1000:.2f}"
        cache = response.headers.get("X-AutoDev-Cache")
        response.headers["Server-Timing"] = f'{timing}, redis;desc="{cache}"' if cache else timing
    if (path.startswith("/static/") and response.status_code in {200, 304}
            and request.query_params.get("v") == app.version):
        response.headers["Cache-Control"] = "public,max-age=31536000,immutable"
    return response


app.add_middleware(audit.AuditMiddleware)


class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


class DesktopLogin(LoginInput):
    remember: bool


class AppearanceInput(BaseModel, extra="forbid"):
    theme_id: str = Field(min_length=1, max_length=64)
    font_size: Literal["normal", "large"] = "normal"
    density: Literal["compact", "comfortable"] = "compact"
    motion: Literal["full", "reduced", "static"] = "full"


class UserInput(BaseModel):
    username: str = Field(pattern=r"^[a-zA-Z0-9_.-]{2,40}$")
    display_name: str = Field(min_length=1, max_length=80)
    email: str | None = None
    emails: list[str] = Field(default_factory=list)
    password: str = Field(min_length=8, max_length=200)
    role: str = Field(pattern=r"^(admin|pm)$")
    active: bool = True
    qa_local_access: bool = False


class UserUpdateInput(BaseModel):
    username: str = Field(pattern=r"^[a-zA-Z0-9_.-]{2,40}$")
    display_name: str = Field(min_length=1, max_length=80)
    email: str | None = None
    emails: list[str] = Field(default_factory=list)
    password: str | None = Field(default=None, min_length=8, max_length=200)
    role: str = Field(pattern=r"^(admin|pm)$")
    active: bool = True
    qa_local_access: bool | None = None


class ProjectInput(BaseModel):
    project_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{2,60}$")
    name: str = Field(min_length=2, max_length=100)
    enabled: bool = True
    simulation_mode: bool = True
    delivery_mode: DeliveryMode
    allow_requirement_override: bool = False
    tfs_collection_url: str
    tfs_project: str
    tfs_area_path: str = ""
    reviewer_name: str = ""
    routing_title_keywords: list[str] = Field(default_factory=list, max_length=30)
    allowed_work_item_types: list[str] = ["用户情景"]
    allowed_states: list[str] = ["已评审"]
    repository_path: str = ""
    repository_paths: list[str] = Field(default_factory=list, max_length=30)
    repository_tfs_paths: dict[str, str] = Field(default_factory=dict)
    base_branch: str = "dev"
    repository_base_branches: dict[str, str] = Field(default_factory=dict)
    verification_command: str = ""
    development_instructions: str = Field(default="", max_length=12000)
    repository_expectations: dict[str, str] = Field(default_factory=dict)
    quality_profile: dict[str, Any] = Field(default_factory=dict)
    artifact_policy: dict[str, Any] = Field(default_factory=dict)
    build_command: str = ""
    package_patterns: list[str] = []
    sql_patterns: list[str] = ["*.sql", "**/*.sql"]
    config_patterns: list[str] = ["**/*.yml", "**/*.yaml", "**/*.properties", "**/*.conf", "**/*.ini", "**/*.cfg",
                                "**/*config*.xml", "**/application*.xml", "**/config/*.js", "**/config/*.json",
                                "**/*.template", "**/*.example", "deploy/*.sh", "deploy/*.ps1"]
    protected_patterns: list[str] = ["**/common/**", "**/shared/**", "**/production/**"]
    notification_cc: str = ""
    runner_id: str = Field(default="yangtao-pc", pattern=r"^[a-zA-Z0-9_.-]{2,80}$")

    @field_validator("tfs_collection_url")
    @classmethod
    def validate_tfs_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("TFS 地址必须以 http:// 或 https:// 开头")
        return value.rstrip("/")


class DeliveryRequestInput(BaseModel):
    project_id: int | None = None
    work_item_id: int = Field(gt=0)
    delivery_mode: DeliveryMode | None = None
    notification_emails: list[str] = Field(default_factory=list)
    delivery_options: list[Literal["merge_screenshot", "license_request", "auto_release"]] = Field(
        default_factory=lambda: list(DEFAULT_DELIVERY_OPTIONS), max_length=3
    )
    task_type: Literal["development", "analysis"] = TaskType.DEVELOPMENT.value

    @field_validator("delivery_options")
    @classmethod
    def unique_delivery_options(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(values))


class SupplementAnswerInput(BaseModel):
    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_.-]+$")
    answer: str = Field(min_length=1, max_length=6000)


class SupplementInput(BaseModel):
    answers: list[SupplementAnswerInput] = Field(min_length=1, max_length=30)


class ContinueRequestInput(BaseModel):
    prompt: str = Field(default="", max_length=6000)


class FollowupInput(BaseModel):
    question: str = Field(min_length=1, max_length=6000)
    idempotency_key: str = Field(min_length=8, max_length=120)


class FollowupResultInput(BaseModel):
    runner_id: str = Field(min_length=2, max_length=80)
    claim_token: str = Field(min_length=8, max_length=100)
    status: Literal["running", "completed", "failed"] = "running"
    answer: str = Field(default="", max_length=100000)
    progress: str = Field(default="", max_length=1000)
    error_message: str = Field(default="", max_length=3000)
    thread_id: str = Field(default="", max_length=100)


class AcceptancePreviewInput(BaseModel):
    text: str = Field(min_length=1, max_length=12000)


class AcceptanceItemInput(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    status: Literal["passed", "failed", "unverified"]
    actual: str = Field(default="", max_length=4000)
    expected: str = Field(default="", max_length=4000)
    note: str = Field(default="", max_length=4000)


class AcceptanceFeedbackInput(BaseModel):
    items: list[AcceptanceItemInput] = Field(default_factory=list, max_length=100)
    overall_status: Literal["passed", "failed"] | None = None
    failed_item_ids: list[str] = Field(default_factory=list, max_length=100)
    raw_feedback: str = Field(default="", max_length=12000)
    tested_version: str = Field(default="", max_length=300)
    environment: str = Field(default="", max_length=1000)
    idempotency_key: str = Field(min_length=8, max_length=120)
    expected_latest_feedback_id: int = Field(ge=0)


class AcceptanceRepairInput(BaseModel):
    feedback_id: int | None = Field(default=None, gt=0)
    idempotency_key: str = Field(min_length=8, max_length=120)


class AcceptanceAssigneeInput(BaseModel):
    user_id: int = Field(gt=0)


class ExperienceStatusInput(BaseModel):
    status: Literal["candidate", "verified", "deprecated"]
    reason: str = Field(min_length=1, max_length=4000)


class RunnerAcceptanceInput(BaseModel):
    criteria: str | list[dict[str, Any]] = Field(default="")
    revision: int | None = Field(default=None, ge=0)
    source: str = Field(default="requirement", max_length=80)


class RunnerExperienceSearchInput(BaseModel):
    project_key: str = Field(min_length=1, max_length=80)
    work_item_id: int = Field(gt=0)
    query: str = Field(default="", max_length=12000)
    request_id: str = Field(default="", max_length=80)
    limit: int = Field(default=5, ge=1, le=10)


class RunnerProjectSync(BaseModel):
    runner_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{2,80}$")
    projects: list[ProjectInput] = Field(max_length=200)


class RunnerIntakeRoute(BaseModel):
    runner_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{2,80}$")
    project_key: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{2,60}$")
    project_keys: list[str] = Field(default_factory=list, min_length=0, max_length=5)
    classification: list[dict[str, Any]] = Field(default_factory=list, max_length=5)
    work_item_title: str = Field(default="", max_length=500)
    error_message: str = Field(default="", max_length=2000)


class RunnerIdentity(BaseModel):
    runner_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{2,80}$")


class RunnerHeartbeat(RunnerIdentity):
    execution_session_id: str = Field(default="", max_length=80, pattern=r"^[a-zA-Z0-9_-]*$")
    hostname: str = Field(default="", max_length=200)
    version: str = Field(default="", max_length=80)
    state: str = Field(default="idle", max_length=40)
    current_request_id: str | None = None
    current_request_ids: list[str] = Field(default_factory=list)
    max_concurrency: int | None = Field(default=None, ge=1)
    codex_usage: dict[str, Any] = Field(default_factory=dict)
    system_release_targets: dict[str, ReleaseTarget] = Field(default_factory=dict, max_length=200)
    system_package_targets: dict[TargetKey, PackageTarget] = Field(default_factory=dict, max_length=500)


class RunnerRequestUpdate(BaseModel):
    fields: dict[str, Any]


class RunnerVerifiedRelease(BaseModel):
    result: dict[str, Any]


class RunnerWorkflowRelease(BaseModel):
    result: dict[str, Any]
    batch_id: str = Field(default="", max_length=80)


class RunnerStepUpdate(BaseModel):
    status: str = Field(pattern=r"^(pending|running|completed|failed|skipped)$")
    message: str = Field(default="", max_length=2000)


class RunnerEventInput(BaseModel):
    event_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    event_type: str = Field(min_length=1, max_length=120)
    message: str = Field(max_length=2000)
    level: str = Field(default="info", pattern=r"^(info|warning|error)$")
    metadata: dict[str, Any] = Field(default_factory=dict)


class RunnerNotifyInput(BaseModel):
    action_required: bool = False
    terminal: bool = False


class RunnerTestEmailInput(BaseModel):
    recipient: str = Field(min_length=5, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class LiveCodexEvent(BaseModel):
    kind: str = Field(default="status", pattern=r"^(assistant|reasoning|command|file|plan|status)$")
    content: str = Field(max_length=12000)
    group: str = Field(default="", max_length=160)
    delta: bool = False
    format: str = Field(default="plain", pattern=r"^(plain|markdown)$")


class RunnerLiveCodexEvents(BaseModel):
    events: list[LiveCodexEvent] = Field(max_length=100)


def current_user(request: Request, autodev_session: Annotated[str | None, Cookie()] = None) -> dict[str, Any]:
    user = get_session_user(autodev_session)
    if not user:
        raise HTTPException(status_code=401, detail="请先登录")
    access.enforce(user, request)
    return user


def admin_user(user: Annotated[dict, Depends(current_user)]) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def runner_auth(request: Request, authorization: Annotated[str | None, Header()] = None) -> None:
    expected = f"Bearer {settings.runner_token}"
    if not settings.runner_token or not authorization or not hmac.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="本机执行器令牌无效")
    if request.url.path != '/api/runner/heartbeat':
        session = request.headers.get('X-AutoDev-Execution-Session')
        runner_id = request.headers.get('X-AutoDev-Runner-Id')
        if session and runner_id:
            runner = row('SELECT detail FROM runners WHERE runner_id=?', (runner_id,))
            current_session = json_value((runner or {}).get('detail'), {}).get('execution_session_id')
            if current_session and current_session != session:
                raise HTTPException(status_code=409, detail='执行器会话已变更，旧会话不能继续接管或写入任务')


def runner_record_online(runner: dict | None, *, now: datetime | None = None) -> bool:
    if not runner or runner.get("state") == "stopping":
        return False
    try:
        checked_at = now or datetime.now(UTC)
        last_seen = datetime.fromisoformat(str(runner.get("last_seen_at") or ""))
        if last_seen.tzinfo is None:
            last_seen = last_seen.replace(tzinfo=UTC)
        return (checked_at - last_seen).total_seconds() <= 90
    except (TypeError, ValueError):
        return False


class VoiceSettingsInput(BaseModel, extra="forbid"):
    voice: str = Field(min_length=1, max_length=24)


class VoicePlayback(BaseModel, extra="forbid"):
    cue: str = Field(min_length=1, max_length=32)
    voice: str | None = Field(default=None, max_length=24)


@app.get("/api/voice")
def voice_info(_: Annotated[dict, Depends(current_user)]) -> dict:
    return voice.describe()


@app.get("/api/admin/voice-settings")
def voice_settings(_: Annotated[dict, Depends(admin_user)]) -> dict:
    return voice.describe(admin=True)


@app.put("/api/admin/voice-settings")
def save_voice(payload: VoiceSettingsInput, user: Annotated[dict, Depends(admin_user)]) -> dict:
    if payload.voice not in voice.VOICES:
        raise HTTPException(422, "请选择列表中的音色")
    try:
        audit.note(changes=audit.changes({"voice":voice.describe()["label"]},{"voice":voice.VOICES[payload.voice][0]},{"voice":"语音音色"}))
        voice.save(payload.voice, user["id"])
    except voice.Unavailable as exc:
        raise HTTPException(503, str(exc)) from None
    return voice.describe(admin=True)


@app.post("/api/voice/play")
def play_voice(payload: VoicePlayback, user: Annotated[dict, Depends(current_user)]) -> Response:
    if payload.cue not in voice.PROMPTS:
        raise HTTPException(422, "未知的语音提示")
    if payload.voice is not None:
        if user["role"] != "admin" or payload.cue != "preview":
            raise HTTPException(403, "仅管理员试听时可以指定音色")
        access.require(user, "models")
        if payload.voice not in voice.VOICES:
            raise HTTPException(422, "请选择列表中的音色")
    if payload.cue != "preview" and not payload.cue.startswith("greet-"):
        access.require(user, "dashboard")
    try:
        data = voice.audio(payload.cue, payload.voice or voice.current())
    except voice.Unavailable as exc:
        raise HTTPException(503, str(exc)) from None
    return Response(content=data, media_type="audio/wav", headers={"X-Content-Type-Options": "nosniff"})


class VoiceReading(BaseModel, extra="forbid"):
    text: str = Field(min_length=1, max_length=50)


@app.post("/api/voice/read")
def read_response(payload: VoiceReading, user: Annotated[dict, Depends(current_user)]) -> Response:
    if not any(access.allowed(user, feature) for feature in ("project-qa", "requirements", "tasks")):
        raise HTTPException(403, "当前账号未开放对话朗读")
    try:
        data = voice.read_aloud(user["id"], payload.text)
    except voice.Unavailable as exc:
        raise HTTPException(503, str(exc)) from None
    return Response(content=data, media_type="audio/wav", headers={"X-Content-Type-Options":"nosniff"})


def can_dictate(user: dict) -> bool:
    return any(access.allowed(user, feature) for feature in (
        "project-qa", "requirements", "tasks", "submit", "daily", "workshop", "skills",
    ))


@app.websocket("/api/voice/live")
async def live_dictation(socket: WebSocket):
    # Browsers include Origin. The native client uses the same session cookie without it.
    origin = socket.headers.get("origin")
    host = socket.headers.get("host", "")
    if origin is not None and origin not in {
        settings.public_base_url, "https://" + host,
        *(["http://" + host] if not settings.secure_cookies else []),
    }:
        await socket.close(code=1008)
        return
    user = await run_in_threadpool(get_session_user, socket.cookies.get(SESSION_COOKIE))
    if not user or not can_dictate(user):
        await socket.close(code=1008)
        return
    await live_voice.stream(socket, user["id"])


@app.post("/api/voice/transcribe")
async def transcribe_voice(request: Request, user: Annotated[dict, Depends(current_user)]) -> dict:
    if not can_dictate(user):
        raise HTTPException(403, "当前账号未开放语音输入")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "audio/wav":
        raise HTTPException(415, "仅支持 WAV 录音")
    # Bound the stream before decoding. No multipart spool files or recording history.
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > voice.MAX_INPUT:
            raise HTTPException(413, "每段录音最长 120 秒")
        data.extend(chunk)
    try:
        text = await run_in_threadpool(voice.transcribe, user["id"], bytes(data))
        return {"text": await live_voice.polish(text, voice._key())}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except voice.Unavailable as exc:
        raise HTTPException(503, str(exc)) from None


class ModelSettingsInput(BaseModel):
    model: str = Field(min_length=1, max_length=120)
    effort: str = Field(min_length=1, max_length=20)
    service_tier: str | None = Field(default=None, max_length=20)


@app.get("/api/admin/model-settings")
def get_model_settings(user: Annotated[dict, Depends(admin_user)]) -> dict:
    return {"settings": model_settings.current(), "models": model_settings.catalog()}


@app.put("/api/admin/model-settings")
def set_model_settings(payload: ModelSettingsInput, user: Annotated[dict, Depends(admin_user)]) -> dict:
    try:
        audit.note(changes=audit.changes(model_settings.current(), payload.model_dump(), {"model":"研发模型","effort":"思考深度","service_tier":"执行速度"}))
        return {"settings": model_settings.save(payload.model, payload.effort, user["id"], service_tier=payload.service_tier)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/runner/requests/{request_id}/model-config", dependencies=[Depends(runner_auth)])
def request_model_config(request_id: str) -> dict:
    if not row("SELECT id FROM delivery_requests WHERE id=?", (request_id,)):
        raise HTTPException(status_code=404, detail="任务不存在")
    return model_settings.for_request(request_id)


class ReleaseClaimInput(BaseModel):
    token: str = Field(min_length=1, max_length=80)


class ReleaseFinishInput(BaseModel):
    batch_id: str
    result: dict
    failed: bool = False


@app.post("/api/runner/requests/{request_id}/release-claim", dependencies=[Depends(runner_auth)])
def claim_release(request_id: str, payload: ReleaseClaimInput) -> dict:
    return release_coordination.claim(request_id, payload.token)


@app.post("/api/runner/requests/{request_id}/release-finish", dependencies=[Depends(runner_auth)])
def finish_release(request_id: str, payload: ReleaseFinishInput) -> dict:
    try:
        return release_coordination.finish(request_id, payload.batch_id, payload.result, failed=payload.failed)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def runner_is_online(runner_id: str) -> bool:
    return runner_record_online(row("SELECT * FROM runners WHERE runner_id=?", (runner_id,)))


def add_runner_display_state(item: dict[str, Any], online: bool | None = None, last_seen: str | None = None) -> dict[str, Any]:
    if online is None:
        runner = row("SELECT * FROM runners WHERE runner_id=?", (str(item.get("runner_id") or ""),))
        online = runner_record_online(runner)
        last_seen = (runner or {}).get("last_seen_at")
    task_workbench.display_state(item, online, last_seen)
    return item


def runner_request(request_id: str) -> dict[str, Any]:
    detail = request_detail(request_id)
    if not detail:
        raise HTTPException(status_code=404, detail="任务不存在")
    return detail


def public_engine_text(value: Any) -> Any:
    """Remove implementation-engine branding from every user-facing payload."""
    if not isinstance(value, str):
        return value
    from .services.command_logs import clean_log
    value = clean_log(value)
    return re.sub(
        r"codex",
        lambda match: "DEVCORE" if match.group(0).isupper() else ("DevCore" if match.group(0)[0].isupper() else "devcore"),
        value,
        flags=re.IGNORECASE,
    )


def public_artifact(artifact: dict[str, Any]) -> dict[str, Any]:
    return {**artifact, "previewable": text_artifact_previewable(artifact)}


def public_request_payload(detail: dict[str, Any]) -> dict[str, Any]:
    from .services.menu_links import visible_menu_links
    result = dict(detail)
    if detail.get('joint_children'):
        from .services.deployment_links import services_for_request
        result['deployment_services']=services_for_request(detail)
    result["can_continue_in_place"] = recoverable_preflight_failure(detail)
    result.pop("codex_thread_id", None)
    result["artifacts"] = [public_artifact(item) for item in visible_menu_links(prefer_consolidated_sql(detail.get("artifacts") or []))
                           if item.get("kind") != "joint_sql"]
    for key in ("title", "requirement_summary", "result_summary", "error_message"):
        result[key] = public_engine_text(result.get(key))
    result["supplement_requests"] = [
        {
            **item,
            "question": public_engine_text(item.get("question")),
            "reason": public_engine_text(item.get("reason")),
            "suggested_answer": public_engine_text(item.get("suggested_answer")),
        }
        for item in result.get("supplement_requests", [])
        if isinstance(item, dict)
    ]
    result["steps"] = [
        {**step, "name": public_engine_text(step.get("name")), "message": public_engine_text(step.get("message"))}
        for step in result.get("steps", [])
    ]
    result["events"] = [
        {
            **event,
            "event_type": public_engine_text(event.get("event_type")),
            "message": public_engine_text(event.get("message")),
        }
        for event in result.get("events", [])
    ]
    if isinstance(result.get("history_context"), list):
        result["history_context"] = [
            {
                key: item.get(key)
                for key in (
                    "id", "work_item_revision", "task_type", "status", "title",
                    "result_summary", "pr_id", "pr_url", "created_at", "completed_at",
                )
                if item.get(key) not in (None, "")
            }
            for item in result["history_context"]
            if isinstance(item, dict)
        ]
    for key in ("analysis_result", "history_context", "acceptance_ledger", "quality_gate_result"):
        if isinstance(result.get(key), (dict, list)):
            result[key] = public_engine_text_tree(result[key])
    if result.get("status") == RunStatus.WAITING_APPROVAL.value:
        result["blocker_summary"] = summarize_blocker(result)
    return result


def public_engine_text_tree(value: Any) -> Any:
    if isinstance(value, str):
        return public_engine_text(value)
    if isinstance(value, list):
        return [public_engine_text_tree(item) for item in value]
    if isinstance(value, dict):
        return {key: public_engine_text_tree(item) for key, item in value.items()}
    return value


def normalize_emails(emails: list[str], legacy_email: str | None = None) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in emails or ([legacy_email] if legacy_email else []):
        email = raw.strip().lower()
        if not email or email in seen:
            continue
        if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise HTTPException(status_code=422, detail=f"邮箱格式不正确：{raw}")
        seen.add(email)
        normalized.append(email)
    if not normalized:
        raise HTTPException(status_code=422, detail="至少配置一个通知邮箱")
    if len(normalized) > 10:
        raise HTTPException(status_code=422, detail="每个账号最多配置 10 个邮箱")
    return normalized


def selectable_notification_users(user: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        public_user(item)
        for item in rows(
            """SELECT * FROM users
               WHERE active=1 AND (role='pm' OR id=?)
               ORDER BY CASE WHEN id=? THEN 0 ELSE 1 END,display_name""",
            (user["id"], user["id"]),
        )
    ]


def request_recipients(detail: dict[str, Any]) -> list[str]:
    selected = list(detail.get("notification_emails") or [detail["requester_email"]])
    selected.extend(
        email.strip()
        for email in detail["policy_snapshot"].get("notification_cc", "").split(",")
        if email.strip()
    )
    result: list[str] = []
    seen: set[str] = set()
    for email in selected:
        key = email.strip().lower()
        if key and key not in seen:
            seen.add(key)
            result.append(email.strip())
    return result


def send_cloud_email(request_id: str, *, action_required: bool, terminal: bool = False) -> bool:
    detail = runner_request(request_id)
    if terminal and action_required:
        raise HTTPException(status_code=422, detail="终态通知不能同时标记为待审核")
    if terminal and detail["status"] not in {"failed", "rejected", "cancelled"}:
        raise HTTPException(status_code=409, detail="当前任务不是失败、驳回或取消状态")
    if terminal and detail.get("email_sent_at"):
        return False
    recipients = request_recipients(detail)
    mailer = Mailer()
    terminal_status = detail["status"] if terminal else None
    subject = mailer.delivery_subject(
        detail,
        action_required=action_required,
        terminal_status=terminal_status,
    )
    html_body = mailer.delivery_html(
        detail,
        action_required=action_required,
        terminal_status=terminal_status,
    )
    if not mailer.configured():
        artifacts = ArtifactService()
        name = (
            "terminal-email-preview.html"
            if terminal
            else ("review-email-preview.html" if action_required else "delivery-email-preview.html")
        )
        path = artifacts.request_dir(request_id) / name
        path.write_text(html_body, encoding="utf-8")
        add_artifact(request_id, "email_preview", name, str(path))
        add_event(request_id, "mail.preview", "SMTP 尚未配置，云端已生成邮件预览", level="warning")
        if terminal:
            update_request(request_id, email_sent_at=utc_now())
        return True
    attachments = [
        Path(item["local_path"])
        for item in detail["artifacts"]
        if item["kind"] == "merge_screenshot" and item["local_path"]
    ]
    mailer.send(to=recipients, subject=subject, html_body=html_body, attachments=attachments)
    if terminal or not action_required:
        update_request(request_id, email_sent_at=utc_now())
    return True


def joint_group_children(joint_group_id: str) -> list[dict[str, Any]]:
    return [
        detail
        for item in rows(
            """SELECT id FROM delivery_requests
               WHERE joint_group_id=? ORDER BY joint_project_index,id""",
            (joint_group_id,),
        )
        if (detail := request_detail(item["id"])) is not None
    ]


def joint_child_summary(child: dict[str, Any]) -> dict[str, Any]:
    """Expose just enough sibling state for the combined task view."""
    public = public_request_payload(add_runner_display_state(dict(child)))
    display_status = public.get("display_status") or public["status"]
    latest_event = public.get("events", [{}])[0] if public.get("events") else {}
    return {
        "id": public["id"],
        "project_id": public["project_id"],
        "project_key": public["project_key"],
        "project_name": public["project_name"],
        "delivery_mode": public["delivery_mode"],
        "delivery_mode_label": DELIVERY_MODE_LABELS[DeliveryMode(public["delivery_mode"])],
        "task_type": public.get("task_type", TaskType.DEVELOPMENT.value),
        "task_type_label": TASK_TYPE_LABELS[TaskType(public.get("task_type", TaskType.DEVELOPMENT.value))],
        "status": public["status"],
        "display_status": display_status,
        "status_label": public["status_label"],
        "current_step": public.get("current_step"),
        "current_activity": public.get("display_message") or latest_event.get("message") or public.get("result_summary") or "等待执行",
        "result_summary": public.get("result_summary") or "",
        "error_message": public.get("error_message") or "",
        "repository_states": public.get("repository_states") or [],
        "deployment_services": public.get("deployment_services") or [],
        "pr_id": public.get("pr_id"),
        "pr_url": public.get("pr_url"),
        "created_at": public.get("created_at"),
        "started_at": public.get("started_at"),
        "completed_at": public.get("completed_at"),
        "updated_at": public.get("updated_at"),
        "duration_seconds": public.get("duration_seconds"),
        "joint_project_index": public.get("joint_project_index"),
        "joint_project_count": public.get("joint_project_count"),
    }


def joint_request_detail(joint_group_id: str) -> dict[str, Any]:
    intake = request_intake_detail(joint_group_id)
    children = joint_group_children(joint_group_id)
    if not intake or not children:
        raise HTTPException(status_code=404, detail="联合研发任务不存在")
    detail = dict(children[0])
    artifacts: list[dict[str, Any]] = []
    repository_states: list[dict[str, Any]] = []
    notification_cc: list[str] = []
    for child in children:
        project_name = str(child.get("project_name") or child.get("project_key") or "项目")
        visible = visible_delivery_artifacts(
            child["delivery_mode"], child.get("artifacts", []), child.get("delivery_options")
        )
        for artifact in visible:
            item = dict(artifact)
            item["name"] = f"【{project_name}】{item.get('name') or '交付产物'}"
            item["project_name"] = project_name
            artifacts.append(item)
        for state in child.get("repository_states", []):
            item = dict(state)
            item["name"] = f"{project_name} / {item.get('name') or 'repository'}"
            repository_states.append(item)
        notification_cc.extend(
            value.strip()
            for value in str(child.get("policy_snapshot", {}).get("notification_cc") or "").split(",")
            if value.strip()
        )
    joint_sql = next((item for item in children[0].get("artifacts", [])
                      if item["kind"] == "joint_sql" and item["name"] == JOINT_SQL_BUNDLE_NAME), None)
    if joint_sql:
        artifacts = prefer_consolidated_sql([*artifacts, {**joint_sql, "kind": "sql"}])
    started_values = [child.get("started_at") for child in children if child.get("started_at")]
    completed_values = [child.get("completed_at") for child in children if child.get("completed_at")]
    result_lines = [
        f"【{child['project_name']}】{child.get('result_summary') or child.get('error_message') or child['status']}"
        for child in children
    ]
    policy_snapshot = dict(detail.get("policy_snapshot") or {})
    policy_snapshot["notification_cc"] = ",".join(dict.fromkeys(notification_cc))
    detail.update(
        {
            "id": joint_group_id,
            "joint_group_id": joint_group_id,
            "joint_children": children,
            "joint_project_count": len(children),
            "title": intake.get("title") or detail.get("title"),
            "project_name": " + ".join(child["project_name"] for child in children),
            "status": intake.get("status") or "routed",
            "created_at": intake.get("created_at") or detail.get("created_at"),
            "started_at": min(started_values) if started_values else detail.get("started_at"),
            "completed_at": max(completed_values) if completed_values else intake.get("completed_at"),
            "duration_seconds": task_execution.joint_duration(children),
            "notification_emails": intake.get("notification_emails") or detail.get("notification_emails"),
            "classification_summary": intake.get("classification_summary") or [],
            "matched_project_keys": intake.get("matched_project_keys") or [],
            "artifacts": artifacts,
            "repository_states": repository_states,
            "result_summary": "\n".join(result_lines),
            "error_message": intake.get("error_message") or "",
            "policy_snapshot": policy_snapshot,
            "task_type": intake.get("task_type") or detail.get("task_type") or TaskType.DEVELOPMENT.value,
        }
    )
    return detail


def send_joint_email(
    joint_group_id: str,
    *,
    action_required: bool = False,
    terminal_status: str | None = None,
) -> bool:
    detail = joint_request_detail(joint_group_id)
    intake = request_intake_detail(joint_group_id) or {}
    marker = "review_email_sent_at" if action_required else "email_sent_at"
    if intake.get(marker):
        return False
    mailer = Mailer()
    subject = mailer.delivery_subject(
        detail, action_required=action_required, terminal_status=terminal_status
    )
    html_body = mailer.delivery_html(
        detail, action_required=action_required, terminal_status=terminal_status
    )
    recipients = request_recipients(detail)
    if not mailer.configured():
        first_request_id = detail["joint_children"][0]["id"]
        preview_name = (
            "joint-review-email-preview.html" if action_required else "joint-delivery-email-preview.html"
        )
        path = ArtifactService().request_dir(first_request_id) / preview_name
        path.write_text(html_body, encoding="utf-8")
        add_artifact(first_request_id, "email_preview", path.name, str(path))
    else:
        attachments = [
            Path(item["local_path"])
            for item in detail["artifacts"]
            if item.get("kind") == "merge_screenshot" and item.get("local_path")
        ]
        mailer.send(to=recipients, subject=subject, html_body=html_body, attachments=attachments)
    with transaction() as conn:
        conn.execute(
            f"UPDATE request_intakes SET {marker}=?,updated_at=? WHERE id=?",
            (utc_now(), utc_now(), joint_group_id),
        )
    return True


def can_access_request(user: dict, request_id: str, *, allow_acceptance_owner: bool = False) -> dict:
    detail = request_detail(request_id)
    if not detail:
        raise HTTPException(status_code=404, detail="任务不存在")
    assigned = allow_acceptance_owner and detail.get("acceptance_owner_id") == user["id"]
    if user["role"] != "admin" and detail["requester_id"] != user["id"] and not assigned:
        raise HTTPException(status_code=403, detail="无权访问该任务")
    return detail


def learning_call(function, *args, **kwargs):
    """Keep domain validation and concurrency conflicts consistent across both adapters."""
    try:
        return function(*args, **kwargs)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (RuntimeError, sqlite3.IntegrityError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def acceptance_permissions(detail: dict, user: dict) -> dict:
    owner = user["role"] == "admin" or detail["requester_id"] == user["id"]
    authorized = owner or detail.get("acceptance_owner_id") == user["id"]
    return {
        "can_accept": authorized and detail["status"] == RunStatus.DELIVERED.value,
        "can_assign": owner,
        "can_manage_request": owner,
    }


@app.get("/healthz")
def health() -> dict:
    return {"status": "ok", "mode": "standalone" if settings.worker_enabled else "cloud-control-plane"}


def request_deep_link(request: Request) -> str:
    """Forward allowlisted UUID links, never an arbitrary external return URL."""
    for key in ('request','intake','workshop','workshop-public','release'):
        try:identifier=str(uuid.UUID(request.query_params.get(key,'')))
        except (ValueError,TypeError,AttributeError):continue
        return f'?{key}={identifier}' + ('&acceptance=1' if key=='request' and request.query_params.get('acceptance')=='1' else '')
    return ''


def login_brand_media() -> dict[str, str]:
    """Pick once per no-store login document. Only the poster ships with the app."""
    empty = {"src": "", "poster": "", "layout": ""}
    try:
        config = json.loads((ROOT / "app/static/brand-media.json").read_text(encoding="utf-8"))
        media = config["login"]
        clips = media["clips"]
        if media.get("layout") != "split" or not isinstance(clips, list):
            return empty
    except (OSError, ValueError, KeyError, TypeError):
        return empty

    choices = []
    origin = ui_media.bundle()["origin"]
    for clip in clips:
        if not isinstance(clip, dict) or clip.get("id") not in ("seasons", "surf"):
            continue
        name, digest = clip["id"], clip.get("sha256")
        poster = f"/static/citrus/login-{name}.jpg"
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not (ROOT / "app" / poster.lstrip("/")).is_file()):
            continue
        # Stable, unsigned OSS keys let the browser reuse cached byte ranges.
        src = f"{origin}/autodev-static/v1/login/{name}.{digest[:20]}.mp4" if origin else ""
        choices.append({"src": src, "poster": f"{poster}?v={settings.runner_version}", "layout": "split"})
    return secrets.choice(choices) if choices else empty


@app.get("/login-film-sw.js", include_in_schema=False)
def login_film_worker():
    return FileResponse(ROOT / "app/static/login-film-sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/login", "Cache-Control": "no-cache"})


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if get_session_user(request.cookies.get("autodev_session")):
        if request.query_params.get("story") == "1":
            return RedirectResponse("/requirements", status_code=303)
        if request.query_params.get("project_qa") == "1":
            from .project_qa_api import return_query
            query = return_query(request)
            return RedirectResponse("/project-qa" + ("?" + query if query else ""), status_code=303)
        return RedirectResponse("/" + request_deep_link(request), status_code=303)
    login_theme = ui_preferences.theme(request.cookies.get("autodev_theme"))
    return templates.TemplateResponse(
        request,
        "login.html",
        {"demo_enabled": settings.seed_demo, "app_version": settings.runner_version,
         "login_media": login_brand_media(), "appearance": {**ui_preferences.DEFAULTS, "theme_id": login_theme["id"]},
         "appearance_style": ui_preferences.style(login_theme["id"]), "appearance_theme": login_theme},
    )


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    user = get_session_user(request.cookies.get("autodev_session"))
    if not user:
        return RedirectResponse("/login" + request_deep_link(request), status_code=303)
    view=request.query_params.get("view")
    if view in access.MENUS and not access.allowed(user,view):
        audit.note(denied_feature=view)
    appearance = ui_preferences.get(user["id"])
    from .services.theme_workshop import record_usage
    record_usage(user['id'],appearance['theme_id'],'open')
    return templates.TemplateResponse(
        request,
        "index.html",
        {"user": public_user(user), "app_version": settings.runner_version,
         "appearance": appearance, "appearance_style": ui_preferences.style(appearance["theme_id"],user['id']),
         "appearance_theme": ui_preferences.theme(appearance["theme_id"],user['id'])},
    )


def authenticate_login(payload: LoginInput) -> dict:
    user = row("SELECT * FROM users WHERE username=? AND active=1", (payload.username,))
    if user:
        audit.note(login_target=user["id"])
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    return user


SESSION_COOKIE = "autodev_session"
DESKTOP_COOKIE_AGE = 12 * 60 * 60
# Chromium caps HTTP cookies at 400 days. Refresh the persisted cookie on
# workspace entry. Persistent sessions can be revoked just like timed sessions.
MOBILE_COOKIE_AGE = 400 * 24 * 60 * 60


def set_session_cookie(response: Response, token: str, *, persistent: bool, session_only: bool = False) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="strict", secure=settings.secure_cookies,
        max_age=None if session_only else (MOBILE_COOKIE_AGE if persistent else DESKTOP_COOKIE_AGE), path="/",
    )


def login_session(user: dict, response: Response, *, persistent: bool = False, session_only: bool = False) -> dict:
    try:
        token, expires = create_session(user["id"], persistent=persistent, authenticated_hash=user["password_hash"])
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail="账号登录信息已变更，请重新登录") from exc
    set_session_cookie(response, token, persistent=persistent, session_only=session_only)
    audit.identify(user)
    return {"user": {**public_user(user),"appearance":ui_preferences.get(user["id"])}, "expires_at": expires}


@app.post("/api/auth/login")
def login(payload: LoginInput, response: Response) -> dict:
    user = authenticate_login(payload)
    result = login_session(user, response)
    set_theme_hint(response, ui_preferences.get(user["id"])["theme_id"])
    return result


@app.post("/api/desktop/login")
def desktop_login(payload: DesktopLogin, response: Response) -> dict:
    user = authenticate_login(payload)
    result = login_session(user, response, persistent=payload.remember, session_only=not payload.remember)
    set_theme_hint(response, ui_preferences.get(user["id"])["theme_id"])
    return result


@app.get("/api/desktop/pulse")
def desktop_pulse(request: Request, response: Response, user: Annotated[dict, Depends(current_user)],
                  renew: bool = False) -> dict:
    """Small, role-scoped status snapshot for background alerts, including on the two assistant pages."""
    if renew and user["session_expires_at"] == "":
        set_session_cookie(response, request.cookies[SESSION_COOKIE], persistent=True)
    scope = "" if user["role"] == "admin" else "WHERE requester_id=?"
    params = () if not scope else (user["id"],)
    tasks = rows(f"""SELECT id,status FROM visible_delivery_requests {scope}
                     ORDER BY updated_at DESC, id LIMIT 100""", params)
    summary = dashboard(user, statistics_only=True)
    if access.allowed(user, "projects"):
        summary["project_count"] = row("SELECT COUNT(*) n FROM projects WHERE enabled=1")["n"]
    return {"account":user["id"],"role":user["role"],"tasks":tasks if access.allowed(user,"dashboard") else [],
            "version":app.version,"permissions":access.capabilities(user),
            "permission_revision":user["permission_revision"],"appearance":ui_preferences.get(user["id"]),
            "summary":summary}


@app.post("/api/auth/logout")
def logout(response: Response, autodev_session: Annotated[str | None, Cookie()] = None) -> dict:
    get_session_user(autodev_session)
    delete_session(autodev_session)
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict", secure=settings.secure_cookies)
    return {"ok": True}


@app.get("/api/me")
def me(user: Annotated[dict, Depends(current_user)]) -> dict:
    return {"user": {**public_user(user),"appearance":ui_preferences.get(user["id"])}}


def set_theme_hint(response: Response, theme_id: str) -> None:
    # Only a cosmetic hint for the anonymous login screen; never identity/auth.
    response.set_cookie("autodev_theme", theme_id, max_age=365 * 24 * 60 * 60,
                        samesite="strict", secure=settings.secure_cookies, path="/")


@app.get("/api/me/appearance")
def get_appearance(user: Annotated[dict, Depends(current_user)]) -> dict:
    return {"appearance": ui_preferences.get(user["id"])}


@app.put("/api/me/appearance")
def save_appearance(payload: AppearanceInput, response: Response, user: Annotated[dict, Depends(current_user)]) -> dict:
    try:
        appearance = ui_preferences.save(user["id"], payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    set_theme_hint(response, appearance["theme_id"])
    return {"appearance": appearance}


_COMPACT_REQUEST_COLUMNS = ",".join(f"r.{name}" for name in (
    "id", "work_item_id", "project_id", "requester_id", "runner_id", "task_type", "delivery_mode",
    "status", "current_step", "progress", "title", "result_summary", "error_message", "repository_states",
    "delivery_options", "pr_id", "pr_url", "commit_hash", "merge_commit", "started_at", "created_at",
    "updated_at", "completed_at", "joint_group_id", "joint_project_index", "joint_project_count",
))


def compact_task_record(item: dict) -> None:
    """Keep list navigation and trace counts without sending every task's detailed evidence."""
    fields = {"name","repository_short_name","pr_id","pr_url","commit_hash","merge_commit"}
    repositories = []
    for repository in item.get("repository_states") or []:
        if not isinstance(repository, dict):
            continue
        repositories.append({key: value for key,value in repository.items() if key in fields} | {
            "changed_file_count": len(repository.get("changed_files") or []),
        })
    item["repository_states"] = repositories
    for field in ("result_summary","current_activity","latest_reply","error_message"):
        if item.get(field) and len(item[field]) > 450:
            item[field] = item[field][:449] + "…"


def _dashboard_totals(user: dict, counts: list[dict], online_by_runner: dict, pending_intakes: list[dict]) -> dict:
    intake_scope = "" if user["role"] == "admin" else "AND i.requester_id=?"
    params = () if user["role"] == "admin" else (user["id"],)
    local_now = datetime.now(timezone(timedelta(hours=8)))
    today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC).isoformat()
    stats_scope = "" if user["role"] == "admin" else "WHERE requester_id=?"
    today_join = "AND" if stats_scope else "WHERE"
    summary = row(
        f"""SELECT COUNT(*) total,
            SUM(CASE WHEN created_at>=? THEN 1 ELSE 0 END) today_total,
            SUM(CASE WHEN status='delivered' THEN 1 ELSE 0 END) success,
            SUM(CASE WHEN status IN ('failed','rejected') THEN 1 ELSE 0 END) failed,
            SUM(CASE WHEN status NOT IN ('delivered','failed','rejected','cancelled','waiting_input') THEN 1 ELSE 0 END) running,
            SUM(CASE WHEN status='waiting_input' THEN 1 ELSE 0 END) waiting_input,
            SUM(CASE WHEN status='waiting_merge' THEN 1 ELSE 0 END) waiting_merge
            FROM visible_delivery_requests {stats_scope} {today_join} created_at IS NOT NULL""",
        (today_start, *params),
    ) or {}
    intake_summary = row(
        f"""SELECT COUNT(*) total,
            SUM(CASE WHEN i.created_at>=? THEN 1 ELSE 0 END) today_total,
            SUM(CASE WHEN i.status='claimed' THEN 1 ELSE 0 END) claimed
            FROM request_intakes i WHERE i.status IN ('queued','claimed') {intake_scope}""",
        (today_start, *params),
    ) or {}
    pending_total = int(intake_summary.get("total") or 0)
    pending_today = int(intake_summary.get("today_total") or 0)
    failed_intake_summary = row(
        f"""SELECT COUNT(*) total,
            SUM(CASE WHEN i.created_at>=? THEN 1 ELSE 0 END) today_total
            FROM request_intakes i WHERE i.status='failed' {intake_scope}""",
        (today_start, *params),
    ) or {}
    intake_failed_total = int(failed_intake_summary.get("total") or 0)
    intake_failed_today = int(failed_intake_summary.get("today_total") or 0)
    stats = {key: int(summary.get(key) or 0) for key in ("total", "today_total", "success", "failed", "running", "waiting_input", "waiting_merge")}
    stats["total"] += pending_total + intake_failed_total
    stats["today_total"] += pending_today + intake_failed_today
    stats["failed"] += intake_failed_total
    stats["running"] += pending_total
    stats["executing"] = sum(
        item["count"] for item in counts
        if item["status"] in task_workbench.EXECUTING and online_by_runner.get(item["runner_id"], False)
    ) + sum(
        1 for item in pending_intakes if item["status"] == "claimed" and online_by_runner.get(item["runner_id"])
    )
    request_counts: dict[str, int] = {}
    for item in counts:
        status = item["status"]
        request_counts[status] = request_counts.get(status, 0) + item["count"]
    waiting_runner_total = sum(1 for item in pending_intakes if not online_by_runner.get(item["runner_id"]))
    offline_queued_total = sum(
        item["count"] for item in counts if item["status"] == "queued" and not online_by_runner.get(item["runner_id"], False)
    )
    request_counts["routing"] = max(0, pending_total - waiting_runner_total)
    request_counts["queued"] = max(0, int(request_counts.get("queued") or 0) - offline_queued_total)
    request_counts["waiting_runner"] = waiting_runner_total + offline_queued_total
    request_counts["failed"] = int(request_counts.get("failed") or 0) + intake_failed_total
    return {
        "counts": request_counts,
        "stats": stats,
        "capacity": {
            "limit": None,
            "active": stats["executing"],
            "queued": request_counts["queued"] + offline_queued_total + pending_total - int(intake_summary.get("claimed") or 0),
            "available": None,
        },
    }


@app.get("/api/dashboard")
def dashboard(user: Annotated[dict, Depends(current_user)], compact: bool = False,
              statistics_only: bool = False) -> dict:
    from .services import task_trace

    runners = rows("SELECT * FROM runners ORDER BY runner_id")
    runners_by_id = {runner["runner_id"]: runner for runner in runners}
    now = datetime.now(UTC)
    online_by_runner = {runner["runner_id"]: runner_record_online(runner, now=now) for runner in runners}
    scope = "" if user["role"] == "admin" else "WHERE requester_id=?"
    params = () if user["role"] == "admin" else (user["id"],)
    counts = rows(f"""SELECT status,runner_id,COUNT(*) count FROM visible_delivery_requests
        {scope} GROUP BY status,runner_id""", params)
    intake_scope = "" if user["role"] == "admin" else "AND i.requester_id=?"
    pending_intakes = rows(
        f"""SELECT i.*,u.display_name requester_name
            FROM request_intakes i JOIN users u ON u.id=i.requester_id
            WHERE i.status IN ('queued','claimed') {intake_scope}
            ORDER BY i.created_at DESC""",
        params,
    )
    overview = _dashboard_totals(user, counts, online_by_runner, pending_intakes)
    if statistics_only:
        # Standalone workspaces have no use for task records or runner configuration.
        quota = []
        if user["role"] == "admin":
            for runner in runners:
                usage = json_value(runner.get("detail"), {}).get("codex_usage") or {}
                quota.append({
                    "runner_id": runner["runner_id"], "online": online_by_runner[runner["runner_id"]],
                    "devcore_usage": {key: usage.get(key) for key in
                                      ("available", "primary", "plan_type", "credits", "updated_at")},
                })
        return {**overview, "runners": quota, "runner_online": any(online_by_runner.values())}
    active_sql = "r.status NOT IN ('delivered','failed','rejected','cancelled')"
    active_scope = active_sql if not scope else f"r.requester_id=? AND {active_sql}"
    activity_select = "e.message current_activity,e.created_at activity_at,e.event_type activity_kind"
    activity_join = f"""LEFT JOIN delivery_events e ON e.id=(
        SELECT latest.id FROM delivery_events latest WHERE latest.request_id=r.id AND {task_trace.ACTIVITY_FILTER}
        ORDER BY latest.id DESC LIMIT 1)"""
    request_columns = _COMPACT_REQUEST_COLUMNS if compact else "r.*"
    active_requests = rows(
        f"""SELECT {request_columns},p.name project_name,p.tfs_collection_url,u.display_name requester_name,{activity_select}
            FROM visible_delivery_requests r JOIN projects p ON p.id=r.project_id JOIN users u ON u.id=r.requester_id
            {activity_join}
            WHERE {active_scope} ORDER BY r.created_at DESC,r.id""",
        params,
    )
    recent_scope = "" if not scope else "WHERE r.requester_id=?"
    recent_requests = rows(
        f"""SELECT {request_columns},p.name project_name,p.tfs_collection_url,u.display_name requester_name,{activity_select}
            FROM visible_delivery_requests r JOIN projects p ON p.id=r.project_id JOIN users u ON u.id=r.requester_id
            {activity_join} {recent_scope} ORDER BY r.created_at DESC LIMIT 40""",
        params,
    )
    failed_intakes = rows(
        f"""SELECT i.*,u.display_name requester_name
            FROM request_intakes i JOIN users u ON u.id=i.requester_id
            WHERE i.status='failed' {intake_scope}
            ORDER BY i.created_at DESC LIMIT 40""",
        params,
    )
    intake_items: list[dict[str, Any]] = []
    for intake in pending_intakes:
        online = online_by_runner.get(intake["runner_id"], False)
        display_status = "routing" if online else "waiting_runner"
        if not online:
            activity = "执行器当前离线。任务已登记，待执行器上线后识别"
        elif intake["status"] == "claimed":
            activity = "执行器正在识别所属项目与交付策略"
        else:
            activity = "任务已提交，等待执行器扫描"
        intake_items.append(
            {
                "id": intake["id"],
                "intake_id": intake["id"],
                "record_type": "intake",
                "work_item_id": intake["work_item_id"],
                "requester_id": intake["requester_id"],
                "requester_name": intake["requester_name"],
                "title": "正在读取 TFS 需求并识别项目…",
                "project_name": "项目识别中",
                "delivery_mode": "routing",
                "task_type": intake.get("task_type", TaskType.DEVELOPMENT.value),
                "status": display_status,
                "runner_online": online,
                "executing": online and intake["status"] == "claimed",
                "delivery_options": intake.get("delivery_options") or list(DEFAULT_DELIVERY_OPTIONS),
                "current_activity": (
                    activity.replace("任务", "分析任务", 1)
                    if intake.get("task_type") == TaskType.ANALYSIS.value else activity
                ),
                "created_at": intake["created_at"],
                "updated_at": intake["updated_at"],
                "completed_at": None,
                "duration_seconds": None,
                "artifacts": [],
            }
        )
    failed_intake_items = [
        {
            "id": intake["id"],
            "intake_id": intake["id"],
            "record_type": "intake",
            "work_item_id": intake["work_item_id"],
            "requester_id": intake["requester_id"],
            "requester_name": intake["requester_name"],
            "title": "未能识别需求所属项目",
            "project_name": "项目识别失败",
            "delivery_mode": "routing",
            "task_type": intake.get("task_type", TaskType.DEVELOPMENT.value),
            "status": "failed",
            "delivery_options": intake.get("delivery_options") or list(DEFAULT_DELIVERY_OPTIONS),
            "current_activity": public_engine_text(intake.get("error_message") or "项目识别失败，请查看详情"),
            "created_at": intake["created_at"],
            "updated_at": intake["updated_at"],
            "completed_at": intake["updated_at"],
            "duration_seconds": None,
            "artifacts": [],
        }
        for intake in failed_intakes
    ]
    active = sorted(
        [*active_requests, *intake_items], key=lambda item: (item.get("created_at") or "", item["id"]), reverse=True
    )
    recent = sorted(
        [*recent_requests, *intake_items, *failed_intake_items],
        key=lambda item: item.get("created_at") or "",
        reverse=True,
    )[:40]
    request_ids = [item["id"] for item in (*active_requests, *recent_requests)]
    artifact_map: dict[str, list[dict[str, Any]]] = {request_id: [] for request_id in request_ids}
    if request_ids:
        placeholders = ",".join("?" for _ in request_ids)
        for artifact in rows(
            f"""SELECT id,request_id,kind,name,external_url,size_bytes
                FROM delivery_artifacts
                WHERE request_id IN ({placeholders})
                  AND kind NOT IN ('report','pull_request','merge_evidence')
                  AND NOT (kind='merge_screenshot' AND name LIKE '%凭证%')
                ORDER BY id""",
            tuple(request_ids),
        ):
            artifact_map.setdefault(artifact["request_id"], []).append(public_artifact(artifact))
    current_time = datetime.now(UTC)
    durations = task_execution.durations([*active_requests, *recent_requests], now=current_time)
    previews = task_trace.dashboard_previews([item["id"] for item in active_requests])
    runner_details = {rid: json_value(runner.get("detail"), {}) for rid, runner in runners_by_id.items()}
    reported_active = {rid: set(details.get("current_request_ids") or []) for rid, details in runner_details.items()}
    for item in (*active_requests, *recent_requests):
        runner_id = item["runner_id"]
        add_runner_display_state(item, online_by_runner.get(runner_id, False), runners_by_id.get(runner_id, {}).get("last_seen_at"))
        item["executing"] = item["display_status"] in task_workbench.EXECUTING
        if item["runner_online"] and item["id"] in reported_active.get(runner_id, set()):
            item["execution_heartbeat_at"] = runners_by_id[runner_id]["last_seen_at"]
        item.pop("codex_thread_id", None)
        item.pop("analysis_result", None)
        progress = task_trace.activity(item.get("current_activity"), item.pop("activity_at", None), item.pop("activity_kind", None))
        progress["message"] = public_engine_text(progress["message"])
        item["task_progress"] = progress
        item["current_activity"] = progress["message"]
        item["result_summary"] = public_engine_text(item.get("result_summary"))
        item["error_message"] = public_engine_text(item.get("error_message"))
        if preview := previews.get(item["id"]):
            item["steps"] = preview["steps"]
            item["latest_reply"] = public_engine_text(preview.get("latest_reply"))
            item["planning_repository_scope"] = preview["planning_repository_scope"]
            item["repository_plan_recorded"] = preview["repository_plan_recorded"]
        item["delivery_options"] = (
            None
            if item.get("delivery_options") is None
            else json_value(item.get("delivery_options"), DEFAULT_DELIVERY_OPTIONS)
        )
        item["artifacts"] = visible_delivery_artifacts(
            item["delivery_mode"], artifact_map.get(item["id"], []), item["delivery_options"]
        )
        item["repository_states"] = json_value(item.get("repository_states"), [])
        if compact:
            compact_task_record(item)
        item["duration_seconds"] = durations[item["id"]]
    for item in runners:
        item["online"] = online_by_runner[item["runner_id"]]
        runner_detail = runner_details[item["runner_id"]]
        item["devcore_usage"] = runner_detail.get("codex_usage", {})
        item["current_request_ids"] = runner_detail.get(
            "current_request_ids", [item["current_request_id"]] if item.get("current_request_id") else []
        )
        item["active_count"] = len(item["current_request_ids"])
        item["max_concurrency"] = runner_detail.get("max_concurrency")
        item.pop("detail", None)
    return {**overview, "active": active, "recent": recent, "runners": runners}


@app.get("/api/delivery-records")
def delivery_records(
    user: Annotated[dict, Depends(current_user)],
    page: int = 1,
    page_size: int = 10,
    status: str = "",
    task_type: str = "",
    project_key: str = "",
    requester_id: int | None = None,
    keyword: str = "",
    date_from: str = "",
    date_to: str = "",
    compact: bool = False,
) -> dict:
    """Return a scoped, filterable delivery ledger without loading the entire history."""
    page = max(1, page)
    page_size = max(5, min(50, page_size))
    audit.note(summary=f"第 {page} 页 · 每页 {page_size} 条" + (" · 关键词检索" if keyword else ""))
    status = status.strip()
    task_type = task_type.strip()
    project_key = project_key.strip()
    keyword = keyword.strip()[:120]
    allowed_statuses = {item.value for item in RunStatus}
    if status and status not in allowed_statuses:
        raise HTTPException(status_code=400, detail="交付状态筛选值无效")
    if task_type and task_type not in {item.value for item in TaskType}:
        raise HTTPException(status_code=400, detail="任务类型筛选值无效")

    conditions: list[str] = []
    params: list[Any] = []
    if user["role"] != "admin":
        conditions.append("(r.requester_id=? OR r.acceptance_owner_id=?)")
        params.extend((user["id"], user["id"]))
    elif requester_id is not None:
        conditions.append("r.requester_id=?")
        params.append(requester_id)
    if status:
        conditions.append("r.status=?")
        params.append(status)
    if task_type:
        conditions.append("r.task_type=?")
        params.append(task_type)
    if project_key:
        conditions.append("p.project_key=?")
        params.append(project_key)
    if keyword:
        conditions.append("(CAST(r.work_item_id AS TEXT) LIKE ? OR r.title LIKE ?)")
        search = f"%{keyword}%"
        params.extend((search, search))

    local_timezone = timezone(timedelta(hours=8))

    def day_boundary(value: str, *, following_day: bool = False) -> str:
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=local_timezone)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="日期筛选必须使用 YYYY-MM-DD 格式") from exc
        if following_day:
            parsed += timedelta(days=1)
        return parsed.astimezone(UTC).isoformat()

    if date_from:
        conditions.append("r.created_at>=?")
        params.append(day_boundary(date_from))
    if date_to:
        conditions.append("r.created_at<?")
        params.append(day_boundary(date_to, following_day=True))
    where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
    from_clause = "FROM visible_delivery_requests r JOIN projects p ON p.id=r.project_id JOIN users u ON u.id=r.requester_id"
    total_row = row(f"SELECT COUNT(*) count {from_clause} {where_clause}", tuple(params)) or {"count": 0}
    total = int(total_row.get("count") or 0)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, total_pages)
    activity_select = """(SELECT e.message FROM delivery_events e
        WHERE e.request_id=r.id ORDER BY e.id DESC LIMIT 1) current_activity"""
    request_columns = _COMPACT_REQUEST_COLUMNS if compact else "r.*"
    items = rows(
        f"""SELECT {request_columns},p.name project_name,p.project_key,p.tfs_collection_url,
                   u.display_name requester_name,{activity_select}
            {from_clause} {where_clause}
            ORDER BY r.created_at DESC LIMIT ? OFFSET ?""",
        (*params, page_size, (page - 1) * page_size),
    )
    request_ids = [item["id"] for item in items]
    artifact_map: dict[str, list[dict[str, Any]]] = {request_id: [] for request_id in request_ids}
    if request_ids:
        placeholders = ",".join("?" for _ in request_ids)
        for artifact in rows(
            f"""SELECT id,request_id,kind,name,external_url,size_bytes
                FROM delivery_artifacts
                WHERE request_id IN ({placeholders})
                  AND kind NOT IN ('report','pull_request','merge_evidence')
                  AND NOT (kind='merge_screenshot' AND name LIKE '%凭证%')
                ORDER BY id""",
            tuple(request_ids),
        ):
            artifact_map.setdefault(artifact["request_id"], []).append(public_artifact(artifact))

    current_time = datetime.now(UTC)
    durations = task_execution.durations(items, now=current_time)
    runners_by_id = {runner["runner_id"]: runner for runner in rows("SELECT runner_id,state,last_seen_at FROM runners")}
    online_by_runner = {key: runner_record_online(runner, now=current_time) for key, runner in runners_by_id.items()}
    for item in items:
        runner_id = item["runner_id"]
        add_runner_display_state(item, online_by_runner.get(runner_id, False), runners_by_id.get(runner_id, {}).get("last_seen_at"))
        item.pop("codex_thread_id", None)
        item.pop("analysis_result", None)
        item["current_activity"] = public_engine_text(item.get("current_activity"))
        item["result_summary"] = public_engine_text(item.get("result_summary"))
        item["error_message"] = public_engine_text(item.get("error_message"))
        item["delivery_options"] = (
            None
            if item.get("delivery_options") is None
            else json_value(item.get("delivery_options"), DEFAULT_DELIVERY_OPTIONS)
        )
        item["artifacts"] = visible_delivery_artifacts(
            item["delivery_mode"], artifact_map.get(item["id"], []), item["delivery_options"]
        )
        item["repository_states"] = json_value(item.get("repository_states"), [])
        if compact:
            compact_task_record(item)
        item["duration_seconds"] = durations[item["id"]]
    return {
        "items": items,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
        },
    }


@app.get("/api/admin/analytics")
def admin_analytics(_: Annotated[dict, Depends(admin_user)], response: Response) -> dict:
    from .services.read_cache import cached_read

    def revision():
        task = row("SELECT COUNT(*) n, MAX(updated_at) changed FROM visible_delivery_requests") or {}
        projects = row("SELECT COUNT(*) n, MAX(updated_at) changed FROM projects") or {}
        users = rows("SELECT id,display_name FROM users ORDER BY id")
        return [task, projects, users, str(datetime.now(timezone(timedelta(hours=8))).date())]

    result, source = cached_read("admin-analytics", revision, 30, _analytics)
    response.headers["X-AutoDev-Cache"] = source
    return result


def _analytics() -> dict:
    completed = rows("""SELECT id,project_id,started_at,created_at,completed_at
                         FROM visible_delivery_requests WHERE completed_at IS NOT NULL""")
    durations = task_execution.durations(completed)
    by_project: dict[int, list[int]] = {}
    for item in completed:
        seconds = durations[item["id"]]
        if seconds is not None:
            by_project.setdefault(item["project_id"], []).append(seconds)
    all_seconds = [seconds for project in by_project.values() for seconds in project]
    overview = row(
        """SELECT COUNT(*) total,
                  SUM(CASE WHEN status='delivered' THEN 1 ELSE 0 END) delivered,
                  SUM(CASE WHEN status IN ('failed','rejected') THEN 1 ELSE 0 END) failed,
                  SUM(CASE WHEN status='cancelled' THEN 1 ELSE 0 END) cancelled,
                  SUM(CASE WHEN status NOT IN ('delivered','failed','rejected','cancelled') THEN 1 ELSE 0 END) active
           FROM visible_delivery_requests"""
    ) or {}
    total = int(overview.get("total") or 0)
    delivered = int(overview.get("delivered") or 0)
    overview["success_rate"] = round(delivered * 100 / total, 1) if total else 0
    for key in ("total", "delivered", "failed", "cancelled", "active"):
        overview[key] = int(overview.get(key) or 0)
    overview["avg_duration_seconds"] = sum(all_seconds) // len(all_seconds) if all_seconds else 0

    status_distribution = rows(
        "SELECT status name,COUNT(*) value FROM visible_delivery_requests GROUP BY status ORDER BY value DESC"
    )
    mode_distribution = rows(
        "SELECT delivery_mode name,COUNT(*) value FROM visible_delivery_requests GROUP BY delivery_mode ORDER BY value DESC"
    )
    project_distribution = rows(
        """SELECT p.id AS project_id,p.name,p.project_key,COUNT(*) total,
                  SUM(CASE WHEN r.status='delivered' THEN 1 ELSE 0 END) delivered,
                  SUM(CASE WHEN r.status IN ('failed','rejected') THEN 1 ELSE 0 END) failed
           FROM visible_delivery_requests r JOIN projects p ON p.id=r.project_id
           GROUP BY p.id,p.name,p.project_key ORDER BY total DESC,p.name LIMIT 20"""
    )
    for item in project_distribution:
        item["total"] = int(item.get("total") or 0)
        item["delivered"] = int(item.get("delivered") or 0)
        item["failed"] = int(item.get("failed") or 0)
        seconds = by_project.get(item.pop("project_id"), [])
        item["avg_duration_seconds"] = sum(seconds) // len(seconds) if seconds else 0
    requester_distribution = rows(
        """SELECT u.display_name name,COUNT(*) value,
                  SUM(CASE WHEN r.status='delivered' THEN 1 ELSE 0 END) delivered
           FROM visible_delivery_requests r JOIN users u ON u.id=r.requester_id
           GROUP BY u.id,u.display_name ORDER BY value DESC LIMIT 10"""
    )
    daily_rows = rows(
        """SELECT date(created_at,'+8 hours') day,COUNT(*) created,
                  SUM(CASE WHEN status='delivered' THEN 1 ELSE 0 END) delivered,
                  SUM(CASE WHEN status IN ('failed','rejected') THEN 1 ELSE 0 END) failed
           FROM visible_delivery_requests
           WHERE datetime(created_at)>=datetime('now','-13 days')
           GROUP BY date(created_at,'+8 hours') ORDER BY day"""
    )
    daily_lookup = {item["day"]: item for item in daily_rows}
    today = datetime.now(timezone(timedelta(hours=8))).date()
    daily_trend = []
    for offset in range(13, -1, -1):
        day = (today - timedelta(days=offset)).isoformat()
        value = daily_lookup.get(day, {})
        daily_trend.append(
            {
                "day": day,
                "created": int(value.get("created") or 0),
                "delivered": int(value.get("delivered") or 0),
                "failed": int(value.get("failed") or 0),
            }
        )
    return {
        "overview": overview,
        "status_distribution": status_distribution,
        "mode_distribution": mode_distribution,
        "project_distribution": project_distribution,
        "requester_distribution": requester_distribution,
        "daily_trend": daily_trend,
    }


@app.get("/api/projects")
def list_projects(_: Annotated[dict, Depends(current_user)], response: Response) -> dict:
    from .services.read_cache import cached_read

    def revision():
        return row("SELECT COUNT(*) n, MAX(updated_at) changed FROM projects WHERE enabled=1")

    def load():
        return {"projects": [project_for_api(item) for item in rows("SELECT * FROM projects WHERE enabled=1 ORDER BY name")]}

    result, source = cached_read("projects", revision, 60, load)
    response.headers["X-AutoDev-Cache"] = source
    return result


@app.post("/api/projects")
def create_project(payload: ProjectInput, user: Annotated[dict, Depends(admin_user)]) -> dict:
    data = payload.model_dump(mode="json")
    now = utc_now()
    columns = list(data)
    values = []
    for key in columns:
        value = data[key]
        if isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=False)
        elif isinstance(value, bool):
            value = int(value)
        values.append(value)
    with transaction() as conn:
        try:
            cursor = conn.execute(
                f"INSERT INTO projects({','.join(columns)},created_at,updated_at) VALUES({','.join('?' for _ in columns)},?,?)",
                (*values, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="项目标识已存在") from exc
        conn.execute(
            "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES(?,?,?,?,?,?)",
            (user["id"], "project.create", "project", str(cursor.lastrowid), json.dumps({"name":data["name"]}, ensure_ascii=False), now),
        )
    return {"project": project_for_api(row("SELECT * FROM projects WHERE id=?", (cursor.lastrowid,)))}


@app.put("/api/projects/{project_id}")
def update_project(project_id: int, payload: ProjectInput, user: Annotated[dict, Depends(admin_user)]) -> dict:
    if not row("SELECT 1 FROM projects WHERE id=?", (project_id,)):
        raise HTTPException(status_code=404, detail="项目不存在")
    data = payload.model_dump(mode="json")
    values = []
    for key, value in data.items():
        if isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=False)
        elif isinstance(value, bool):
            value = int(value)
        values.append(value)
    with transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        previous = dict(conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone())
        audit.note(subject=data["name"],changes=audit.changes(previous,data,{"name":"项目名称","base_branch":"来源分支","enabled":"启用状态","simulation_mode":"模拟执行","delivery_mode":"交付方式"}))
        conn.execute(
            f"UPDATE projects SET {','.join(f'{key}=?' for key in data)},updated_at=? WHERE id=?",
            (*values, utc_now(), project_id),
        )
        conn.execute(
            "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES(?,?,?,?,?,?)",
            (user["id"], "project.update", "project", str(project_id), json.dumps({"name":data["name"]}, ensure_ascii=False), utc_now()),
        )
    return {"project": project_for_api(row("SELECT * FROM projects WHERE id=?", (project_id,)))}


@app.put("/api/runner/projects", dependencies=[Depends(runner_auth)])
def sync_runner_projects(payload: RunnerProjectSync) -> dict:
    """Mirror the runner's local project preset catalog into the cloud read-only registry."""
    now = utc_now()
    project_keys = [item.project_key for item in payload.projects]
    if len(project_keys) != len(set(project_keys)):
        raise HTTPException(status_code=422, detail="本机项目预设中存在重复的项目标识")
    with transaction() as conn:
        if project_keys:
            placeholders = ",".join("?" for _ in project_keys)
            conn.execute(
                f"UPDATE projects SET enabled=0,updated_at=? WHERE runner_id=? AND project_key NOT IN ({placeholders})",
                (now, payload.runner_id, *project_keys),
            )
        else:
            conn.execute(
                "UPDATE projects SET enabled=0,updated_at=? WHERE runner_id=?",
                (now, payload.runner_id),
            )
        for project in payload.projects:
            data = project.model_dump(mode="json")
            data["runner_id"] = payload.runner_id
            columns = list(data)
            values: list[Any] = []
            for value in data.values():
                if isinstance(value, (list, dict)):
                    value = json.dumps(value, ensure_ascii=False)
                elif isinstance(value, bool):
                    value = int(value)
                values.append(value)
            updates = ",".join(f"{column}=excluded.{column}" for column in columns if column != "project_key")
            conn.execute(
                f"""INSERT INTO projects({','.join(columns)},created_at,updated_at)
                    VALUES({','.join('?' for _ in columns)},?,?)
                    ON CONFLICT(project_key) DO UPDATE SET {updates},updated_at=excluded.updated_at""",
                (*values, now, now),
            )
        conn.execute(
            "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES(NULL,?,?,?,?,?)",
            (
                "project.runner_sync", "runner", payload.runner_id,
                json.dumps({"project_keys": project_keys}, ensure_ascii=False), now,
            ),
        )
    return {
        "ok": True,
        "projects": [
            project_for_api(item)
            for item in rows("SELECT * FROM projects WHERE runner_id=? AND enabled=1 ORDER BY name", (payload.runner_id,))
        ],
    }


@app.get("/api/admin/roles/{role}/menus")
def read_role_menus(role: str, response: Response, actor: Annotated[dict, Depends(admin_user)]):
    response.headers["Cache-Control"]="private, no-store"
    return access.role_policy(actor,role)


@app.put("/api/admin/roles/{role}/menus")
def write_role_menus(role: str, payload: access.Change, actor: Annotated[dict, Depends(admin_user)]):
    return access.role_policy(actor,role,payload)


@app.get("/api/users/{user_id}/permissions")
def read_permissions(user_id: int, response: Response, actor: Annotated[dict, Depends(admin_user)]):
    target=row("SELECT * FROM users WHERE id=?", (user_id,))
    if not target:
        raise HTTPException(404,"账号不存在")
    access.ensure_admin_scope(actor,target)
    response.headers["Cache-Control"]="private, no-store"
    return access.describe(target)


@app.put("/api/users/{user_id}/permissions")
def write_permissions(user_id: int, payload: access.Change, actor: Annotated[dict, Depends(admin_user)]):
    return access.change(actor,user_id,payload)


@app.post("/api/users")
def create_user(payload: UserInput, user: Annotated[dict, Depends(admin_user)]) -> dict:
    access.ensure_admin_scope(user)
    emails = normalize_emails(payload.emails, payload.email)
    now = utc_now()
    with transaction() as conn:
        try:
            cursor = conn.execute(
                """INSERT INTO users(username,display_name,email,password_hash,role,active,created_at,qa_local_access)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (
                    payload.username, payload.display_name, emails[0], hash_password(payload.password),
                    payload.role, int(payload.active), now, int(payload.qa_local_access),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="用户名已存在") from exc
        replace_user_emails(conn, int(cursor.lastrowid), emails)
        conn.execute(
            "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES(?,?,?,?,?,?)",
            (user["id"], "user.create", "user", str(cursor.lastrowid), json.dumps({
                "email_count": len(emails), "role": payload.role, "qa_local_access": payload.qa_local_access,
            }, ensure_ascii=False), now),
        )
    created = row("SELECT * FROM users WHERE id=?", (cursor.lastrowid,))
    return {"user": public_user(created)}


@app.get("/api/users")
def list_users(response: Response, actor: Annotated[dict, Depends(admin_user)]) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    credentials = {}
    for item in rows("SELECT owner_id,suffix,updated_at FROM story_credentials ORDER BY updated_at DESC"):
        suffix = item["suffix"] if len(item["suffix"]) == 4 else ""
        credentials.setdefault(item["owner_id"], []).append(
            {"masked": "•••• •••• " + (suffix or "••••"), "updated_at": item["updated_at"]})
    users = rows("""SELECT u.*, m.disabled AS role_hidden, coalesce(r.tasks,0) tasks, coalesce(r.delivered,0) delivered,
                      r.latest AS last_request_at, coalesce(s.stories,0) stories
               FROM users u LEFT JOIN role_menus m ON m.role=u.role LEFT JOIN (
                SELECT requester_id,count(*) tasks,sum(status='delivered') delivered,max(created_at) latest
                FROM visible_delivery_requests GROUP BY requester_id
               ) r ON r.requester_id=u.id LEFT JOIN (
                SELECT owner_id,count(created_item) stories FROM story_drafts GROUP BY owner_id
               ) s ON u.id=s.owner_id ORDER BY u.role,u.display_name""")
    return {"can_manage_role_menus": access.can_manage_roles(actor),
            "users": [{**public_user(u), "created_at": u["created_at"], "last_request_at": u["last_request_at"],
                       "tasks": u["tasks"], "delivered": u["delivered"], "stories": u["stories"],
                       "pats": credentials.get(u["id"], [])} for u in users]}


@app.get("/api/notification-recipients")
def notification_recipients(user: Annotated[dict, Depends(current_user)]) -> dict:
    """All active project-manager mailboxes selectable by any signed-in initiator."""
    return {"users": selectable_notification_users(user)}


@app.put("/api/users/{user_id}")
def update_user(user_id: int, payload: UserUpdateInput, actor: Annotated[dict, Depends(admin_user)]) -> dict:
    existing = row("SELECT * FROM users WHERE id=?", (user_id,))
    if not existing:
        raise HTTPException(status_code=404, detail="账号不存在")
    access.ensure_admin_scope(actor,existing)
    if payload.role != existing["role"] and access.denied(actor):
        raise HTTPException(403,"请由权限完整的管理员更改角色。")
    if user_id == actor["id"] and (not payload.active or payload.role != actor["role"]):
        raise HTTPException(status_code=409, detail="当前登录管理员不能停用自己或修改自己的角色")
    emails = normalize_emails(payload.emails, payload.email)
    fields: dict[str, Any] = {
        "username": payload.username,
        "display_name": payload.display_name,
        "email": emails[0],
        "role": payload.role,
        "active": int(payload.active),
    }
    if payload.password:
        fields["password_hash"] = hash_password(payload.password)
    if payload.qa_local_access is not None:
        fields["qa_local_access"] = int(payload.qa_local_access)
    now = utc_now()
    with transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        latest = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not latest or latest["permission_revision"] != existing["permission_revision"]:
            raise HTTPException(409,"权限或角色已更新，请重新打开。")
        diff = audit.changes(dict(latest), fields, {"display_name":"姓名","role":"角色","active":"账号启用","qa_local_access":"本机问答"})
        if payload.password:
            diff.append({"label":"登录密码","before":"已设置","after":"已重置"})
        if fields["email"] != latest["email"]:
            diff.append({"label":"通知邮箱","before":"已隐藏","after":"已更新"})
        audit.note(changes=diff,subject=payload.display_name)
        if payload.role != latest["role"]:
            fields["permission_revision"] = latest["permission_revision"]+1
            if "daily" in access.role_hidden({"role":payload.role}):
                plan=conn.execute("SELECT enabled FROM daily_profiles WHERE owner_id=?", (user_id,)).fetchone()
                if plan and plan["enabled"]:
                    audit.paused(conn,user_id,actor["id"],payload.role)
                    audit.note(effect="角色调整后自动填报计划已暂停")
                conn.execute("UPDATE daily_profiles SET enabled=0,approval='{}',revision=revision+1 WHERE owner_id=?", (user_id,))
        try:
            conn.execute(
                f"UPDATE users SET {','.join(f'{key}=?' for key in fields)} WHERE id=?",
                (*fields.values(), user_id),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="用户名已存在") from exc
        replace_user_emails(conn, user_id, emails)
        if not payload.active or payload.password or existing["username"]!=payload.username:
            conn.execute("DELETE FROM story_credentials WHERE owner_id=?",(user_id,))
        if not payload.active or payload.password:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.execute(
            "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES(?,?,?,?,?,?)",
            (
                actor["id"], "user.update", "user", str(user_id),
                json.dumps({
                    "email_count":len(emails), "role": payload.role, "active": payload.active,
                    "password_changed": bool(payload.password),
                    "qa_local_access": bool(fields.get("qa_local_access", existing["qa_local_access"])),
                }, ensure_ascii=False),
                now,
            ),
        )
    updated = row("SELECT * FROM users WHERE id=?", (user_id,))
    return {"user": public_user(updated)}


@app.post("/api/requests")
def submit_request(payload: DeliveryRequestInput, user: Annotated[dict, Depends(current_user)]) -> dict:
    audit.note(work_item=payload.work_item_id)
    configured_emails = public_user(user)["emails"]
    selected_emails = normalize_emails(payload.notification_emails or configured_emails)
    selectable_lookup = {
        email.lower()
        for target in selectable_notification_users(user)
        for email in target.get("emails", [])
    }
    if any(email.lower() not in selectable_lookup for email in selected_emails):
        raise HTTPException(status_code=422, detail="通知邮箱只能从当前账号或已启用项目经理的邮箱中选择")
    if payload.project_id is None:
        runner_rows = rows("SELECT DISTINCT runner_id FROM projects WHERE enabled=1 ORDER BY runner_id")
        if not runner_rows:
            raise HTTPException(status_code=409, detail="当前没有可用的自动研发项目")
        if len(runner_rows) > 1:
            raise HTTPException(status_code=409, detail="当前项目分布在多个执行器，暂时无法自动识别，请联系管理员")
        if row(
            "SELECT 1 FROM delivery_requests WHERE work_item_id=? AND status NOT IN ('delivered','rejected','failed','cancelled')",
            (payload.work_item_id,),
        ):
            raise HTTPException(status_code=409, detail="该需求已有正在执行的研发任务")
        runner_id = str(runner_rows[0]["runner_id"])
        online = runner_is_online(runner_id)
        try:
            intake_id = create_request_intake(
                user["id"], payload.work_item_id, runner_id, selected_emails,
                payload.delivery_options if payload.task_type == TaskType.DEVELOPMENT.value else [],
                payload.task_type,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="该需求正在识别项目或等待执行") from exc
        audit.note(object=("intake", intake_id))
        return {
            "id": intake_id,
            "status": "routing" if online else "waiting_runner",
            "routing": True,
            "runner_online": online,
            "message": (
                ("分析任务已提交，执行器正在识别项目" if payload.task_type == TaskType.ANALYSIS.value else "任务已提交，执行器正在识别项目")
                if online
                else "执行器当前离线，任务已进入队列；执行器上线后将自动继续"
            ),
        }

    project = row("SELECT * FROM projects WHERE id=? AND enabled=1", (payload.project_id,))
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在或已停用")
    mode = project["delivery_mode"]
    if payload.delivery_mode and payload.delivery_mode.value != mode:
        if user["role"] != "admin" or not project["allow_requirement_override"]:
            raise HTTPException(status_code=403, detail="该项目不允许覆盖交付方式")
        mode = payload.delivery_mode.value
    try:
        request_id = create_delivery_request(
            project, user["id"], payload.work_item_id, mode, selected_emails,
            payload.delivery_options if payload.task_type == TaskType.DEVELOPMENT.value else [],
            task_type=payload.task_type,
            launch_actor_id=user["id"],
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="该需求已有正在执行的研发任务") from exc
    audit.note(object=("delivery_request",request_id))
    online = runner_is_online(str(project["runner_id"]))
    return {
        "id": request_id,
        "status": RunStatus.QUEUED.value if online else "waiting_runner",
        "runner_online": online,
        "message": (
            ("问题分析任务已进入队列" if payload.task_type == TaskType.ANALYSIS.value else "研发任务已进入队列")
            if online
            else "执行器当前离线，任务已进入队列；执行器上线后将自动继续"
        ),
    }


@app.get("/api/intakes/{intake_id}")
def get_request_intake(intake_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    intake = request_intake_detail(intake_id)
    if not intake:
        raise HTTPException(status_code=404, detail="自动识别任务不存在")
    if user["role"] != "admin" and intake["requester_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="无权访问该自动识别任务")
    children = joint_group_children(intake_id) if intake.get("result_request_ids") else []
    online = runner_is_online(str(intake["runner_id"]))
    intake["runner_online"] = online
    intake["joint"] = len(children) > 1
    intake["children"] = [joint_child_summary(child) for child in children]
    if children:
        intake["duration_seconds"] = task_execution.joint_duration(children)
    analysis_task = intake.get("task_type") == TaskType.ANALYSIS.value
    if intake["status"] in {"queued", "claimed"}:
        intake["display_status"] = "routing" if online else "waiting_runner"
        intake["display_message"] = (
            f"执行器正在读取 TFS 内容并归类所属{'分析' if analysis_task else '研发'}项目"
            if online
            else "执行器当前离线。任务已登记，待执行器上线后继续"
        )
    elif intake["status"] == "routed":
        intake["display_status"] = "joint_running" if len(children) > 1 else (
            children[0].get("display_status") if children else "queued"
        )
        intake["display_message"] = (
            f"已识别 {len(children)} 个项目，正在并行完成{'问题分析与报告汇总' if analysis_task else '研发、审核与交付'}"
            if len(children) > 1
            else f"项目已识别，{'问题分析' if analysis_task else '研发'}任务正在执行"
        )
    elif intake["status"] == "finalizing":
        intake["display_status"] = "delivering"
        intake["display_message"] = f"全部项目已完成，正在统一更新 TFS 与发送{'分析' if analysis_task else '交付'}汇总邮件"
    else:
        intake["display_status"] = intake["status"]
        intake["display_message"] = intake.get("error_message") or (
            (
                "多项目联合问题分析已完成" if analysis_task else "多项目联合研发已全部交付"
            ) if intake["status"] == "delivered" else f"联合{'分析' if analysis_task else '研发'}任务已结束"
        )
    from .services.task_timings import intake_timing
    intake["stage_timings"] = intake_timing(intake)
    return {"intake": intake}


@app.get("/api/requests/{request_id}")
def get_request(request_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    original = can_access_request(user, request_id, allow_acceptance_owner=True)
    replacement = original.get("routing_superseded_by")
    if replacement:
        request_id = replacement
        original = can_access_request(user, request_id, allow_acceptance_owner=True)
    detail = public_request_payload(add_runner_display_state(original))
    replies = rows("""SELECT id,event_type,message,created_at FROM delivery_events
                      WHERE request_id=? AND event_type IN ('devcore.reply','devcore.summary','workspace.plan_recorded')
                      ORDER BY id""", (request_id,))
    detail["assistant_replies"] = [
        {**reply, "message": public_engine_text(reply["message"])} for reply in replies
    ]
    from .services.task_trace import current_activity, for_request as task_trace, sonar_repairs
    detail["task_trace"] = public_engine_text_tree(task_trace(request_id))
    detail["task_progress"] = public_engine_text_tree(current_activity(request_id, detail["steps"], detail.get("current_step")))
    detail["sonar_repairs"] = public_engine_text_tree(sonar_repairs(request_id))
    events = detail["task_trace"]["milestones"]
    detail["planning_repository_scope"] = events.get("workspace.planning", {}).get("at", "") > events.get("workspace.plan_recorded", {}).get("at", "")
    detail["acceptance_progress"] = public_engine_text_tree(project_learning.acceptance_progress(original))
    from .services.task_timings import stage_timings
    detail["task_trace"]["stage_timings"] = stage_timings(detail)
    detail.update(acceptance_permissions(detail, user))
    detail["can_followup"] = request_followups.available(detail)
    detail["can_generate_business_logic"] = business_logic_diagrams.eligible(original)
    if detail["can_generate_business_logic"]:
        diagram = business_logic_diagrams.status(request_id)
        detail["business_logic_diagram"] = diagram
        if diagram and diagram["artifact_id"]:
            image = next((item for item in detail["artifacts"] if item.get("id") == diagram["artifact_id"]), None)
            if image is None:
                # Generation may finish between reading artifacts and the job.
                recorded = row("SELECT * FROM delivery_artifacts WHERE id=? AND request_id=?",
                               (diagram["artifact_id"], request_id))
                if recorded:
                    image = public_artifact(recorded)
                    detail["artifacts"].append(image)
            if image:
                image["explanation"] = diagram["explanation"]
    detail["task_type_label"] = TASK_TYPE_LABELS[TaskType(detail.get("task_type", TaskType.DEVELOPMENT.value))]
    detail["delivery_mode_label"] = DELIVERY_MODE_LABELS[DeliveryMode(detail["delivery_mode"])]
    joint_group_id = str(detail.get("joint_group_id") or "")
    if joint_group_id:
        intake = request_intake_detail(joint_group_id) or {}
        siblings = joint_group_children(joint_group_id)
        if not detail["can_manage_request"]:
            siblings = [child for child in siblings if child["requester_id"] == user["id"] or child.get("acceptance_owner_id") == user["id"]]
        detail["joint_children"] = [joint_child_summary(child) for child in siblings]
        detail["joint_status"] = intake.get("status") or "routed"
        detail["joint_title"] = intake.get("title") or detail.get("title")
        detail["classification_summary"] = intake.get("classification_summary") or []
        if detail["status"] == RunStatus.DELIVERED.value and detail["joint_status"] not in {
            "delivered", "failed", "cancelled"
        }:
            detail["status_label"] = "本项目已完成，等待联合项目"
    if not any(control.get("action") == "rollback" and control.get("status") in {"pending", "running", "waiting_merge", "completed"}
               for control in detail.get("controls", [])):
        recovery = stage_recovery.plan(original) if detail["can_manage_request"] else None
        active_recovery = next((control for control in detail.get("controls", []) if control.get("action") in stage_recovery.CONTROL_ACTIONS
                               and control.get("status") in stage_recovery.ACTIVE_CONTROLS), None)
        detail["stage_recovery"] = recovery
        detail["handoff"] = task_workbench.handoff(detail, user, acceptance=detail["acceptance_progress"], recovery=recovery)
        if active_recovery:
            queued_plan = (active_recovery.get("result") or {}).get("plan") or {}
            detail["stage_recovery"] = {**queued_plan, "pending": True, "control_status": active_recovery["status"]}
            detail["handoff"] = {"lane": "queue", "actor": "执行器", "label": "查看恢复", "stage": queued_plan.get("stage"),
                                 "confirmed_at": detail.get("last_confirmed_at")}
    return {"request": detail}


@app.get("/api/requests/{request_id}/followups")
def get_followups(request_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    detail = can_access_request(user, request_id, allow_acceptance_owner=True)
    return {"items": request_followups.list_for_request(request_id),
            "can_submit": request_followups.available(detail),
            "runner_online": runner_is_online(str(detail["runner_id"]))}


@app.post("/api/requests/{request_id}/followups")
def submit_followup(request_id: str, payload: FollowupInput, user: Annotated[dict, Depends(current_user)]) -> dict:
    can_access_request(user, request_id, allow_acceptance_owner=True)
    return {"item": learning_call(request_followups.queue, request_id, payload.question, user, payload.idempotency_key)}


@app.post("/api/runner/followups/claim", dependencies=[Depends(runner_auth)])
def claim_followup(payload: RunnerIdentity) -> dict:
    return {"item": request_followups.claim(payload.runner_id)}


@app.patch("/api/runner/followups/{followup_id}", dependencies=[Depends(runner_auth)])
def update_followup(followup_id: str, payload: FollowupResultInput) -> dict:
    return {"item": learning_call(request_followups.update, followup_id, **payload.model_dump())}


@app.get("/api/requests/{request_id}/acceptance")
def get_request_acceptance(request_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    detail = can_access_request(user, request_id, allow_acceptance_owner=True)
    permissions = acceptance_permissions(detail, user)
    candidates = rows("SELECT id,username,display_name FROM users WHERE active=1 ORDER BY display_name,id") if permissions["can_assign"] else []
    return {
        "acceptance": learning_call(project_learning.get_acceptance, request_id),
        **permissions,
        "can_submit": permissions["can_accept"],
        "users": candidates,
    }


@app.post("/api/requests/{request_id}/acceptance/preview")
def preview_request_acceptance(
    request_id: str, payload: AcceptancePreviewInput, user: Annotated[dict, Depends(current_user)]
) -> dict:
    detail = can_access_request(user, request_id, allow_acceptance_owner=True)
    if not acceptance_permissions(detail, user)["can_accept"]:
        raise HTTPException(status_code=409, detail="任务交付后才能提交验收反馈")
    return learning_call(project_learning.preview_feedback, request_id, payload.text)


@app.post("/api/requests/{request_id}/acceptance/feedback")
def submit_request_acceptance(
    request_id: str, payload: AcceptanceFeedbackInput, user: Annotated[dict, Depends(current_user)]
) -> dict:
    detail = can_access_request(user, request_id, allow_acceptance_owner=True)
    if detail["status"] != RunStatus.DELIVERED.value:
        raise HTTPException(status_code=409, detail="任务交付后才能提交验收反馈")
    feedback = learning_call(
        project_learning.submit_feedback, request_id, user,
        [item.model_dump() for item in payload.items],
        raw_feedback=payload.raw_feedback, tested_version=payload.tested_version,
        environment=payload.environment, idempotency_key=payload.idempotency_key,
        expected_latest_feedback_id=payload.expected_latest_feedback_id,
        overall_status=payload.overall_status, failed_item_ids=payload.failed_item_ids,
    )
    return {"feedback": feedback, "acceptance": learning_call(project_learning.get_acceptance, request_id)}


@app.post("/api/requests/{request_id}/acceptance/repair")
def repair_request_acceptance(
    request_id: str, payload: AcceptanceRepairInput, user: Annotated[dict, Depends(current_user)]
) -> dict:
    can_access_request(user, request_id, allow_acceptance_owner=True)
    repair = learning_call(
        project_learning.create_repair, request_id, user,
        feedback_id=payload.feedback_id, idempotency_key=payload.idempotency_key,
    )
    return {"request": public_request_payload(add_runner_display_state(repair))}


@app.put("/api/requests/{request_id}/acceptance/assignee")
def assign_request_acceptance(
    request_id: str, payload: AcceptanceAssigneeInput, user: Annotated[dict, Depends(current_user)]
) -> dict:
    can_access_request(user, request_id)
    candidate = row("SELECT id FROM users WHERE id=? AND active=1", (payload.user_id,))
    if not candidate:
        raise HTTPException(status_code=422, detail="请选择一个已启用的验收账号")
    return {"acceptance": learning_call(
        project_learning.assign_acceptance_owner, request_id, payload.user_id, user["id"]
    )}


@app.get("/api/admin/project-experiences")
def list_project_experiences(
    _: Annotated[dict, Depends(admin_user)], project_id: int | None = None,
    q: str = "", status: str = "", limit: int = 30, offset: int = 0,
) -> dict:
    return learning_call(
        project_learning.list_experiences, project_id=project_id,
        query=q[:300], status=status, limit=max(1, min(100, limit)), offset=max(0, offset),
    )


@app.get("/api/admin/project-experiences/{experience_id}")
def get_project_experience(experience_id: int, _: Annotated[dict, Depends(admin_user)]) -> dict:
    experience = learning_call(project_learning.get_experience, experience_id)
    if not experience:
        raise HTTPException(status_code=404, detail="项目经验不存在")
    return {"experience": experience}


@app.patch("/api/admin/project-experiences/{experience_id}")
def update_project_experience(
    experience_id: int, payload: ExperienceStatusInput, user: Annotated[dict, Depends(admin_user)]
) -> dict:
    return {"experience": learning_call(
        project_learning.set_experience_status, experience_id, payload.status, user["id"], payload.reason
    )}


@app.post("/api/requests/{request_id}/codex-watch/start", include_in_schema=False)
@app.post("/api/requests/{request_id}/devcore-watch/start")
def start_devcore_watch(request_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    detail = can_access_request(user, request_id)
    if detail["status"] != RunStatus.DEVELOPING.value:
        phase = "分析" if detail.get("task_type") == TaskType.ANALYSIS.value else "研发"
        raise HTTPException(status_code=409, detail=f"DevCore 当前未处于{phase}执行阶段")
    watcher_id, cursor = live_codex_streams.start(request_id)
    return {
        "watcher_id": watcher_id,
        "cursor": cursor,
        "ephemeral": True,
        "message": "仅传输打开窗口后的输出；关闭即停止采集且不保存",
    }


@app.get("/api/requests/{request_id}/codex-watch/{watcher_id}", include_in_schema=False)
@app.get("/api/requests/{request_id}/devcore-watch/{watcher_id}")
def poll_devcore_watch(
    request_id: str,
    watcher_id: str,
    user: Annotated[dict, Depends(current_user)],
    after: int = 0,
) -> dict:
    can_access_request(user, request_id)
    result = live_codex_streams.poll(request_id, watcher_id, max(0, after))
    if result is None:
        raise HTTPException(status_code=410, detail="查看会话已结束，请重新打开")
    return result


@app.post("/api/requests/{request_id}/codex-watch/{watcher_id}/stop", include_in_schema=False)
@app.post("/api/requests/{request_id}/devcore-watch/{watcher_id}/stop")
def stop_devcore_watch(
    request_id: str,
    watcher_id: str,
    user: Annotated[dict, Depends(current_user)],
) -> dict:
    can_access_request(user, request_id)
    live_codex_streams.stop(request_id, watcher_id)
    return {"ok": True}


@app.post("/api/requests/{request_id}/retry")
def retry_request(request_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    original = can_access_request(user, request_id)
    from .services.analysis_sync import report_ready, retry as retry_sync
    if report_ready(original) and not original.get("joint_group_id"):
        return learning_call(retry_sync, request_id, user)
    if original.get("joint_group_id"):
        raise HTTPException(status_code=409, detail="联合研发任务需要按原 TFS 编号整体重新发起，不能只重试其中一个项目")
    if original["status"] != RunStatus.FAILED.value:
        raise HTTPException(status_code=409, detail="只有执行失败的任务可以重新发起")
    if original.get("parent_request_id"):
        new_request_id = learning_call(retry_linked_repair, request_id, user)
        return {"id": new_request_id, "status": RunStatus.QUEUED.value, "work_item_id": original["work_item_id"]}
    project = row("SELECT * FROM projects WHERE id=? AND enabled=1", (original["project_id"],))
    if not project:
        raise HTTPException(status_code=409, detail="原任务所属项目已停用，暂时无法重新发起")
    try:
        new_request_id = create_delivery_request(
            project,
            original["requester_id"],
            original["work_item_id"],
            original["delivery_mode"],
            original.get("notification_emails") or [original["requester_email"]],
            original.get("delivery_options"),
            task_type=original.get("task_type", TaskType.DEVELOPMENT.value),
            launch_actor_id=user["id"],
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="该需求已有正在执行的研发任务") from exc
    add_event(request_id, "request.retried", f"{user['display_name']} 重新发起了任务，新任务 {new_request_id[:8].upper()}")
    add_event(new_request_id, "request.retry_created", f"由失败任务 {request_id[:8].upper()} 重新发起")
    with transaction() as conn:
        conn.execute(
            "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES(?,?,?,?,?,?)",
            (
                user["id"], "request.retry", "delivery_request", new_request_id,
                json.dumps({"source_request_id": request_id}, ensure_ascii=False), utc_now(),
            ),
        )
    return {"id": new_request_id, "status": RunStatus.QUEUED.value, "work_item_id": original["work_item_id"]}


@app.post('/api/requests/{request_id}/retry-analysis-sync')
def retry_analysis_sync(request_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    from .services.analysis_sync import retry
    can_access_request(user, request_id)
    return learning_call(retry, request_id, user)


class StageRecoveryInput(BaseModel):
    action: Literal["retry_deployment", "retry_delivery_sync"]


@app.post('/api/requests/{request_id}/recover-stage')
def recover_request_stage(request_id: str, payload: StageRecoveryInput, user: Annotated[dict, Depends(current_user)]) -> dict:
    can_access_request(user, request_id)
    return {"control": learning_call(task_controls.queue, request_id, payload.action, user)}


@app.post('/api/requests/{request_id}/restart')
def restart_request(request_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    can_access_request(user, request_id)
    return {'control': learning_call(task_controls.queue, request_id, 'restart', user)}


@app.post('/api/requests/{request_id}/rollback')
def rollback_request(request_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    can_access_request(user, request_id)
    return {'control': learning_call(task_controls.queue, request_id, 'rollback', user)}


class ControlClaimInput(BaseModel):
    runner_id: str
    active_ids: list[str] = Field(default_factory=list, max_length=10)
    supports_stage_recovery: bool = False


class ControlUpdateInput(BaseModel):
    status: Literal['running', 'waiting_merge', 'completed', 'failed']
    message: str = Field(max_length=3000)
    result: dict = Field(default_factory=dict)


@app.post('/api/runner/controls/claim', dependencies=[Depends(runner_auth)])
def runner_claim_control(payload: ControlClaimInput) -> dict:
    return {'control': task_controls.claim(payload.runner_id, payload.active_ids, supports_stage_recovery=payload.supports_stage_recovery)}


@app.patch('/api/runner/controls/{control_id}', dependencies=[Depends(runner_auth)])
def runner_update_control(control_id: str, payload: ControlUpdateInput) -> dict:
    if not row('SELECT 1 FROM request_controls WHERE id=?', (control_id,)):
        raise HTTPException(status_code=404, detail='操作不存在')
    task_controls.update(control_id, **payload.model_dump())
    return {'ok': True}


@app.post('/api/runner/controls/{control_id}/restart', dependencies=[Depends(runner_auth)])
def runner_restart_control(control_id: str) -> dict:
    return {'id': learning_call(task_controls.restart, control_id)}


@app.get('/api/runner/requests/{request_id}/status', dependencies=[Depends(runner_auth)])
def runner_request_status(request_id: str) -> dict:
    return row('SELECT status FROM delivery_requests WHERE id=?', (request_id,)) or {'status': None}


def retry_linked_repair(request_id: str, user: dict) -> str:
    """Queue a fresh repair attempt with its frozen scope in the same transaction."""
    with transaction() as conn:
        # Serialize across processes as well as the in-process store lock. The runner
        # must never observe a queued row before its repair context/items are copied.
        conn.execute("BEGIN IMMEDIATE")
        source_row = conn.execute("SELECT * FROM delivery_requests WHERE id=?", (request_id,)).fetchone()
        if not source_row:
            raise LookupError("原返修任务不存在")
        original = dict(source_row)
        if user["role"] != "admin" and original["requester_id"] != user["id"]:
            raise PermissionError("无权重试该任务")
        if original["status"] != RunStatus.FAILED.value or not original.get("parent_request_id"):
            raise RuntimeError("仅执行失败的关联返修可按此方式重试")
        context = json_value(original.get("repair_context"), {})
        feedback_id = context.get("feedback_id")
        link = conn.execute("SELECT * FROM acceptance_repairs WHERE feedback_id=?", (feedback_id,)).fetchone()
        if not link:
            raise RuntimeError("返修缺少原始验收反馈关联，无法安全重试")
        if link["request_id"] != request_id:
            latest = conn.execute("SELECT repair_context FROM delivery_requests WHERE id=?", (link["request_id"],)).fetchone()
            latest_context = json_value(latest["repair_context"], {}) if latest else {}
            if latest_context.get("retry_of_request_id") == request_id:
                return link["request_id"]
            raise RuntimeError("该返修已有后续尝试，请在最新任务上继续操作")
        parent = conn.execute("SELECT * FROM delivery_requests WHERE id=?", (original["parent_request_id"],)).fetchone()
        if not parent or parent["status"] != RunStatus.DELIVERED.value or (
            parent["project_id"] != original["project_id"] or parent["work_item_id"] != original["work_item_id"]
        ):
            raise RuntimeError("返修缺少同项目、同需求的已交付原任务")
        project_row = conn.execute("SELECT * FROM projects WHERE id=? AND enabled=1", (original["project_id"],)).fetchone()
        if not project_row:
            raise RuntimeError("原任务所属项目已停用，暂时无法重新发起")
        if conn.execute(
            """SELECT 1 FROM delivery_requests WHERE project_id=? AND work_item_id=?
               AND status NOT IN ('delivered','failed','rejected','cancelled')""",
            (original["project_id"], original["work_item_id"]),
        ).fetchone():
            raise RuntimeError("该需求已有正在执行的研发任务")
        if not json_value(original.get("failed_item_ids"), []) or not conn.execute(
            "SELECT 1 FROM acceptance_items WHERE request_id=?", (request_id,),
        ).fetchone():
            raise RuntimeError("返修缺少未通过项或冻结验收清单，无法安全重试")
        project = dict(project_row)
        now = utc_now()
        new_request_id = str(uuid.uuid4())
        context.update({
            "retry_of_request_id": request_id,
            "retry_attempt": int(context.get("retry_attempt") or 0) + 1,
        })
        fields = {name: original.get(name) for name in (
            "work_item_id", "work_item_revision", "project_id", "requester_id", "acceptance_owner_id",
            "delivery_mode", "title", "requirement_summary", "notification_emails", "delivery_options", "task_type",
            "parent_request_id", "root_request_id", "repair_round", "failed_item_ids", "protected_item_ids",
        )}
        fields.update({
            "id": new_request_id, "runner_id": project.get("runner_id") or original["runner_id"],
            "status": RunStatus.QUEUED.value, "current_step": "validate", "progress": 0,
            "policy_snapshot": json.dumps(project_for_api(project), ensure_ascii=False),
            "repair_context": json.dumps(context, ensure_ascii=False), "created_at": now, "updated_at": now,
        })
        conn.execute(
            f"INSERT INTO delivery_requests({','.join(fields)}) VALUES({','.join('?' for _ in fields)})",
            tuple(fields.values()),
        )
        conn.executemany(
            "INSERT INTO delivery_steps(request_id,step_code,name,status) VALUES(?,?,?,'pending')",
            [(new_request_id, code, name) for code, name in PIPELINE_STEPS],
        )
        conn.execute(
            """INSERT INTO acceptance_items(request_id,item_id,position,criterion,requirement_revision,source,created_at)
               SELECT ?,item_id,position,criterion,requirement_revision,source,? FROM acceptance_items WHERE request_id=?""",
            (new_request_id, now, request_id),
        )
        conn.execute("UPDATE acceptance_repairs SET request_id=? WHERE feedback_id=?", (new_request_id, feedback_id))
        for target_id, event_type, message in (
            (request_id, "request.retried", f"{user['display_name']} 保留验收范围重新发起返修，新任务 {new_request_id[:8].upper()}"),
            (new_request_id, "request.retry_created", f"由失败返修 {request_id[:8].upper()} 重新发起，保留原验收反馈和已通过功能保护范围"),
        ):
            conn.execute(
                "INSERT INTO delivery_events(request_id,level,event_type,message,metadata,created_at) VALUES(?,?,?,?,?,?)",
                (target_id, "info", event_type, message, json.dumps({"source_request_id": request_id, "feedback_id": feedback_id}), now),
            )
        conn.execute(
            "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES(?,?,?,?,?,?)",
            (user["id"], "request.retry", "delivery_request", new_request_id,
             json.dumps({"source_request_id": request_id, "parent_request_id": original["parent_request_id"], "feedback_id": feedback_id}), now),
        )
        queue_task_start_email(conn, new_request_id, user["id"], now, task_type=fields["task_type"])
        return new_request_id


@app.post("/api/requests/{request_id}/supplement")
def supplement_request(
    request_id: str,
    payload: SupplementInput,
    user: Annotated[dict, Depends(current_user)],
) -> dict:
    detail = can_access_request(user, request_id)
    if detail["status"] != RunStatus.WAITING_INPUT.value:
        raise HTTPException(status_code=409, detail="当前任务不处于待补充状态")
    expected = {
        str(item.get("id") or ""): item
        for item in detail.get("supplement_requests", [])
        if isinstance(item, dict) and item.get("id")
    }
    provided = {item.id: item.answer.strip() for item in payload.answers if item.answer.strip()}
    unknown = sorted(set(provided) - set(expected))
    if unknown:
        raise HTTPException(status_code=422, detail=f"包含未知补充项：{', '.join(unknown)}")
    missing = [
        item_id
        for item_id, item in expected.items()
        if item.get("required", True) and not provided.get(item_id)
    ]
    if missing:
        questions = "、".join(str(expected[item_id].get("question") or item_id) for item_id in missing)
        raise HTTPException(status_code=422, detail=f"请完成必填补充项：{questions}")
    answers = [{"id": item_id, "answer": answer} for item_id, answer in provided.items()]
    now = utc_now()
    update_request(
        request_id,
        supplement_answers=answers,
        supplemented_at=now,
        status=RunStatus.QUEUED.value,
        current_step="validate",
        progress=4,
        completed_at=None,
        next_poll_at=None,
        error_message="",
    )
    update_step(request_id, "clarify", "completed", f"{user['display_name']} 已补充 {len(answers)} 项信息，任务重新进入研发队列")
    add_event(
        request_id,
        "development.input_supplied",
        f"{user['display_name']} 已提交补充信息，任务将继续研发",
        metadata={"answer_ids": list(provided)},
    )
    with transaction() as conn:
        conn.execute(
            "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES(?,?,?,?,?,?)",
            (
                user["id"], "request.supplement", "delivery_request", request_id,
                json.dumps({"answer_ids": list(provided)}, ensure_ascii=False), now,
            ),
        )
    return {"id": request_id, "status": RunStatus.QUEUED.value}


@app.post("/api/requests/{request_id}/continue")
def continue_waiting_approval_request(
    request_id: str,
    payload: ContinueRequestInput,
    user: Annotated[dict, Depends(admin_user)],
) -> dict:
    """Resume the same workspace and DevCore session after an administrator reviews a blocker."""
    detail = can_access_request(user, request_id)
    if detail["status"] != RunStatus.WAITING_APPROVAL.value and not recoverable_preflight_failure(detail):
        raise HTTPException(status_code=409, detail="只有待确认任务或提交前读取连接失败的任务可以在原现场继续")
    if not detail.get("codex_thread_id") or not detail.get("repository_states"):
        raise HTTPException(status_code=409, detail="当前任务没有可恢复的 DevCore 会话或隔离工作区")

    prompt = payload.prompt.strip() or (
        "请基于现有代码和验证结果继续解决当前阻塞风险。所有项目均不得把真实页面截图作为"
        "交付依据或阻塞门禁；请使用 production 构建、真实路由、自动断言、资源哈希和部署检查"
        "等可复核证据继续，不要仅因浏览器或截图工具不可用再次阻断。"
    )
    continuation_id = f"admin-continue-{uuid.uuid4().hex[:12]}"
    continuation_request = {
        "id": continuation_id,
        "question": "管理员继续执行指示",
        "reason": str(detail.get("error_message") or "任务在研发风险门禁处暂停"),
        "suggested_answer": "结合当前阻塞原因继续修改、自检，并重新提交结构化研发结论。",
        "required": True,
    }
    supplement_requests = [
        item for item in detail.get("supplement_requests") or [] if isinstance(item, dict)
    ]
    supplement_answers = [
        item for item in detail.get("supplement_answers") or [] if isinstance(item, dict)
    ]
    supplement_requests.append(continuation_request)
    supplement_answers.append({"id": continuation_id, "answer": prompt})

    # An administrator-initiated continuation explicitly adopts the latest synced
    # project policy. This lets corrected machine gates apply to an already paused task.
    latest_project = row("SELECT * FROM projects WHERE id=? AND enabled=1", (detail["project_id"],))
    if not latest_project:
        raise HTTPException(status_code=409, detail="任务所属项目已停用，无法继续执行")
    latest_policy = project_for_api(latest_project)
    now = utc_now()
    update_request(
        request_id,
        policy_snapshot=latest_policy,
        supplement_requests=supplement_requests,
        supplement_answers=supplement_answers,
        supplemented_at=now,
        status=RunStatus.QUEUED.value,
        current_step="validate",
        progress=4,
        completed_at=None,
        next_poll_at=None,
        error_message="",
    )
    update_step(request_id, "develop", "pending", f"{user['display_name']} 已要求继续尝试解决阻塞风险")
    add_event(
        request_id,
        "development.admin_continued",
        f"{user['display_name']} 已确认继续执行，任务将复用原隔离工作区和 DevCore 会话",
        metadata={"continuation_id": continuation_id, "policy_refreshed": True},
    )
    with transaction() as conn:
        conn.execute(
            "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES(?,?,?,?,?,?)",
            (
                user["id"], "request.continue", "delivery_request", request_id,
                json.dumps(
                    {
                        "continuation_id": continuation_id,
                        "prompt": prompt,
                        "previous_error": detail.get("error_message") or "",
                        "policy_refreshed": True,
                    },
                    ensure_ascii=False,
                ),
                now,
            ),
        )
    return {"id": request_id, "status": RunStatus.QUEUED.value}


@app.post("/api/requests/{request_id}/cancel")
def cancel_request(request_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    detail = can_access_request(user, request_id)
    joint_group_id = str(detail.get("joint_group_id") or "")
    if joint_group_id:
        intake = request_intake_detail(joint_group_id) or {}
        if intake.get("status") in {"delivered", "failed", "cancelled"}:
            raise HTTPException(status_code=409, detail="联合研发任务已经结束")
        completed_at = utc_now()
        children = joint_group_children(joint_group_id)
        for child in children:
            if child["status"] in {"delivered", "failed", "rejected", "cancelled"}:
                continue
            learning_call(task_controls.queue, child['id'], 'cancel', user)
            add_event(
                child["id"],
                "joint.request_cancelled",
                f"{user['display_name']} 取消了整个联合研发任务",
                level="warning",
                metadata={"joint_group_id": joint_group_id},
            )
        with transaction() as conn:
            conn.execute(
                """UPDATE request_intakes SET status='cancelled',error_message=?,completed_at=?,updated_at=?
                   WHERE id=?""",
                (f"{user['display_name']} 取消了联合研发任务", completed_at, completed_at, joint_group_id),
            )
        try:
            send_joint_email(joint_group_id, terminal_status="cancelled")
        except Exception as exc:
            add_event(request_id, "mail.terminal_failed", f"联合任务取消通知邮件发送失败：{str(exc)[:1000]}", level="error")
        return {"ok": True, "joint": True}
    if detail["status"] in {"delivered", "failed", "rejected", "cancelled"}:
        raise HTTPException(status_code=409, detail="任务已经结束")
    control = learning_call(task_controls.queue, request_id, 'cancel', user)
    add_event(request_id, "request.cancelled", f"{user['display_name']} 取消了任务", level="warning")
    try:
        if send_cloud_email(request_id, action_required=False, terminal=True):
            add_event(request_id, "mail.terminal_sent", "已发送任务取消通知邮件", level="warning")
    except Exception as exc:
        add_event(request_id, "mail.terminal_failed", f"任务取消通知邮件发送失败：{str(exc)[:1000]}", level="error")
    return {"ok": True, "control": control}


@app.post("/api/requests/{request_id}/simulate-merge")
def simulate_merge(request_id: str, user: Annotated[dict, Depends(admin_user)]) -> dict:
    detail = can_access_request(user, request_id)
    if not detail["policy_snapshot"].get("simulation_mode") or detail["status"] != "waiting_merge":
        raise HTTPException(status_code=409, detail="只有演示模式下等待合并的任务可使用此操作")
    update_request(request_id, merge_commit="demo-merge-" + request_id.replace("-", "")[:12], next_poll_at=utc_now())
    worker.process_once()
    return {"ok": True}


@app.post("/api/runner/heartbeat", dependencies=[Depends(runner_auth)])
def runner_heartbeat(payload: RunnerHeartbeat) -> dict:
    now = utc_now()
    with transaction() as conn:
        from .services.execution_recovery import session_conflict
        previous = conn.execute('SELECT * FROM runners WHERE runner_id=?', (payload.runner_id,)).fetchone()
        if session_conflict(dict(previous) if previous else None, payload.execution_session_id):
            raise HTTPException(status_code=409, detail='上一执行器会话仍有有效活跃心跳，稍后再尝试接管')
        conn.execute(
            """INSERT INTO runners(runner_id,hostname,version,state,current_request_id,last_seen_at,detail)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(runner_id) DO UPDATE SET hostname=excluded.hostname,version=excluded.version,
               state=excluded.state,current_request_id=excluded.current_request_id,last_seen_at=excluded.last_seen_at,
               detail=excluded.detail""",
            (
                payload.runner_id,
                payload.hostname,
                payload.version,
                payload.state,
                payload.current_request_id,
                now,
                json.dumps(
                    {
                        "codex_usage": payload.codex_usage,
                        "current_request_ids": list(dict.fromkeys(payload.current_request_ids)),
                        "max_concurrency": payload.max_concurrency,
                        "execution_session_id": payload.execution_session_id,
                        "system_release_targets": {
                            key: target.model_dump() for key, target in payload.system_release_targets.items()
                        },
                        "system_package_targets": {
                            key: target.model_dump() for key, target in payload.system_package_targets.items()
                        },
                    },
                    ensure_ascii=False,
                ),
            ),
        )
    return {"ok": True, "server_time": now}


@app.post('/api/runner/recover-interrupted', dependencies=[Depends(runner_auth)])
def runner_recover_interrupted(payload: RunnerHeartbeat) -> dict:
    from .services.execution_recovery import recover
    try:
        return recover(payload.runner_id, payload.execution_session_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/runner/intakes/claim", dependencies=[Depends(runner_auth)])
def runner_claim_intake(payload: RunnerIdentity) -> dict:
    return {"intake": claim_request_intake(payload.runner_id)}


@app.post("/api/runner/intakes/{intake_id}/route", dependencies=[Depends(runner_auth)])
def runner_route_intake(intake_id: str, payload: RunnerIntakeRoute) -> dict:
    intake = request_intake_detail(intake_id)
    if not intake:
        raise HTTPException(status_code=404, detail="自动识别任务不存在")
    if intake["runner_id"] != payload.runner_id:
        raise HTTPException(status_code=403, detail="该自动识别任务不属于当前执行器")
    if intake["status"] == "routed":
        request_ids = intake.get("result_request_ids") or (
            [intake["result_request_id"]] if intake.get("result_request_id") else []
        )
        return {"ok": True, "request_id": intake.get("result_request_id"), "request_ids": request_ids}
    if intake["status"] != "claimed":
        raise HTTPException(status_code=409, detail="自动识别任务当前不可提交结果")

    project_keys = list(dict.fromkeys(payload.project_keys or ([payload.project_key] if payload.project_key else [])))
    if not project_keys:
        message = payload.error_message or "未找到符合准入范围的自动研发项目"
        with transaction() as conn:
            conn.execute(
                "UPDATE request_intakes SET status='failed',error_message=?,updated_at=? WHERE id=?",
                (message, utc_now(), intake_id),
            )
        return {"ok": True, "request_id": None, "request_ids": []}

    placeholders = ",".join("?" for _ in project_keys)
    project_rows = rows(
        f"SELECT * FROM projects WHERE project_key IN ({placeholders}) AND runner_id=? AND enabled=1",
        (*project_keys, payload.runner_id),
    )
    project_lookup = {item["project_key"]: item for item in project_rows}
    missing_keys = [key for key in project_keys if key not in project_lookup]
    if missing_keys:
        message = f"本机识别到项目 {'、'.join(missing_keys)}，但云端目录不存在或已停用"
        with transaction() as conn:
            conn.execute(
                "UPDATE request_intakes SET status='failed',error_message=?,updated_at=? WHERE id=?",
                (message, utc_now(), intake_id),
            )
        return {"ok": True, "request_id": None, "request_ids": []}
    selected_projects = [project_lookup[key] for key in project_keys]
    classification = [
        item
        for item in payload.classification
        if str(item.get("project_key") or "") in project_lookup
    ]
    try:
        if len(selected_projects) == 1:
            project = selected_projects[0]
            request_ids = [
                create_delivery_request(
                    project,
                    intake["requester_id"],
                    intake["work_item_id"],
                    project["delivery_mode"],
                    intake["notification_emails"],
                    intake.get("delivery_options"),
                    task_type=intake.get("task_type", TaskType.DEVELOPMENT.value),
                )
            ]
        else:
            request_ids = create_joint_delivery_requests(
                selected_projects,
                intake["requester_id"],
                intake["work_item_id"],
                intake["notification_emails"],
                intake.get("delivery_options"),
                intake_id,
                classification,
                intake.get("task_type", TaskType.DEVELOPMENT.value),
            )
    except sqlite3.IntegrityError:
        message = "该需求已有正在执行的研发任务"
        with transaction() as conn:
            conn.execute(
                "UPDATE request_intakes SET status='failed',error_message=?,updated_at=? WHERE id=?",
                (message, utc_now(), intake_id),
            )
        return {"ok": True, "request_id": None, "request_ids": []}
    with transaction() as conn:
        conn.execute(
            """UPDATE request_intakes SET status='routed',result_request_id=?,result_request_ids=?,
                   matched_project_keys=?,classification_summary=?,title=?,error_message='',updated_at=?
               WHERE id=?""",
            (
                request_ids[0],
                json.dumps(request_ids, ensure_ascii=False),
                json.dumps(project_keys, ensure_ascii=False),
                json.dumps(classification, ensure_ascii=False),
                payload.work_item_title,
                utc_now(),
                intake_id,
            ),
        )
    return {
        "ok": True,
        "request_id": request_ids[0],
        "request_ids": request_ids,
        "joint": len(request_ids) > 1,
    }


@app.post("/api/runner/claim", dependencies=[Depends(runner_auth)])
def runner_claim(payload: RunnerIdentity) -> dict:
    """Atomically reserve one queued request for its configured local runner."""
    with transaction() as conn:
        item = conn.execute(
            """SELECT id FROM delivery_requests r WHERE runner_id=? AND status='queued'
               AND NOT EXISTS (SELECT 1 FROM request_controls c JOIN delivery_requests s ON s.id=c.request_id
                 WHERE s.project_id=r.project_id AND c.action='rollback' AND c.status IN ('running','waiting_merge'))
               ORDER BY created_at LIMIT 1""",
            (payload.runner_id,),
        ).fetchone()
        if not item:
            return {"request": None}
        now = utc_now()
        changed = conn.execute(
            """UPDATE delivery_requests SET status='validating',started_at=COALESCE(started_at,?),updated_at=?
               WHERE id=? AND status='queued'""",
            (now, now, item["id"]),
        ).rowcount
        if not changed:
            return {"request": None}
        conn.execute(
            "INSERT INTO delivery_events(request_id,level,event_type,message,created_at) VALUES(?,?,?,?,?)",
            (item["id"], "info", "runner.claimed", f"本机执行器 {payload.runner_id} 已领取任务", now),
        )
    return {"request": request_detail(item["id"])}


@app.get("/api/runner/pollable", dependencies=[Depends(runner_auth)])
def runner_pollable(runner_id: str) -> dict:
    now = utc_now()
    lease_until = (datetime.now(UTC) + timedelta(seconds=max(60, settings.poll_seconds * 3))).isoformat()
    with transaction() as conn:
        item = conn.execute(
            """SELECT id FROM delivery_requests WHERE runner_id=? AND status IN ('waiting_merge','waiting_release','waiting_retry','waiting_analysis_sync')
               AND (next_poll_at IS NULL OR next_poll_at<=?) ORDER BY updated_at LIMIT 1""",
            (runner_id, now),
        ).fetchone()
        if item:
            conn.execute(
                "UPDATE delivery_requests SET next_poll_at=?,updated_at=? WHERE id=? AND status IN ('waiting_merge','waiting_release','waiting_retry','waiting_analysis_sync')",
                (lease_until, now, item["id"]),
            )
    return {"request": request_detail(item["id"]) if item else None}


@app.get("/api/runner/tasks", dependencies=[Depends(runner_auth)])
def runner_tasks(runner_id: str, limit: int = 80) -> dict:
    limit = max(1, min(120, limit))
    tasks = rows(
        """SELECT r.id,r.work_item_id,r.title,r.status,r.current_step,r.delivery_mode,r.task_type,
                  r.joint_group_id,r.joint_project_index,r.joint_project_count,
                  r.created_at,r.updated_at,r.started_at,r.completed_at,r.error_message,
                  p.name project_name,u.display_name requester_name,
                  (SELECT e.message FROM delivery_events e WHERE e.request_id=r.id ORDER BY e.id DESC LIMIT 1) current_activity
           FROM delivery_requests r
           JOIN projects p ON p.id=r.project_id
           JOIN users u ON u.id=r.requester_id
           WHERE r.runner_id=? ORDER BY r.updated_at DESC LIMIT ?""",
        (runner_id, limit),
    )
    return {"tasks": tasks}


@app.get("/api/runner/request-history", dependencies=[Depends(runner_auth)])
def runner_request_history(
    project_key: str,
    work_item_id: int,
    request_id: str = "",
    limit: int = 8,
) -> dict:
    if not row("SELECT 1 FROM projects WHERE project_key=?", (project_key,)):
        raise HTTPException(status_code=404, detail="项目不存在")
    return {
        "history": prior_request_history(
            project_key,
            work_item_id,
            exclude_request_id=request_id,
            limit=limit,
        )
    }


@app.get("/api/runner/requests/{request_id}", dependencies=[Depends(runner_auth)])
def runner_get_request(request_id: str) -> dict:
    return {"request": runner_request(request_id)}


@app.post("/api/runner/requests/{request_id}/acceptance", dependencies=[Depends(runner_auth)])
def runner_ensure_acceptance(request_id: str, payload: RunnerAcceptanceInput) -> dict:
    runner_request(request_id)
    return {"acceptance": learning_call(
        project_learning.ensure_acceptance, request_id, payload.criteria,
        revision=payload.revision, source=payload.source,
    )}


@app.get("/api/runner/project-experiences", dependencies=[Depends(runner_auth)])
def runner_relevant_experiences(
    project_key: str, work_item_id: int, q: str = "", request_id: str = "", limit: int = 5,
) -> dict:
    if not row("SELECT 1 FROM projects WHERE project_key=?", (project_key,)):
        raise HTTPException(status_code=404, detail="项目不存在")
    if request_id:
        detail = runner_request(request_id)
        if detail["project_key"] != project_key or detail["work_item_id"] != work_item_id:
            raise HTTPException(status_code=422, detail="经验检索必须与当前任务的项目和需求一致")
    return {"lessons": learning_call(
        project_learning.retrieve_lessons, project_key, work_item_id, q[:12000],
        request_id=request_id, limit=max(1, min(10, limit)),
    )}


@app.post("/api/runner/project-experiences/search", dependencies=[Depends(runner_auth)])
def runner_search_experiences(payload: RunnerExperienceSearchInput) -> dict:
    return runner_relevant_experiences(
        payload.project_key, payload.work_item_id, payload.query, payload.request_id, payload.limit,
    )


@app.post("/api/runner/requests/{request_id}/experience", dependencies=[Depends(runner_auth)])
def runner_sync_experience(request_id: str) -> dict:
    runner_request(request_id)
    return {"experience": learning_call(project_learning.sync_experience, request_id)}


@app.get("/api/runner/requests/{request_id}/codex-watch/active", dependencies=[Depends(runner_auth)])
def runner_codex_watch_active(request_id: str) -> dict:
    runner_request(request_id)
    return {"active": live_codex_streams.active(request_id)}


@app.post("/api/runner/requests/{request_id}/codex-watch/events", dependencies=[Depends(runner_auth)])
def runner_publish_codex_events(request_id: str, payload: RunnerLiveCodexEvents) -> dict:
    runner_request(request_id)
    accepted = live_codex_streams.publish_many(
        request_id,
        [event.model_dump(mode="json") for event in payload.events],
    )
    return {"ok": True, "accepted": accepted}


RUNNER_MUTABLE_FIELDS = {
    "work_item_revision", "title", "requirement_summary", "status", "current_step", "progress",
    "branch_name", "base_commit", "commit_hash", "pr_id", "pr_url", "merge_commit", "codex_thread_id",
    "result_summary", "error_message", "repository_states", "started_at", "completed_at", "next_poll_at", "email_sent_at",
    "repository_plan",
    "supplement_requests", "supplement_answers", "supplement_requested_at", "supplemented_at",
    "analysis_result", "history_context", "acceptance_ledger", "quality_gate_result",
    "project_retrospective", "lesson_usage", "project_lesson_context",
    "recovery_context",
}


@app.patch("/api/runner/requests/{request_id}", dependencies=[Depends(runner_auth)])
def runner_update_request(request_id: str, payload: RunnerRequestUpdate) -> dict:
    runner_request(request_id)
    unknown = set(payload.fields) - RUNNER_MUTABLE_FIELDS
    if unknown:
        raise HTTPException(status_code=400, detail=f"不允许更新字段：{', '.join(sorted(unknown))}")
    update_request(request_id, **payload.fields)
    return {"ok": True}


@app.post("/api/runner/requests/{request_id}/verified-release", dependencies=[Depends(runner_auth)])
def runner_record_verified_release(request_id: str, payload: RunnerVerifiedRelease) -> dict:
    runner_request(request_id)
    from .services.verified_release import record
    try:
        return record(request_id, payload.result)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/runner/requests/{request_id}/workflow-release", dependencies=[Depends(runner_auth)])
def runner_record_workflow_release(request_id: str, payload: RunnerWorkflowRelease) -> dict:
    runner_request(request_id)
    from .services.release_delivery import record
    return learning_call(record, request_id, payload.result, batch_id=payload.batch_id)


@app.patch("/api/runner/requests/{request_id}/steps/{step_code}", dependencies=[Depends(runner_auth)])
def runner_update_step(request_id: str, step_code: str, payload: RunnerStepUpdate) -> dict:
    runner_request(request_id)
    if not row("SELECT 1 FROM delivery_steps WHERE request_id=? AND step_code=?", (request_id, step_code)):
        raise HTTPException(status_code=404, detail="步骤不存在")
    update_step(request_id, step_code, payload.status, payload.message)
    return {"ok": True}


@app.post("/api/runner/requests/{request_id}/events", dependencies=[Depends(runner_auth)])
def runner_add_event(request_id: str, payload: RunnerEventInput) -> dict:
    runner_request(request_id)
    add_event(
        request_id,
        payload.event_type,
        payload.message,
        level=payload.level,
        metadata=payload.metadata,
        event_id=payload.event_id,
    )
    return {"ok": True}


@app.post("/api/runner/requests/{request_id}/artifacts", dependencies=[Depends(runner_auth)])
async def runner_upload_artifact(
    request_id: str,
    kind: Annotated[str, Form(min_length=1, max_length=80)],
    name: Annotated[str, Form(min_length=1, max_length=300)],
    external_url: Annotated[str, Form()] = "",
    file: Annotated[UploadFile | None, File()] = None,
) -> dict:
    runner_request(request_id)
    if file is None and not external_url:
        raise HTTPException(status_code=400, detail="必须上传文件或提供外部链接")
    if kind == "menu_link":
        from .services.menu_links import menu_path
        name = external_url = menu_path(external_url)
        if not name or file is not None:
            raise HTTPException(status_code=422, detail="菜单链接仅接受应用相对路径或 Vue 路由")
    script_kind = kind if kind in {"sql", "rollback_note"} else ""
    if name.casefold().endswith(".sql"):
        script_kind = "sql"
    if script_kind and (changed_asset_kind(name, declared_kind=kind) != script_kind or kind != script_kind):
        raise HTTPException(status_code=422, detail="交付脚本或回退说明的类型与文件名不符")
    if script_kind and file is not None and external_url:
        raise HTTPException(status_code=400, detail="交付脚本或回退说明只接受一个文件来源")
    max_bytes = settings.max_artifact_mb * 1024 * 1024

    def check_script(content: bytes) -> None:
        try:
            problem = delivery_script_problem(script_kind, decode_artifact_text(content))
        except ArtifactContentError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if problem:
            raise HTTPException(status_code=422, detail=problem)

    local_path = ""
    if file is not None:
        safe_name = re.sub(r"[^\w.()\-\u4e00-\u9fff]+", "_", Path(name).name, flags=re.UNICODE)[:220] or "artifact.bin"
        target_dir = settings.delivery_dir / request_id / "uploads"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{uuid.uuid4().hex[:12]}-{safe_name}"
        size = 0
        try:
            with target.open("xb") as stream:
                while chunk := await file.read(1024 * 1024):
                    size += len(chunk)
                    if size >= max_bytes:
                        raise HTTPException(status_code=413, detail=f"单个产物必须小于 {settings.max_artifact_mb} MB")
                    stream.write(chunk)
            if script_kind:
                await run_in_threadpool(lambda: check_script(target.read_bytes()))
        except Exception:
            target.unlink(missing_ok=True)
            raise
        finally:
            await file.close()
        local_path = str(target)
    elif script_kind:
        try:
            content = await run_in_threadpool(read_oss_artifact, external_url, max_bytes)
        except ArtifactContentError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        if len(content) == max_bytes:
            raise HTTPException(status_code=413, detail=f"单个产物必须小于 {settings.max_artifact_mb} MB")
        await run_in_threadpool(check_script, content)
    artifact_id = add_artifact(request_id, kind, name, local_path, external_url)
    return {"artifact_id": artifact_id}


@app.post("/api/runner/requests/{request_id}/notify", dependencies=[Depends(runner_auth)])
def runner_notify(request_id: str, payload: RunnerNotifyInput) -> dict:
    detail = runner_request(request_id)
    sent = send_cloud_email(
        request_id,
        action_required=payload.action_required,
        terminal=payload.terminal,
    )
    if sent:
        event_type = "mail.terminal_sent" if payload.terminal else (
            "mail.action_required" if payload.action_required else "mail.delivery_sent"
        )
        message = "已发送任务终态通知邮件" if payload.terminal else (
            "已发送待补充信息邮件"
            if payload.action_required and detail["status"] == RunStatus.WAITING_INPUT.value
            else ("已发送 PR 待审核邮件" if payload.action_required else "已发送最终交付邮件")
        )
        add_event(request_id, event_type, message, level="warning" if payload.terminal else "info")
    return {"ok": True, "sent": sent}


@app.post("/api/runner/requests/{request_id}/review-permission-notify", dependencies=[Depends(runner_auth)])
def runner_notify_review_permission(request_id: str) -> dict:
    from .services.pr_permission_mail import queue
    return {"queued_pr_ids": learning_call(queue, request_id)}


@app.post("/api/runner/requests/{request_id}/joint-review-notify", dependencies=[Depends(runner_auth)])
def runner_notify_joint_review(request_id: str) -> dict:
    child = runner_request(request_id)
    joint_group_id = str(child.get("joint_group_id") or "")
    if not joint_group_id:
        return {"ok": True, "joint": False, "sent": False}
    children = joint_group_children(joint_group_id)
    product_review_children = [
        item
        for item in children
        if item.get("delivery_mode") == DeliveryMode.PRODUCT_MANUAL_REVIEW.value
    ]
    ready_statuses = {"waiting_merge", "delivered"}
    if not product_review_children or any(
        item["status"] not in ready_statuses for item in product_review_children
    ):
        return {
            "ok": True,
            "joint": True,
            "sent": False,
            "waiting_request_ids": [
                item["id"] for item in product_review_children if item["status"] not in ready_statuses
            ],
        }
    sent = send_joint_email(joint_group_id, action_required=True)
    if sent:
        for item in children:
            add_event(
                item["id"],
                "joint.mail.action_required",
                f"已统一发送 {len(product_review_children)} 个产品审核项目的 PR 待合并邮件",
                metadata={"joint_group_id": joint_group_id},
            )
    return {"ok": True, "joint": True, "sent": sent}


@app.post("/api/runner/requests/{request_id}/joint-finalize", dependencies=[Depends(runner_auth)])
def runner_finalize_joint(request_id: str) -> dict:
    child = runner_request(request_id)
    joint_group_id = str(child.get("joint_group_id") or "")
    if not joint_group_id:
        return {"ok": True, "joint": False, "finalized": False}
    children = joint_group_children(joint_group_id)
    terminal_statuses = {"delivered", "failed", "rejected", "cancelled"}
    pending = [item for item in children if item["status"] not in terminal_statuses]
    if pending:
        return {
            "ok": True,
            "joint": True,
            "finalized": False,
            "pending_request_ids": [item["id"] for item in pending],
        }
    with transaction() as conn:
        claimed = conn.execute(
            """UPDATE request_intakes SET status='finalizing',updated_at=?
               WHERE id=? AND status='routed'""",
            (utc_now(), joint_group_id),
        ).rowcount
    if not claimed:
        intake = request_intake_detail(joint_group_id) or {}
        return {
            "ok": True,
            "joint": True,
            "finalized": intake.get("status") in {"delivered", "failed"},
            "status": intake.get("status"),
        }

    failed_children = [item for item in children if item["status"] != "delivered"]
    completed_at = utc_now()
    if failed_children:
        reason = "；".join(
            f"{item['project_name']}：{item.get('error_message') or item['status']}"
            for item in failed_children
        )[:3000]
        with transaction() as conn:
            conn.execute(
                """UPDATE request_intakes SET status='failed',error_message=?,completed_at=?,updated_at=?
                   WHERE id=?""",
                (reason, completed_at, completed_at, joint_group_id),
            )
        for item in children:
            add_event(
                item["id"],
                "joint.delivery_failed",
                f"联合研发终止：{reason}",
                level="error",
                metadata={"joint_group_id": joint_group_id},
            )
        try:
            send_joint_email(joint_group_id, terminal_status="failed")
        except Exception as exc:
            add_event(request_id, "mail.terminal_failed", f"联合研发终态邮件发送失败：{str(exc)[:1000]}", level="error")
        return {"ok": True, "joint": True, "finalized": True, "status": "failed"}

    aggregate = joint_request_detail(joint_group_id)
    try:
        if aggregate.get("task_type") == TaskType.ANALYSIS.value:
            report_rows = []
            for item in aggregate.get("joint_children") or []:
                result = item.get("analysis_result") or {}
                report = next(
                    (artifact for artifact in item.get("artifacts", []) if artifact.get("kind") == "analysis_report"),
                    None,
                )
                report_url = ArtifactService().artifact_url(report) if report else settings.public_base_url
                report_rows.append(
                    f"<li><strong>{html.escape(str(item.get('project_name') or '项目'))}：</strong>"
                    f"{html.escape(str(result.get('summary') or item.get('result_summary') or '分析完成'))} "
                    f'<a href="{html.escape(str(report_url), quote=True)}">下载报告</a></li>'
                )
            manifest = "<div><p><strong>AutoDev 联合问题分析完成</strong></p><ul>" + "".join(report_rows) + "</ul></div>"
            tfs_result = TfsClient(
                aggregate["policy_snapshot"]["tfs_collection_url"]
            ).complete_analysis(aggregate["work_item_id"], manifest, actual_version="V1.0")
            tfs_result["task_type"] = TaskType.ANALYSIS.value
        else:
            service = ArtifactService()
            if service.consolidate_sql(children[0]["id"], aggregate, joint=True):
                aggregate = joint_request_detail(joint_group_id)
            manifest = service.delivery_manifest_html(aggregate)
            tfs_result = TfsClient(aggregate["policy_snapshot"]["tfs_collection_url"]).complete_delivery(
                aggregate["work_item_id"], manifest, actual_version="V1.0"
            )
    except Exception as exc:
        message = f"联合交付汇总写入 TFS 失败：{str(exc)[:2500]}"
        with transaction() as conn:
            conn.execute(
                """UPDATE request_intakes SET status='failed',error_message=?,completed_at=?,updated_at=?
                   WHERE id=?""",
                (message, completed_at, completed_at, joint_group_id),
            )
        add_event(request_id, "joint.tfs_failed", message, level="error")
        try:
            send_joint_email(joint_group_id, terminal_status="failed")
        except Exception:
            pass
        return {"ok": True, "joint": True, "finalized": True, "status": "failed", "error": message}

    with transaction() as conn:
        conn.execute(
            """UPDATE request_intakes SET status='delivered',error_message='',completed_at=?,updated_at=?
               WHERE id=?""",
            (completed_at, completed_at, joint_group_id),
        )
    for item in children:
        add_event(
            item["id"],
            "joint.delivery_completed",
            (
                "全部联合项目问题分析均已完成，分析报告已统一写入 TFS，需求状态已更新为已解决，实际交付版本 V1.0"
                if aggregate.get("task_type") == TaskType.ANALYSIS.value
                else "全部联合项目均已交付，TFS 已解决、实际交付版本 V1.0 和交付产物已统一更新"
            ),
            metadata={"joint_group_id": joint_group_id, "tfs": tfs_result},
        )
    try:
        send_joint_email(joint_group_id)
    except Exception as exc:
        add_event(request_id, "mail.delivery_failed", f"联合研发最终邮件发送失败：{str(exc)[:1000]}", level="error")
    return {"ok": True, "joint": True, "finalized": True, "status": "delivered"}


@app.post("/api/runner/requests/{request_id}/test-email", dependencies=[Depends(runner_auth)])
def runner_test_email(request_id: str, payload: RunnerTestEmailInput) -> dict:
    detail = runner_request(request_id)
    mailer = Mailer()
    if not mailer.configured():
        raise HTTPException(status_code=503, detail="云端 SMTP 尚未配置")
    title = str(detail.get("title") or "研发任务").strip()[:80]
    subject = f"【AutoDev · 测试邮件】TFS #{detail['work_item_id']}｜{title}"
    mailer.send(to=[payload.recipient], subject=subject, html_body=mailer.delivery_html(detail))
    add_event(request_id, "mail.template_test", "已发送新版交付模板测试邮件")
    return {"ok": True, "recipient": payload.recipient}


@app.get("/api/runner/email-template", dependencies=[Depends(runner_auth)])
def runner_email_template() -> dict:
    return {"template": "mint-editorial", "card_width": 720, "brand_mark": "autodev-email-mark.png"}


@app.get("/api/artifacts/{artifact_id}")
def download_artifact(
    artifact_id: int,
    user: Annotated[dict, Depends(current_user)],
    preview: bool = False,
):
    artifact = row(
        """SELECT a.*,r.requester_id,r.acceptance_owner_id FROM delivery_artifacts a
           JOIN delivery_requests r ON r.id=a.request_id WHERE a.id=?""",
        (artifact_id,),
    )
    if not artifact:
        raise HTTPException(status_code=404, detail="产物不存在")
    related = artifact.get("request_id")
    audit.note(subject=f"交付物 #{artifact_id}", summary=f"关联任务 {related}" if related else "")
    allowed = {artifact["requester_id"]}
    if artifact["kind"] != "joint_sql":
        allowed.add(artifact.get("acceptance_owner_id"))
    if user["role"] != "admin" and user["id"] not in allowed:
        raise HTTPException(status_code=403, detail="无权访问该产物")
    if artifact["kind"] == "menu_link":
        from .services.menu_links import menu_path
        return PlainTextResponse(menu_path(artifact["external_url"] or artifact["name"]))
    if preview and artifact["kind"] not in {"merge_screenshot", business_logic_diagrams.ARTIFACT_KIND}:
        if not text_artifact_previewable(artifact):
            raise HTTPException(status_code=415, detail="该产物不支持在线预览")
        try:
            content, truncated = read_text_preview(artifact, settings.delivery_dir)
        except ArtifactContentError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return PlainTextResponse(content, headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-AutoDev-Preview-Truncated": "true" if truncated else "false",
        })
    if artifact["external_url"]:
        return RedirectResponse(artifact["external_url"])
    path = Path(artifact["local_path"]).resolve()
    delivery_root = settings.delivery_dir.resolve()
    if delivery_root not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="产物文件不存在")
    if preview and artifact["kind"] == "merge_screenshot":
        return FileResponse(path)
    if preview and artifact["kind"] == business_logic_diagrams.ARTIFACT_KIND:
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store",
                                                                  "X-Content-Type-Options": "nosniff"})
    return FileResponse(path, filename=artifact["name"])


@app.get("/official/downloads/AutoDev-iOS-Web-App.mobileconfig", include_in_schema=False)
def official_ios_web_clip() -> Response:
    return Response(
        official_assets.web_clip((ROOT / "app/static/brand/apple-touch-icon.png").read_bytes()), media_type="application/x-apple-aspen-config",
        headers={"Content-Disposition": 'attachment; filename="AutoDev-iOS-Web-App.mobileconfig"'},
    )


def official_package_path(filename: str) -> Path:
    """Prefer the operator's existing download store, then the bundled, versioned client."""
    stored = settings.data_dir / "public-downloads" / filename
    return stored if stored.is_file() else ROOT / "app" / "mobile_packages" / filename


@app.get("/official/downloads/{filename}", include_in_schema=False)
def official_app_download(filename: str, range_header: Annotated[str | None, Header(alias="Range")] = None) -> Response:
    release = OFFICIAL_PACKAGES.get(filename)
    if release is None:
        raise HTTPException(status_code=404, detail="安装包不存在")
    package = official_package_path(filename)
    try:
        with package.open("rb") as stream:
            content = stream.read(release["bytes"] + 1)
    except OSError as exc:
        raise HTTPException(status_code=404, detail="安装包暂不可用") from exc
    if len(content) != release["bytes"] or sha256(content).hexdigest() != release["sha256"]:
        raise HTTPException(status_code=503, detail="安装包校验失败")
    headers = {"Content-Disposition": f'attachment; filename="{filename}"',
               "Cache-Control": "public, max-age=3600"}
    # Signed Windows updates reuse the unchanged film. Serve only a single bounded
    # byte interval, and only after the original package passed full verification.
    if filename.endswith("-Windows-x64-Setup.exe"):
        headers["Accept-Ranges"] = "bytes"
        if range_header:
            total = len(content)
            match = re.fullmatch(r"bytes=([0-9]{1,12})-([0-9]{0,12})", range_header)
            if not match or not (0 <= (start := int(match[1])) <= (end := int(match[2] or total - 1)) < total):
                return Response(status_code=416, headers={"Content-Range": f"bytes */{total}"})
            headers["Content-Range"] = f"bytes {start}-{end}/{total}"
            return Response(content[start:end+1], status_code=206, media_type=release["media_type"], headers=headers)
    return Response(content, media_type=release["media_type"], headers=headers)


@app.get("/api/desktop/update", include_in_schema=False)
def desktop_update() -> dict:
    update = _official_catalog.get("windows_update")
    if not update or update.get("version") != _official_catalog["version"]:
        return {"update": None}
    name = f"AutoDev-{update['version']}-Windows-x64-Setup.exe"
    package = _official_catalog["packages"].get(name)
    if not package or any(update.get(k) != package[k] for k in ("sha256", "bytes")):
        return {"update": None}
    try:
        if official_package_path(name).stat().st_size != package["bytes"]:
            return {"update": None}
    except OSError:
        return {"update": None}
    # Legacy clients deny unknown fields in the signed manifest. The optional
    # top-level hint selects a pinned origin and cannot override a URL.
    result = {"update": update}
    if _official_catalog.get("windows_oss") == windows_distribution.public_url(update["version"],package["sha256"]):
        result["windows_oss"] = True
    return result


@app.get("/api/mobile/update", include_in_schema=False)
def mobile_update(response: Response, platform: Literal["android", "web"] = "android",
                  version_code: Annotated[int, Query(ge=0, le=2_100_000_000)] = 0) -> dict:
    response.headers["Cache-Control"] = "no-store"
    version = _official_catalog["version"]
    match = re.fullmatch(r"(\d+)\.(\d{1,3})-Beta\.(\d{1,3})", version)
    if not match:
        return {"update": None}
    major, minor, revision = map(int, match.groups())
    code = major * 1_000_000 + minor * 1_000 + revision
    if code <= version_code:
        return {"update": None}
    update = {"version": version, "version_code": code}
    if platform == "web":
        return {"update": update}
    filename = f"AutoDev-{version}-Android-debug.apk"
    package = _official_catalog["packages"].get(filename)
    if not package:
        return {"update": None}
    try:
        size = official_package_path(filename).stat().st_size
    except OSError:
        return {"update": None}
    if size != package["bytes"]:
        return {"update": None}
    return {"update": {**update, "download_path": f"/official/downloads/{filename}",
                       "sha256": package["sha256"], "bytes": size}}


@app.api_route("/official/", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/official/index.html", methods=["GET", "HEAD"], include_in_schema=False)
def official_entry(request: Request) -> Response:
    doc = OFFICIAL_DOCUMENT
    headers = {"ETag": doc.etag}
    tags = [token.strip().removeprefix("W/") for token in request.headers.get("if-none-match", "").split(",")]
    if doc.etag in tags or "*" in tags:
        return Response(status_code=304, headers=headers)
    headers["Content-Length"] = str(len(doc.body))
    return Response(doc.body if request.method=="GET" else b"", headers=headers, media_type="text/html")


app.mount("/official", StaticFiles(directory=OFFICIAL_SITE, html=True), name="official_site")


MOBILE_ADMIN_VIEWS = {"projects", "experiences", "analytics", "users", "models", "audit"}
MOBILE_SHARED_VIEWS = {"task", "workshop", "daily"}


def mobile_workspace_headers(nonce: str) -> dict[str, str]:
    # Theme variables are set by the appearance editor. Scripts remain same-origin or nonced.
    return {
        **MOBILE_HEADERS,
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'self' 'nonce-{nonce}'; "
            "style-src 'self' 'unsafe-inline'; font-src 'self' data:; "
            f"img-src 'self' data: blob: {ui_media.bundle()['origin']}; "
            "connect-src 'self'; manifest-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        ),
    }


@app.get("/mobile/", response_class=HTMLResponse)
def mobile_page(request: Request):
    view = request.query_params.get("view", "")
    if view not in MOBILE_ADMIN_VIEWS | MOBILE_SHARED_VIEWS | {"qa", "release", "intake"}:
        view = ""
    token = request.cookies.get(SESSION_COOKIE)
    user = get_session_user(token) if token else None
    appearance = ui_preferences.get(user["id"]) if user else ui_preferences.DEFAULTS
    nonce = secrets.token_urlsafe(24)
    theme = ui_preferences.theme(appearance["theme_id"], user["id"] if user else None)
    motion_options = {
        "motion": appearance["motion"],
        "habitat": theme["scene"], "appearance": appearance, "appearance_theme": theme,
        "script_nonce": nonce,
    }
    if view and user and token and keep_mobile_session(token, user):
        if not access.allowed(user,access.MOBILE.get(view,view)):
            audit.note(denied_feature=access.MOBILE.get(view,view))
            return RedirectResponse("/mobile/#home",status_code=303,headers=MOBILE_HEADERS)
        if view in MOBILE_ADMIN_VIEWS | MOBILE_SHARED_VIEWS:
            if view in MOBILE_ADMIN_VIEWS and user["role"] != "admin":
                return RedirectResponse("/mobile/#home", status_code=303, headers=MOBILE_HEADERS)
            response = templates.TemplateResponse(
                request, "index.html", {"phone_view": view, "app_version": app.version,
                                        "user": public_user(user), **motion_options,
                                        "appearance_style": ui_preferences.style(appearance["theme_id"], user["id"])},
                headers=mobile_workspace_headers(nonce),
            )
        elif view == "qa":
            from .project_qa_api import render_workspace

            response = render_workspace(request, user, mobile=True)
        elif view == "intake":
            from .intake_api import render_intake

            response = render_intake(request, user, mobile=True)
        else:
            response = templates.TemplateResponse(
                request, "mobile-release.html", {"app_version": app.version, "user": public_user(user), **motion_options},
                headers=MOBILE_HEADERS,
            )
        set_session_cookie(response, token, persistent=True)
        return response
    native_version = re.search(
        r"(?:^|\s)AutoDevNative/(\d{1,4}\.\d{1,3}(?:\.\d{1,3}|-Beta\.\d{1,3}))(?=\s|$)",
        request.headers.get("user-agent", ""),
    )
    return templates.TemplateResponse(
        request,
        "mobile.html",
        {"app_version": app.version, "mobile_view": view, "user": public_user(user) if user else None,
         "task_statuses": [(s.value, status_label(TaskType.DEVELOPMENT, s.value)) for s in RunStatus],
         **motion_options,
         "native_app_version": native_version.group(1) if native_version else ""},
        headers=mobile_workspace_headers(nonce) if user else MOBILE_HEADERS,
    )


MOBILE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
        "manifest-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def keep_mobile_session(token: str, user: dict) -> bool:
    return user["session_expires_at"] == "" or remember_session(token, user["id"])


@app.post("/api/mobile/login")
def mobile_login(payload: LoginInput, response: Response) -> dict:
    return login_session(authenticate_login(payload), response, persistent=True)


@app.get("/api/mobile/session")
def mobile_session(request: Request, response: Response, user: Annotated[dict, Depends(current_user)]) -> dict:
    token = request.cookies.get(SESSION_COOKIE)
    if not token or not keep_mobile_session(token, user):
        raise HTTPException(status_code=401, detail="请先登录")
    set_session_cookie(response, token, persistent=True)
    return {"user": public_user(user)}


@app.get("/api/mobile/projects")
def mobile_projects(_: Annotated[dict, Depends(current_user)]) -> dict:
    """Only the directory fields used by search, the ledger and the project guide."""
    projects = rows("""SELECT project_key,name,routing_title_keywords,delivery_mode
                       FROM projects WHERE enabled=1 ORDER BY name""")
    for project in projects:
        project["routing_title_keywords"] = json_value(project.get("routing_title_keywords"), [])
    return {"projects": projects}


@app.get("/api/mobile/submission-options")
def mobile_submission_options(user: Annotated[dict, Depends(current_user)]) -> dict:
    return {
        "projects": rows("SELECT id,name FROM projects WHERE enabled=1 ORDER BY name"),
        "recipients": [
            {"name": target["display_name"], "emails": target["emails"], "selected": target["id"] == user["id"]}
            for target in selectable_notification_users(user)
            if target["emails"]
        ],
        "delivery_options": DEFAULT_DELIVERY_OPTIONS,
    }


@app.post("/api/mobile/tasks", status_code=201)
def mobile_submit(payload: DeliveryRequestInput, user: Annotated[dict, Depends(current_user)]) -> dict:
    if payload.work_item_id > 9_007_199_254_740_991:
        raise HTTPException(status_code=422, detail="请输入有效的 TFS 需求编号")
    return submit_request(payload, user)


def mobile_task_summary(item: dict, kind: str) -> dict:
    status = item.get("display_status") or item["status"]
    task_type = item.get("task_type") or TaskType.DEVELOPMENT.value
    route_labels = {"routing": "识别项目中", "joint_running": "联合任务进行中", "routed": "已识别项目"}
    label = item.get("status_label") or route_labels.get(status) or status_label(task_type, status)
    if status == "waiting_runner":
        label = "等待执行器上线"
    title = item.get("title")
    if kind == "intake" and status == "waiting_runner":
        title = "等待识别所属项目"
    return {
        "id": item["id"],
        "kind": kind,
        "work_item_id": item.get("work_item_id"),
        "title": public_engine_text(title),
        "project_name": item.get("project_name"),
        "requester_name": item.get("requester_name"),
        "task_type": task_type,
        "project_id": item.get("project_id"),
        "delivery_mode": item.get("delivery_mode"),
        "executing": bool(item.get("executing")),
        "status": status,
        "status_label": label,
        "activity": public_engine_text(item.get("display_message") or item.get("current_activity")),
        "updated_at": item.get("updated_at") or item.get("created_at"),
        "created_at": item.get("created_at"),
        "duration_seconds": item.get("duration_seconds"),
    }


@app.get("/api/mobile/tasks")
def mobile_tasks(user: Annotated[dict, Depends(current_user)]) -> dict:
    board = dashboard(user, compact=True)
    tasks = {}
    for item in (*board["active"], *board["recent"]):
        kind = "intake" if item.get("record_type") == "intake" else "request"
        tasks[(kind, item["id"])] = mobile_task_summary(item, kind)
    return {
        "tasks": sorted(tasks.values(), key=lambda task: (task["created_at"] or "", task["id"]), reverse=True),
        "runner_online": any(runner["online"] for runner in board["runners"]),
        "last_seen_at": max((r["last_seen_at"] for r in board["runners"] if r.get("last_seen_at")), default=None),
        "stats": board["stats"],
        "inbox": [
            {**mobile_task_summary(item, "request"), "action": item["action"]}
            for item in project_learning.mobile_inbox(user)
        ],
    }


@app.get("/api/mobile/tasks/{kind}/{task_id}")
def mobile_task(
    kind: Literal["request", "intake"], task_id: uuid.UUID,
    user: Annotated[dict, Depends(current_user)],
) -> dict:
    if kind == "intake":
        detail = get_request_intake(str(task_id), user)["intake"]
    else:
        detail = get_request(str(task_id), user)["request"]
    task = mobile_task_summary(detail, kind)
    task["can_followup"] = kind == "request" and bool(detail.get("can_followup"))
    task["activity"] = task["activity"] or (detail.get("task_progress") or {}).get("message")
    task["result"] = public_engine_text(detail.get("error_message") or detail.get("result_summary"))
    task["menu_links"] = [item["external_url"] for item in visible_delivery_artifacts(
        detail.get("delivery_mode", ""), detail.get("artifacts") or [],
    ) if item["kind"] == "menu_link"]
    task["steps"] = [
        {key: step.get(key) for key in ("name", "status", "message")} for step in detail.get("steps", [])
    ]
    children = detail.get("children" if kind == "intake" else "joint_children", [])
    task["children"] = [mobile_task_summary(child, "request") for child in children if child["id"] != task["id"]]
    return {"task": task}


from .workshop_api import router as workshop_router
from .business_logic_api import router as business_logic_router
app.include_router(workshop_router)
app.include_router(business_logic_router)
from .project_qa_api import router as project_qa_router
app.include_router(project_qa_router)
from .intake_api import router as intake_router
app.include_router(intake_router)
from .daily_api import router as daily_router
app.include_router(daily_router)
from .shared_skills_api import router as shared_skills_router
app.include_router(shared_skills_router)
from .system_release_api import router as system_release_router
app.include_router(system_release_router)
from .audit_api import router as audit_router
app.include_router(audit_router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=False)
