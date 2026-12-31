"""Execute daily jobs on the user's runner. AI has no write tools or credentials."""

from __future__ import annotations

import logging
from threading import Event, Thread

from ..project_catalog import load_project_presets
from .daily_template import Template, parse_template, render_report
from .daily_tfs import DailyTfs
from .intake_brain import IntakeError
from .intake_tfs import UnconfirmedWrite
from .tfs import TfsError

LOG = logging.getLogger(__name__)
BASE = "/api/runner/daily"


def execute(job, project, authorize):
    kind, payload, entry = job["kind"], job["payload"], job.get("entry")
    if kind == "parse":
        return parse_template(payload)
    if kind in ("organize", "auto"):
        doc = render_report(
            Template.model_validate(payload["template"]),
            payload["context"],
            automatic=kind == "auto",
            parent_title=payload.get("parent", {}).get("title", ""),
        )
        if kind == "organize":
            return {"document": doc}
        if (
            "待补充" in doc["title"]
            or "待补充" in doc["body"]
            or any(s in ("无", "待补充") for s in doc["checks"])
        ):
            raise IntakeError("自动生成的工作项内容不完整，本次未提交到 TFS")
        entry["document"] = doc
    if not job.get("credential"):
        raise IntakeError("缺少本人的 TFS 令牌")
    from .intake_identity import personal_client

    tfs = DailyTfs(project, personal_client(job, project))
    if kind == "lookup":
        return {
            "parents": tfs.lookup(payload["kind"], payload["search"]),
            "activities": tfs.activities() if payload["kind"] == "任务" else [],
        }
    if kind == "plan":
        info, _ = tfs.inspect(payload["sample"], activating=True)
        return {
            "review": info,
            "document": payload["sample"]["document"],
            "email": payload["email"],
        }
    if kind == "review":
        info, _ = tfs.inspect(entry)
        return {"review": info}
    if kind not in ("auto", "submit", "close", "verify"):
        raise IntakeError("未知日报操作")
    approved = (
        payload["parent"]
        if kind == "auto"
        else entry.get("review", {}).get("parent", {})
    )
    tfs.use_team(approved.get("team"))
    if approved.get("type") == "特性":
        tfs.legacy_feature_id = approved["id"]
    found = tfs.find_created(entry)
    opts = entry["options"]
    if kind == "verify":
        if not found:
            raise UnconfirmedWrite("未找到唯一回执，稍后再次核对")
        if opts["close_task"] and found["state"] != "closed":
            found.update(
                state="close_failed", message="已找回原任务，请核对后仅重试关闭"
            )
        return found
    if kind == "close":
        if (
            not found
            or found["item_id"] != entry["item_id"]
            or opts["kind"] != "任务"
            or not opts["close_task"]
        ):
            raise IntakeError("无法核实原任务，未关闭")
        authorize({})
        return tfs.close(found, opts)
    if found:
        authorize({"document": entry["document"]})
        if opts["close_task"] and found["state"] != "closed":
            found.update(state="close_failed", message="原单已存在，请核对后仅重试关闭")
        return found
    info, fields = tfs.inspect(entry)
    if kind == "submit":
        if entry["review"] != info:
            raise IntakeError("身份、迭代或父级已变更，请重新核对")
    elif (
        info["identity"]["id"] != payload["identity"]["id"]
        or any(
            info["parent"].get(k) != approved.get(k)
            for k in ("id", "area", "type", "defaults")
        )
        or info["parent"].get("team", project["tfs_project"])
        != approved.get("team", project["tfs_project"])
    ):
        raise IntakeError("定时任务的本人身份或父级已变化，请重新确认计划")
    authorize({"document": entry["document"], "review": info})
    return tfs.close(tfs.submit(entry, info, fields), opts)


def process(store, job, stop):
    done, lost = Event(), Event()

    def report(event, result=None, message=""):
        data = store._json(
            store._request(
                "PATCH",
                f"{BASE}/{job['id']}",
                json={
                    "token": job["token"],
                    "event": event,
                    "result": result or {},
                    "message": message,
                },
                timeout=15,
                attempts=1 if event == "writing" else 3,
            )
        )
        return data["status"]

    def authorize(payload):
        if stop.is_set() or lost.is_set() or report("writing", payload) != "running":
            raise InterruptedError()

    def heartbeat():
        while not done.wait(20):
            try:
                if report("running") != "running":
                    lost.set()
                    return
            except Exception:
                lost.set()
                return

    Thread(target=heartbeat, daemon=True, name="daily-heartbeat").start()
    result, message = {}, ""
    try:
        project = next(
            (
                p
                for p in load_project_presets()
                if p.get("enabled", True)
                and p["project_key"] == job["project_key"]
                and p["name"] == job["project"]
            ),
            None,
        )
        if not project:
            raise IntakeError("填报连接已变更，请检查个人 TFS 连接")
        result = execute(job, project, authorize)
    except UnconfirmedWrite as exc:
        result = {"uncertain": True}
        message = str(exc)
    except IntakeError as exc:
        result = {"rejected": True}
        message = str(exc)
    except TfsError:
        message = "无法核对 TFS 信息，请检查个人凭据、项目、父级类型和访问权限"
    except InterruptedError:
        message = "未取得有效写入授权，请核对记录"
    except ValueError as exc:
        message = (
            str(exc)
            if type(exc) is ValueError and len(str(exc)) < 130
            else "整理结果格式无效，请检查模板或重试"
        )
    except Exception as exc:
        LOG.warning("每日填报处理异常 job=%s type=%s", job["id"], type(exc).__name__)
        message = "未完成处理，请检查执行器及模型连接"
    finally:
        done.set()
    report("failed" if message else "completed", result, message)


def serve(store, stop, signal):
    while not stop.is_set():
        signal.wait(25)
        signal.clear()
        while not stop.is_set():
            try:
                job = store._json(
                    store._request("POST", BASE + "/claim", timeout=14, attempts=1)
                ).get("job")
                if not job:
                    break
                process(store, job, stop)
            except Exception as exc:
                LOG.info("每日填报通道稍后重连 %s", type(exc).__name__)
                break
