"""Dedicated outbound channel for interactive story work, independent of build slots."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from urllib.parse import urlsplit

from ..config import settings
from ..project_catalog import load_project_presets
from . import intake_brain as brain, intake_knowledge as knowledge
from .intake import blockers
from .intake_parents import NeedProjectFields, StoryParents
from .intake_tfs import StoryTfs, UnconfirmedWrite
from .tfs import TfsError


LOG = logging.getLogger(__name__)
BASE = "/api/runner/stories"


def process(store, job, stop):
    done = threading.Event()
    interrupted = threading.Event()
    deadline = time.monotonic() + (440 if job["kind"] == "research" else 195)
    endpoint = f"{BASE}/{job['id']}"
    state = {"progress": "读取已选项目", "partial": ""}
    pending = threading.Event()

    def cancelled():
        return interrupted.is_set() or stop.is_set() or time.monotonic() > deadline

    def signal(**fields):
        data = store._json(
            store._request(
                "PATCH", endpoint, json={"token": job["token"], **fields}, timeout=12
            )
        )
        if data["status"] != "running":
            interrupted.set()

    def progress(message, partial=""):
        if cancelled():
            raise brain.IntakeError("处理已停止，请稍后重试")
        state.update(progress=message, partial=partial)
        pending.set()

    def ticker():
        while not done.is_set() and not cancelled():
            pending.wait(8)
            pending.clear()
            if done.is_set():
                return
            try:
                signal(**state)
            except Exception as e:
                LOG.info("需求进度稍后重试 %s", type(e).__name__)
            done.wait(0.16)

    thread = threading.Thread(target=ticker, daemon=True)
    thread.start()
    status = "failed"
    result = {"uncertain": False}
    message = "暂时无法处理，请稍后重试"
    try:
        draft = job["draft"]
        project = next(
            (
                p
                for p in load_project_presets()
                if p["project_key"] == draft["project_key"]
                and p.get("enabled", True)
                and p["name"] == draft["project"]
            ),
            None,
        )
        if not project:
            raise brain.IntakeError("本机项目目录已变化，请重新确认项目")
        kind = job["kind"]
        if kind in ("ask", "research"):
            images = []
            for asset in job["assets"]:
                if asset["mime"].startswith("image/"):
                    r = store._request(
                        "GET",
                        endpoint + "/image/" + asset["id"],
                        headers={"X-Claim": job["token"]},
                    )
                    r.raise_for_status()
                    images.append(r.content)
            result = brain.analyze(job, project, images, progress, cancelled)
            # Provision once with the runner identity, solely from trusted project metadata.
            # No user PAT or TFS registration fields are passed to the model.
            if not project.get("simulation_mode") and not blockers(
                result["document"], result["pending"]
            ):
                parents = StoryParents(StoryTfs(project))
                if not parents.path.exists() and not cancelled():
                    progress("正在核对项目的长篇故事和专属特性")
                    try:
                        parents.ensure()
                    except NeedProjectFields:
                        result["reply"] += (
                            " 首次关联项目时，请在提交到 TFS 前补充立项资料。"
                        )
                    except (TfsError, brain.IntakeError, OSError):
                        # A failed lookup must not discard the completed draft. Review rechecks it.
                        result["reply"] += " 项目归属将在提交前再次核对。"
        else:
            if project.get("simulation_mode"):
                raise brain.IntakeError("演示项目不能操作 TFS")
            from .intake_identity import personal_client

            tfs = StoryTfs(project, personal_client(job, project))
            if kind == "import":
                progress("只读导入用户情景")
                result = tfs.import_story(job)
            elif kind == "review":
                progress("正在匹配长篇故事、专属特性并核对相似需求")
                try:
                    result = tfs.review(
                        draft["document"], job["payload"].get("epic_fields")
                    )
                except NeedProjectFields:
                    result = {"needs_epic": True}
            elif kind == "create":
                progress("正在创建 TFS 用户情景")
                result = tfs.create_confirmed(job)
            else:
                raise brain.IntakeError("未知任务")
        status = "completed"
        message = "已完成"
    except UnconfirmedWrite as e:
        message = str(e)
        result = {"uncertain": True}
    except brain.IntakeError as e:
        message = str(e)
    except TfsError:
        message = (
            "个人 PAT 未通过本次 TFS 访问，请检查有效期、读写范围和工作项权限。未改用服务账号。"
            if job.get("credential")
            else "TFS 读取未成功，请检查工作项、访问权限或网络后重试"
        )
    except Exception as e:
        LOG.warning("需求整理失败 job=%s type=%s", job["id"], type(e).__name__)
        message = "未完成整理，请核对资料或稍后重试"
    finally:
        done.set()
        pending.set()
        thread.join(timeout=1)
    try:
        signal(status=status, progress=message, result=result)
    except Exception as e:
        LOG.error("需求回执未同步 job=%s type=%s", job["id"], type(e).__name__)


def start(store, stop, *, qa_wakeup=None):
    counts = {}
    try:
        normal = max(1, min(6, int(os.getenv("AUTODEV_INTAKE_PARALLEL", "3"))))
    except ValueError:
        normal = 3
    from . import daily_runner, shared_skills
    signals = {"normal": threading.Event(), "research": threading.Event(), "daily": threading.Event(), "skills": threading.Event()}

    def listen():
        while not stop.is_set():
            try:
                from websockets.sync.client import connect
                from .intake_identity import public_key

                try:
                    key_info = public_key()
                except Exception as exc:
                    LOG.warning("个人凭据密钥不可用 %s", type(exc).__name__)
                    key_info = {}

                provider, _, model, key = brain.configuration()
                address = urlsplit(settings.cloud_url)
                if address.scheme != "https" and address.hostname not in (
                    "localhost",
                    "127.0.0.1",
                ):
                    raise brain.IntakeError("需求助手需要 HTTPS")
                url = address._replace(
                    scheme="wss" if address.scheme == "https" else "ws",
                    path=address.path.rstrip("/") + BASE + "/live",
                ).geturl()
                headers = {
                    k: v
                    for k, v in store.client.headers.items()
                    if k.lower().startswith("x-autodev") or k.lower() == "authorization"
                }
                with connect(
                    url,
                    additional_headers=headers,
                    proxy=None,
                    open_timeout=12,
                    close_timeout=3,
                ) as ws:
                    while not stop.is_set():
                        ws.send(
                            json.dumps(
                                {
                                    "configured": bool(key),
                                    "model": model,
                                    "index": counts,
                                    "public_key": key_info,
                                }
                            )
                        )
                        if ws.recv(timeout=25) == "check":
                            for event in signals.values():
                                event.set()
                            if qa_wakeup is not None:
                                qa_wakeup.set()
                        if ws.recv(timeout=30) != "ping":
                            break
            except Exception as e:
                LOG.info("需求助手长连接重连 %s", type(e).__name__)
                for event in signals.values():
                    event.set()
                stop.wait(8)

    def serve(lane):
        event = signals[lane]
        slots = threading.BoundedSemaphore(normal if lane == "normal" else 1)

        def run_one(job):
            try:
                process(store, job, stop)
            finally:
                slots.release()
                event.set()

        while not stop.is_set():
            if not event.wait(2):
                continue
            event.clear()
            while not stop.is_set() and slots.acquire(blocking=False):
                try:
                    r = store._request(
                        "POST",
                        BASE + "/claim",
                        params={"lane": lane},
                        attempts=1,
                        timeout=14,
                    )
                    job = store._json(r).get("job")
                    if not job:
                        slots.release()
                        break
                    threading.Thread(
                        target=run_one, args=(job,), daemon=True, name="intake-" + lane
                    ).start()
                except Exception as e:
                    slots.release()
                    LOG.info("领取需求任务稍后重试 %s", type(e).__name__)
                    break

    for name, fn, args in (
        ("index", knowledge.refresh_index, (stop, counts)),
        ("live", listen, ()),
        ("normal", serve, ("normal",)),
        ("research", serve, ("research",)),
        ("skills", shared_skills.serve, (store, stop, signals["skills"])),
        ("daily", daily_runner.serve, (store, stop, signals["daily"])),
    ):
        threading.Thread(
            target=fn, args=args, daemon=True, name="story-" + name
        ).start()
