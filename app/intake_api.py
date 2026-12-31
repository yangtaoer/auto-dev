"""AI requirement workspace and outbound runner control channel."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hmac
import json
import secrets
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .config import settings
from .db import get_session_user, row, rows, transaction, utc_now
from .main import admin_user, current_user, learning_call, runner_auth, templates
from .services import (
    intake as domain,
    intake_review,
    project_qa_material as material,
    ui_media,
    ui_preferences,
)

router = APIRouter()
PRIVATE = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
wakeups: dict[str, set[asyncio.Event]] = {}


def wake_runner(runner_id: str):
    """Signal the live connection only after the queued job has committed."""
    for event in wakeups.get(runner_id, ()):
        event.set()


def user(response: Response, actor: Annotated[dict, Depends(current_user)]):
    response.headers.update(PRIVATE)
    return actor


Actor = Annotated[dict, Depends(user)]


def runner(request: Request, _: Annotated[None, Depends(runner_auth)]):
    name = request.headers.get("X-AutoDev-Runner-Id")
    if not name or not request.headers.get("X-AutoDev-Execution-Session"):
        raise HTTPException(401, "执行器身份不完整")
    return name


Runner = Annotated[str, Depends(runner)]


@router.get("/requirements")
def workspace(request: Request):
    if request.query_params.get("mobile") == "1":
        # Previous mobile clients and bookmarks used the desktop path.
        target = "/mobile/?view=intake"
        if draft := request.query_params.get("draft"):
            try:
                target += "&draft=" + str(UUID(draft))
            except ValueError:
                pass
        return RedirectResponse(target, 303, headers=PRIVATE)
    actor = get_session_user(request.cookies.get("autodev_session"))
    if not actor:
        return RedirectResponse("/login?story=1", 303)
    return render_intake(request, actor)


def render_intake(request: Request, actor: dict, *, mobile: bool = False):
    from . import access
    access.require(actor,"requirements")
    if request.query_params.get("review")=="1" and actor["role"]=="admin":
        access.require(actor,"story-review")
    appearance = ui_preferences.get(actor["id"])
    theme = appearance["theme_id"]
    nonce = secrets.token_urlsafe(24) if mobile else ""
    headers = PRIVATE.copy()
    if mobile:
        headers["Cache-Control"] = "no-store"
        headers["X-Frame-Options"] = "DENY"
        headers["Content-Security-Policy"] = (
            f"default-src 'none'; script-src 'self' 'nonce-{nonce}'; "
            "style-src 'self' 'unsafe-inline'; font-src 'self' data:; "
            f"img-src 'self' data: blob: {ui_media.bundle()['origin']}; "
            "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
    return templates.TemplateResponse(
        request,
        "intake.html",
        {
            "app_version": settings.runner_version,
            "appearance": appearance,
            "appearance_style": ui_preferences.style(theme, actor["id"]),
            "appearance_theme": ui_preferences.theme(theme, actor["id"]),
            "user": {"id":actor["id"],"role":actor["role"],"permissions":access.capabilities(actor),"permission_revision":actor["permission_revision"]},
            "home": "/mobile/" if mobile else "/",
            "mobile_workspace": "intake" if mobile else "",
            "script_nonce": nonce,
        },
        headers=headers,
    )


class Draft(BaseModel, extra="forbid"):
    project_key: str = Field(min_length=1, max_length=96)


class Edit(BaseModel, extra="forbid"):
    revision: int
    document: dict
    resolved: bool = False


class PendingAnswer(BaseModel, extra="forbid"):
    index: int = Field(strict=True, ge=0)
    answer: str = Field(min_length=1, max_length=12000)


class Command(BaseModel, extra="forbid"):
    id: UUID
    kind: Literal["ask", "research", "review", "import", "create"]
    revision: int
    text: str = Field(default="", max_length=12000)
    pending_index: int | None = Field(default=None, strict=True, ge=0)
    pending_answers: list[PendingAnswer] | None = Field(default=None, min_length=1)
    item: int | None = Field(default=None, ge=1, le=2147483647)
    feature_id: int | None = Field(default=None, strict=True, ge=1, le=2147483647)
    epic_fields: dict[str, str] = Field(default_factory=dict)
    confirmed: bool = False
    closed_feature: bool = False
    review_id: str = ""
    as_new: bool = False
    allow_duplicate: bool = False
    fields: dict[str, str] = Field(default_factory=dict, max_length=40)


class Event(BaseModel, extra="forbid"):
    token: str = Field(min_length=1, max_length=96)
    status: Literal["running", "failed", "completed"] = "running"
    progress: str = Field(default="", max_length=400)
    partial: str = Field(default="", max_length=1200)
    result: dict = Field(default_factory=dict)


@router.get("/api/stories")
def index(actor: Actor):
    projects = rows("""SELECT p.project_key,p.name,p.routing_title_keywords,w.seen_at,w.details
                  FROM projects p LEFT JOIN story_workers w ON p.runner_id=w.runner_id
                  WHERE p.enabled=1 ORDER BY p.name""")
    cutoff = (datetime.now(UTC) - timedelta(seconds=55)).isoformat()
    for p in projects:
        p["online"] = (p.pop("seen_at") or "") > cutoff
        detail = json.loads(p.pop("details") or "{}")
        p["model"] = detail.get("model", "")
        p["configured"] = bool(detail.get("configured"))
        p["indexed"] = detail.get("index", {}).get(p["project_key"], 0)
        p["aliases"] = json.loads(p.pop("routing_title_keywords") or "[]")
    return {
        "projects": projects,
        "drafts": rows(
            """SELECT id,title,project_key,updated_at,created_item FROM story_drafts
                                           WHERE owner_id=? ORDER BY updated_at DESC""",
            (actor["id"],),
        ),
    }


@router.get("/api/stories/review/conversations")
def review_conversations(
    response: Response,
    actor: Annotated[dict, Depends(admin_user)],
    owner_id: Annotated[int | None, Query(gt=0)] = None,
    search: Annotated[str, Query(max_length=140)] = "",
    offset: Annotated[int, Query(ge=0)] = 0,
):
    response.headers.update(PRIVATE)
    return intake_review.conversations(actor["id"], owner_id, search, offset)


@router.get("/api/stories/review/conversations/{identifier}")
def review_conversation(
    identifier: UUID, response: Response, actor: Annotated[dict, Depends(admin_user)]
):
    response.headers.update(PRIVATE)
    return learning_call(intake_review.detail, actor["id"], str(identifier))


class Identify(BaseModel, extra="forbid"):
    text: str = Field(default="", max_length=12000)
    files: list[str] = Field(default_factory=list, max_length=material.MAX_INPUTS)
    item: int | None = Field(default=None, ge=1, le=2147483647)


@router.post("/api/stories/identify")
def identify(payload: Identify, actor: Actor):
    from .services.story_routing import identify as resolve

    projects = rows(
        "SELECT project_key,name,routing_title_keywords FROM projects WHERE enabled=1 ORDER BY name"
    )
    for p in projects:
        p["routing_title_keywords"] = json.loads(p["routing_title_keywords"] or "[]")
    if payload.item:
        visible = rows(
            """SELECT DISTINCT project_key FROM (
                SELECT project_key FROM story_drafts WHERE created_item=? AND owner_id=?
                UNION SELECT p.project_key FROM visible_delivery_requests r JOIN projects p ON p.id=r.project_id
                  WHERE r.work_item_id=? AND (r.requester_id=? OR r.acceptance_owner_id=? OR ?='admin')
                )""",
            (
                payload.item,
                actor["id"],
                payload.item,
                actor["id"],
                actor["id"],
                actor["role"],
            ),
        )
        keys = [
            v["project_key"]
            for v in visible
            if any(p["project_key"] == v["project_key"] for p in projects)
        ]
        if len(keys) == 1:
            return {"project_key": keys[0], "candidates": keys, "question": ""}
    answer = resolve(payload.text, projects)
    if not answer["project_key"] and not answer["candidates"] and payload.files:
        answer = resolve("、".join(f[:180] for f in payload.files), projects)
    return answer


@router.post("/api/stories/identify-material")
async def identify_material(files: Annotated[list[UploadFile], File()], actor: Actor):
    """Do not bind or retain any upload until its project is known."""
    if len(files) > material.MAX_INPUTS:
        raise HTTPException(422, "每轮最多 6 份附件")
    hints = []
    for file in files:
        if file.content_type and file.content_type.startswith("image/"):
            continue
        raw = await file.read(material.MAX_FILE_BYTES + 1)
        asset = await run_in_threadpool(
            learning_call, material.attachment, raw, file.filename or ""
        )
        hints.append(asset.preview[:1900])
    return await run_in_threadpool(identify, Identify(text=" ".join(hints)), actor)


@router.post("/api/stories", status_code=201)
def start(payload: Draft, actor: Actor):
    with transaction() as c:
        project = domain.one(
            c,
            "SELECT * FROM projects WHERE project_key=? AND enabled=1",
            (payload.project_key,),
        )
        if not project:
            raise HTTPException(422, "请选择已启用的标准项目")
        identifier, now = str(uuid4()), utc_now()
        c.execute(
            """INSERT INTO story_drafts(id,owner_id,project_key,title,created_at,updated_at)
                    VALUES(?,?,?,?,?,?)""",
            (identifier, actor["id"], payload.project_key, "新需求", now, now),
        )
        from . import audit
        audit.note(object=("story",identifier))
        return domain.view(c, actor, identifier)


@router.get("/api/stories/{identifier}")
def detail(identifier: UUID, actor: Actor):
    with transaction() as c:
        domain.expire(c)
        return learning_call(domain.view, c, actor, str(identifier))


@router.patch("/api/stories/{identifier}")
def edit(identifier: UUID, actor: Actor, payload: Edit):
    return learning_call(
        domain.edit,
        actor,
        str(identifier),
        payload.revision,
        payload.document,
        payload.resolved,
    )


@router.post("/api/stories/{identifier}/jobs", status_code=202)
async def submit(identifier: UUID, actor: Actor, payload: Command):
    data = await run_in_threadpool(
        learning_call,
        domain.queue,
        actor,
        str(identifier),
        payload.model_dump(mode="json"),
    )
    wake_runner(data["runner_id"])
    return data


@router.post("/api/stories/{identifier}/stop")
def stop(identifier: UUID, actor: Actor):
    with transaction() as c:
        d = learning_call(domain.owned, c, actor["id"], str(identifier))
        job = domain.latest(c, d["id"])
        if job.get("kind") == "create" and job["status"] == "running":
            raise HTTPException(409, "TFS 已在处理，不能中途撤销")
        if job.get("status") in ("queued", "running"):
            c.execute(
                "UPDATE story_jobs SET status='failed',progress='已停止',partial='',updated_at=? WHERE id=?",
                (utc_now(), job["id"]),
            )
            c.execute(
                "UPDATE story_assets SET job_id=NULL WHERE job_id=?", (job["id"],)
            )
        return domain.view(c, actor, d["id"])


@router.get("/api/stories/{identifier}/events")
async def stream(identifier: UUID, actor: Actor, request: Request):
    async def events():
        previous = None
        for i in range(3000):
            if await request.is_disconnected():
                return
            if i % 50 == 0:
                current = await run_in_threadpool(
                    get_session_user, request.cookies.get("autodev_session")
                )
                from .access import allowed
                if not current or current["id"] != actor["id"] or not allowed(current,"requirements"):
                    return
                await run_in_threadpool(detail, identifier, actor)
                yield ": keep-alive\n\n"
            item = await run_in_threadpool(
                row,
                """SELECT j.id,j.status,j.progress,j.partial FROM story_jobs j
                    JOIN story_drafts d ON d.id=j.draft_id WHERE d.owner_id=? AND d.id=? ORDER BY j.rowid DESC LIMIT 1""",
                (actor["id"], str(identifier)),
            )
            if not item:
                yield "data: {}\n\n"
                return
            if previous != item:
                yield "data: " + domain.dump(item) + "\n\n"
                previous = item
            if item["status"] not in ("running", "queued"):
                return
            await asyncio.sleep(0.16 if item["status"] == "running" else 0.30)

    if not await run_in_threadpool(
        row,
        "SELECT 1 FROM story_drafts WHERE id=? AND owner_id=?",
        (str(identifier), actor["id"]),
    ):
        raise HTTPException(404, "草稿不存在")
    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={**PRIVATE, "X-Accel-Buffering": "no"},
    )


@router.post("/api/stories/{identifier}/assets")
async def upload(
    identifier: UUID, revision: int, actor: Actor, file: Annotated[UploadFile, File()]
):
    raw = await file.read(material.MAX_FILE_BYTES + 1)
    asset = await run_in_threadpool(
        learning_call, material.attachment, raw, file.filename or ""
    )
    if not asset.mime.startswith("image/") and not asset.preview:
        raise HTTPException(422, "未提取到正文，请改用截图或文字")
    with transaction() as c:
        d = learning_call(domain.editable, c, actor, str(identifier), revision)
        if (
            domain.one(
                c,
                "SELECT COUNT(*) n FROM story_assets WHERE draft_id=? AND job_id IS NULL",
                (d["id"],),
            )["n"]
            >= material.MAX_INPUTS
        ):
            raise HTTPException(422, "每轮最多 6 个文件")
        c.execute(
            "INSERT INTO story_assets(id,draft_id,name,mime,preview,raw,note) VALUES(?,?,?,?,?,?,?)",
            (
                str(uuid4()),
                d["id"],
                asset.filename,
                asset.mime,
                domain.public_text(asset.preview, 32000),
                raw if asset.mime.startswith("image/") else None,
                asset.preview_note,
            ),
        )
        return domain.view(c, actor, d["id"])


@router.delete("/api/stories/{identifier}/assets/{asset}")
def remove(identifier: UUID, asset: UUID, revision: int, actor: Actor):
    with transaction() as c:
        d = learning_call(domain.editable, c, actor, str(identifier), revision)
        c.execute(
            "DELETE FROM story_assets WHERE id=? AND draft_id=? AND job_id IS NULL",
            (str(asset), d["id"]),
        )
        return domain.view(c, actor, d["id"])


def online(name, info):
    with transaction() as c:
        c.execute(
            "INSERT OR REPLACE INTO story_workers(runner_id,seen_at,details) VALUES(?,?,?)",
            (name, utc_now(), domain.dump(info)),
        )


@router.websocket("/api/runner/stories/live")
async def live(socket: WebSocket):
    # Only a wakeup signal crosses this link. All job claims and writes are
    # separately authenticated and bound to the runner execution session.
    headers = socket.headers
    name = headers.get("X-AutoDev-Runner-Id", "")
    session = headers.get("X-AutoDev-Execution-Session", "")
    if not settings.runner_token or not hmac.compare_digest(
        headers.get("authorization", "").encode(),
        f"Bearer {settings.runner_token}".encode(),
    ):
        await socket.close(code=1008)
        return
    await socket.accept()
    event = asyncio.Event()
    wakeups.setdefault(name, set()).add(event)
    try:
        while True:
            worker = await run_in_threadpool(
                row, "SELECT detail FROM runners WHERE runner_id=?", (name,)
            )
            if (
                not session
                or not worker
                or session != json.loads(worker["detail"]).get("execution_session_id")
            ):
                await socket.close(code=1008)
                return
            info = await asyncio.wait_for(socket.receive_json(), timeout=20)
            await run_in_threadpool(online, name, info)
            await socket.send_text("check")
            try:
                await asyncio.wait_for(event.wait(), timeout=12)
            except asyncio.TimeoutError:
                pass
            event.clear()
            await socket.send_text("ping")
    except (WebSocketDisconnect, RuntimeError, asyncio.TimeoutError):
        pass
    finally:
        wakeups[name].discard(event)


@router.post("/api/runner/stories/claim")
def claim(name: Runner, lane: Literal["normal", "research"] = "normal"):
    return {"job": domain.claim(name, lane)}


@router.patch("/api/runner/stories/{identifier}")
def update(identifier: UUID, name: Runner, payload: Event):
    return learning_call(domain.update, str(identifier), name, payload.model_dump())


@router.get("/api/runner/stories/{identifier}/image/{asset}")
def image(identifier: UUID, asset: UUID, name: Runner, request: Request):
    with transaction() as c:
        job = learning_call(
            domain.verified,
            c,
            str(identifier),
            name,
            request.headers.get("X-Claim", ""),
        )
        record = domain.one(
            c,
            "SELECT raw,mime FROM story_assets WHERE id=? AND job_id=?",
            (str(asset), str(identifier)),
        )
        if job["status"] != "running" or not record.get("raw"):
            raise HTTPException(404, "附件不存在")
        return Response(record["raw"], media_type=record["mime"], headers=PRIVATE)


def credential_metadata(c, actor):
    links = []
    for worker in c.execute("""SELECT DISTINCT p.runner_id,w.details,w.seen_at
                             FROM projects p LEFT JOIN story_workers w ON p.runner_id=w.runner_id
                             WHERE p.enabled=1 ORDER BY p.runner_id"""):
        rid = worker["runner_id"]
        if not rid:
            continue
        key_info = json.loads(worker["details"] or "{}").get("public_key") or {}
        public = {k: key_info.get(k, "") for k in ("spki", "key_id")}
        saved = domain.one(
            c,
            "SELECT key_id,updated_at FROM story_credentials WHERE owner_id=? AND runner_id=?",
            (actor["id"], rid),
        )
        urls = [
            r[0].rstrip("/")
            for r in c.execute(
                "SELECT DISTINCT tfs_collection_url FROM projects WHERE runner_id=? AND enabled=1 AND simulation_mode=0",
                (rid,),
            )
        ]
        if not urls:
            continue
        links.append(
            dict(
                runner=rid,
                configured=bool(saved),
                updated_at=saved.get("updated_at"),
                changed=bool(saved and saved["key_id"] != public.get("key_id")),
                collections=urls,
                intranet=any(u.startswith("http://") for u in urls),
                **public,
            )
        )
    return {"user": actor["id"], "workers": links}


@router.get("/api/me/story-pat")
def read_pat(actor: Actor):
    with transaction() as c:
        return credential_metadata(c, actor)


@router.put("/api/me/story-pat")
@router.delete("/api/me/story-pat")
async def save_pat(request: Request, actor: Actor):
    # Accept only an OAEP envelope. Don't echo inputs through framework validation errors.
    if request.headers.get("X-Story-Intent") != "personal" or request.headers.get(
        "sec-fetch-site"
    ) not in ("same-origin", None):
        raise HTTPException(403, "请在本平台的账号管理中操作")
    try:
        data = await request.json()
        if not isinstance(data, dict) or set(data) - {
            "runner",
            "key_id",
            "envelope",
            "suffix",
        }:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, "请使用个人凭据表单") from None
    with transaction() as c:
        meta = credential_metadata(c, actor)
        worker = next(
            (w for w in meta["workers"] if w["runner"] == data.get("runner")), None
        )
        if not worker:
            raise HTTPException(422, "请选择可用执行器")
        rid = worker["runner"]
        if request.method == "DELETE":
            c.execute(
                "DELETE FROM story_credentials WHERE owner_id=? AND runner_id=?",
                (actor["id"], rid),
            )
            action = "clear"
        else:
            import base64

            if not worker.get("key_id") or data.get("key_id") != worker["key_id"]:
                raise HTTPException(409, "本机公钥已更改，请刷新后重新输入")
            try:
                envelope = data["envelope"]
                suffix = data.get("suffix", "")
                if not isinstance(suffix, str) or (
                    suffix
                    and (
                        len(suffix) != 4
                        or not suffix.isascii()
                        or not all(ch.isalnum() or ch in "._~-" for ch in suffix)
                    )
                ):
                    raise ValueError()
                if (
                    not isinstance(envelope, str)
                    or len(envelope) != 512
                    or len(base64.b64decode(envelope, validate=True)) != 384
                ):
                    raise ValueError()
            except (KeyError, ValueError):
                raise HTTPException(
                    422, "不接受明文，请使用安全连接和受支持的浏览器"
                ) from None
            c.execute(
                """INSERT OR REPLACE INTO story_credentials(owner_id,runner_id,revision,key_id,envelope,updated_at,suffix)
                      VALUES(?,?,?,?,?,?,?)""",
                (
                    actor["id"],
                    rid,
                    str(uuid4()),
                    data["key_id"],
                    envelope,
                    utc_now(),
                    suffix,
                ),
            )
            action = "save"
        domain.audit(c, {"owner_id": actor["id"], "id": rid}, "pat." + action, {})
        return credential_metadata(c, actor)
