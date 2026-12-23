"""Domain rules shared between console, test harness and local execution."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import html
import json
import re
import secrets

from app.db import transaction, utc_now
from .project_learning import description_criteria


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def public_text(value, limit=12000):
    text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", str(value or ""))[:limit]
    text = re.sub(
        r"(?i)(?:bearer\s+\S+|(?:sk-|ghp_|github_pat_)[\w.-]{15,}|[a-z0-9]{32}\.[a-z0-9_-]{12,})",
        "〔已隐藏〕",
        text,
    )
    text = re.sub(
        r"(?i)(口令|密码|password|passwd|secret|api[_-]?key|token|authorization|账号|账户|用户名|私钥|密钥)\s*(?:是|为|[:：=])\s*[^,，。;\n；]+",
        r"\1〔已隐藏〕",
        text,
    )
    text = re.sub(
        r"(?i)(?:https?://|file:/+|[a-z]:[\\/])\S+|[\w.-]+@[\w.-]+\.\w+|(?<!\d)1[3-9]\d{9}(?!\d)|\b(?:\d{1,3}\.){3}\d{1,3}\b",
        "〔已隐藏〕",
        text,
    )
    return text.strip()


def document(data, project):
    if not isinstance(data, dict):
        raise ValueError("草稿格式错误")
    result = {}
    for name, limit in [("title", 210), ("background", 2200), ("scope", 2400)]:
        value = str(data.get(name) or "").strip()
        if len(value) > limit:
            raise ValueError("标题或说明过长，请精简或拆分")
        if name == "title":
            value = re.sub(r"^(?:【[^】]*】\s*)+", "", value)
            value = " ".join(value.split())
            value = f"【{project}】{value}" if value else ""
        result[name] = value
    points = data.get("checks") or []
    if not isinstance(points, list) or len(points) > 40:
        raise ValueError("验收清单最多 40 项，请按功能拆分")
    result["checks"] = []
    for entry in points:
        text = re.sub(r"^\s*\d+(?:[、）)]|\.(?!\d))\s*", "", str(entry)).strip()
        if len(text) > 900:
            raise ValueError("单项验收内容过长，请拆分")
        if text and text not in result["checks"]:
            result["checks"].append(" ".join(text.splitlines()))
    return result


def render_description(doc, *, rich=False):
    lines = []
    for key, label in [("background", "需求背景"), ("scope", "适用范围")]:
        if doc.get(key):
            lines.extend([label, doc[key]])
    lines.append("需求与验收")
    checks = doc.get("checks", [])
    if rich:
        return (
            "".join(f"<p>{html.escape(line)}</p>" for line in lines)
            + "<ol>"
            + "".join(f"<li>{html.escape(x)}</li>" for x in checks)
            + "</ol>"
        )
    return "\n".join(lines + [f"{i}. {v}" for i, v in enumerate(checks, 1)])


def blockers(doc, pending):
    issues = []
    if not re.sub(r"^【[^】]+】", "", doc.get("title", "")).strip():
        issues.append("缺少需求标题")
    if not doc.get("background") or not doc.get("scope"):
        issues.append("请补充需求背景和适用范围")
    checks = doc.get("checks", [])
    if not checks or any(
        len(x) < 5
        or re.fullmatch(
            r"(?:按要求)?(?:正常|测试无误|功能正常|完成开发|符合要求|配合现场测试无误)[。！]*",
            x,
        )
        for x in checks
    ):
        issues.append("请填写能观察到结果的验收标准")
    if pending or re.search(r"待确认|待补充|尚未明确|TBD", dump(doc), re.I):
        issues.append("仍有未确认的业务问题")
    if checks and len(description_criteria(render_description(doc, rich=True))) != len(
        checks
    ):
        issues.append("请核对验收项拆分")
    return issues


def one(c, sql, args=()):
    row = c.execute(sql, args).fetchone()
    return dict(row) if row else {}


def owned(c, owner, identifier):
    d = one(
        c,
        """SELECT d.*,p.runner_id,p.name project,p.enabled FROM story_drafts d
               JOIN projects p USING(project_key) WHERE d.id=? AND owner_id=?""",
        (identifier, owner),
    )
    if not d:
        raise LookupError("草稿不存在或已不可访问")
    for k in ["messages", "document", "review", "pending", "sources"]:
        d[k] = json.loads(d[k])
    return d


def expire(c):
    now = datetime.now(UTC)
    for state, seconds in [("queued", 120), ("running", 180)]:
        cutoff = (now - timedelta(seconds=seconds)).isoformat()
        c.execute(
            """UPDATE story_jobs SET status='failed',progress=CASE WHEN kind='create' AND status='running'
              THEN 'TFS 写入结果待核实，已禁止重复提交，请先在 TFS 查验'
              ELSE '执行器连接中断，草稿已保存，可以重新操作' END,updated_at=?,partial=''
              WHERE status=? AND updated_at<?""",
            (now.isoformat(), state, cutoff),
        )
    c.execute("""UPDATE story_assets SET job_id=NULL
                 WHERE job_id IN (SELECT id FROM story_jobs WHERE status='failed')""")


def latest(c, identifier):
    return one(
        c,
        """SELECT id,kind,status,progress,partial,updated_at FROM story_jobs
                WHERE draft_id=? ORDER BY rowid DESC LIMIT 1""",
        (identifier,),
    )


def view(c, actor, identifier):
    d = owned(c, actor["id"], identifier)
    job = d["job"] = latest(c, identifier)
    if job.get("status") in ("queued", "running"):
        # Restore the in-flight turn after a reload. Never expose the job payload.
        active = one(
            c, "SELECT created_at,payload FROM story_jobs WHERE id=?", (job["id"],)
        )
        elapsed = datetime.now(UTC) - datetime.fromisoformat(active["created_at"])
        job["elapsed_seconds"] = max(0, int(elapsed.total_seconds()))
        if job["kind"] in ("ask", "research"):
            turn = json.loads(active["payload"])
            job["text"] = public_text(turn.get("text"))
            if turn.get("answers"):
                job["answer_count"] = len(turn["answers"])
            if turn.get("answer_to"):
                job["answer_to"] = turn["answer_to"]
    d["files"] = [
        dict(x)
        for x in c.execute(
            "SELECT id,name,mime,note FROM story_assets WHERE draft_id=? AND job_id IS NULL",
            (identifier,),
        )
    ]
    d["blockers"] = blockers(d["document"], d["pending"])
    return d


def editable(c, actor, identifier, revision):
    expire(c)
    d = owned(c, actor["id"], identifier)
    if d["created_item"] or d["locked"]:
        raise RuntimeError("本单已提交或需要核对创建结果，禁止重复写入")
    if d["revision"] != revision or latest(c, identifier).get("status") in (
        "running",
        "queued",
    ):
        raise RuntimeError("草稿正在处理或已经更新，请刷新后再试")
    if not d["enabled"]:
        raise ValueError("项目已停用")
    return d


def audit(c, d, action, info):
    c.execute(
        "INSERT INTO audit_logs(actor_id,action,target_type,target_id,detail,created_at) VALUES (?,?, 'story',?,?,?)",
        (d["owner_id"], "story." + action, d["id"], dump(info), utc_now()),
    )


def edit(actor, identifier, revision, data, resolved):
    with transaction() as c:
        d = editable(c, actor, identifier, revision)
        doc = document(data, d["project"])
        if not doc["title"]:
            raise ValueError("标题不能为空")
        pending = d["pending"]
        if resolved and pending:
            if doc == d["document"]:
                raise ValueError("请先把决定写入需求或验收项")
            d["messages"].append(
                {"role": "user", "text": "已在文档中确认并补充待确认事项。"}
            )
            pending = []
        c.execute(
            """UPDATE story_drafts SET document=?,title=?,pending=?,messages=?,review='{}',
                  revision=revision+1,updated_at=? WHERE id=?""",
            (
                dump(doc),
                doc["title"],
                dump(pending),
                dump(d["messages"]),
                utc_now(),
                identifier,
            ),
        )
        audit(c, d, "edit", {"revision": revision, "resolved": resolved})
        return view(c, actor, identifier)


def queue(actor, identifier, req):
    with transaction() as c:
        prior = one(c, "SELECT draft_id FROM story_jobs WHERE id=?", (req["id"],))
        if prior:
            if prior["draft_id"] != identifier:
                raise RuntimeError("重复请求编号")
            return view(c, actor, identifier)
        d = editable(c, actor, identifier, req["revision"])
        kind = req["kind"]
        payload = {"text": public_text(req["text"]), "item": req["item"]}
        # Resolve indexes only against this owner's revision. One batch must
        # cover the entire deck, even if the user answered it out of order.
        index = req.get("pending_index")
        batch = req.get("pending_answers")
        if batch is not None:
            if kind != "ask" or index is not None or payload["text"] or req["item"] is not None:
                raise ValueError("整批确认只能提交当前草稿的卡片回答")
            pending = d["pending"]
            if not pending or sorted(a["index"] for a in batch) != list(range(len(pending))):
                raise ValueError("请逐项确认全部问题，检查是否有遗漏或重复")
            values = {a["index"]: public_text(a["answer"]) for a in batch}
            if not all(values.values()):
                raise ValueError("每张确认卡片都需要填写回答")
            payload["answers"] = [
                {"question": question, "answer": values[i]}
                for i, question in enumerate(pending)
            ]
            payload["text"] = values[0] if len(pending) == 1 else f"已确认 {len(pending)} 项需求"
        elif index is not None:
            # Older clients can still answer a single item.
            if kind not in ("ask", "research") or not 0 <= index < len(d["pending"]):
                raise ValueError("待确认事项已变更，请刷新后重新选择")
            payload["answer_to"] = d["pending"][index]
        files = one(
            c,
            "SELECT count(*) n FROM story_assets WHERE draft_id=? AND job_id IS NULL",
            (identifier,),
        )["n"]
        if kind in ("ask", "research") and not payload["text"] and not files:
            raise ValueError("请先输入需求或添加资料")
        if kind in ("ask", "research") and len(d["messages"]) >= 80:
            raise ValueError("本次讨论过长，请按独立业务拆分需求")
        if kind == "import":
            if not payload["item"] or d["messages"] or d["document"]:
                raise ValueError("请在新需求中导入 TFS 用户情景")
            payload["known"] = bool(
                one(
                    c,
                    "SELECT 1 FROM story_drafts WHERE owner_id=? AND project_key=? AND created_item=?",
                    (actor["id"], d["project_key"], req["item"]),
                )
            ) or bool(
                one(
                    c,
                    """SELECT 1 FROM visible_delivery_requests r JOIN projects p ON p.id=r.project_id
                  WHERE p.project_key=? AND work_item_id=? AND (r.requester_id=? OR r.acceptance_owner_id=?)""",
                    (d["project_key"], req["item"], actor["id"], actor["id"]),
                )
            )
        if kind in ("review", "create"):
            problems = blockers(d["document"], d["pending"])
            if problems or files:
                raise ValueError("，".join(problems) or "还有未处理的附件")
        if req.get("epic_fields"):
            details = req["epic_fields"]
            if (
                kind != "review"
                or not d["review"].get("needs_epic")
                or set(details) != {"项目编号", "项目名称", "项目类型"}
                or any(
                    not v.strip() or len(v) > 150 or re.search(r"[<>\x00-\x1f]", v)
                    for v in details.values()
                )
            ):
                raise ValueError("请在首次关联项目时填写完整、有效的项目资料")
            payload["epic_fields"] = {k: v.strip() for k, v in details.items()}
        if kind in ("review", "create", "import"):
            payload["credential_revision"] = one(
                c,
                "SELECT revision FROM story_credentials WHERE owner_id=? AND runner_id=?",
                (actor["id"], d["runner_id"]),
            ).get("revision", "service")
        if kind == "create":
            review = d["review"]
            feature_id = review.get("feature", {}).get("id")
            if not feature_id or req.get("feature_id") not in (None, feature_id):
                raise ValueError("所属特性已变更，请重新核对")
            payload["feature_id"] = feature_id
            if review.get("credential_revision") != payload["credential_revision"]:
                raise ValueError("TFS 凭据已变更，请重新核对创建身份")
            if review["feature"].get("state") == "已关闭" and not req.get(
                "closed_feature"
            ):
                raise ValueError("请确认是否挂到已关闭的特性")
            if (
                not req.get("confirmed")
                or not review
                or req.get("review_id") != review.get("id")
            ):
                raise ValueError("请先核对当前版本并明确确认创建")
            if review.get("duplicates") and not req.get("allow_duplicate"):
                raise ValueError("请核对相似需求后再决定是否新建")
            if d["imported_id"] and not req.get("as_new"):
                raise ValueError("已导入的内容需明确确认为另建新单")
            fields = req["fields"]
            if set(fields) != set(review["fields"]) or any(
                not v.strip()
                or len(v) > 180
                or (k in review["choices"] and v not in review["choices"][k])
                for k, v in fields.items()
            ):
                raise ValueError("请使用核对页显示的有效 TFS 字段")
            payload.update(
                fields=fields, approved=[i["id"] for i in review["duplicates"]]
            )
        now = utc_now()
        c.execute(
            "INSERT INTO story_jobs(id,draft_id,runner_id,kind,payload,progress,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                req["id"],
                identifier,
                d["runner_id"],
                kind,
                dump(payload),
                "等待本机执行器",
                now,
                now,
            ),
        )
        if kind in ("ask", "research") and batch is None:
            c.execute(
                "UPDATE story_assets SET job_id=? WHERE draft_id=? AND job_id IS NULL",
                (req["id"], identifier),
            )
        if kind != "create":
            c.execute(
                "UPDATE story_drafts SET review='{}',updated_at=? WHERE id=?",
                (now, identifier),
            )
        audit(
            c,
            d,
            kind,
            {
                "job": req["id"],
                "revision": d["revision"],
                "import": req["item"],
                "confirmed": kind == "create",
                "feature": payload.get("feature_id"),
                "personal": payload.get("credential_revision", "service") != "service",
            },
        )
        return view(c, actor, identifier)


def claim(runner_id, lane):
    from . import model_settings

    with transaction() as c:
        expire(c)
        job = one(
            c,
            """SELECT j.* FROM story_jobs j JOIN story_drafts d ON j.draft_id=d.id
                   JOIN users u ON u.id=d.owner_id JOIN projects p ON p.project_key=d.project_key
                   WHERE j.runner_id=? AND j.status='queued' AND d.locked=0 AND u.active=1
                   AND p.enabled=1 AND p.runner_id=j.runner_id AND (j.kind='research')=?
                   ORDER BY j.rowid LIMIT 1""",
            (runner_id, int(lane == "research")),
        )
        if not job:
            return None
        actor = one(
            c,
            "SELECT u.id,u.username,u.role FROM users u JOIN story_drafts d ON d.owner_id=u.id WHERE d.id=?",
            (job["draft_id"],),
        )
        d = owned(c, actor["id"], job["draft_id"])
        payload = json.loads(job["payload"])
        credential = {}
        if job["kind"] in ("review", "create", "import"):
            credential = one(
                c,
                "SELECT envelope,key_id,revision FROM story_credentials WHERE owner_id=? AND runner_id=?",
                (actor["id"], runner_id),
            )
            if credential.get("revision", "service") != payload.get(
                "credential_revision"
            ):
                c.execute(
                    "UPDATE story_jobs SET status='failed',progress='TFS 凭据已更改，请重新操作',updated_at=? WHERE id=?",
                    (utc_now(), job["id"]),
                )
                return None
        token = secrets.token_urlsafe(32)
        c.execute(
            "UPDATE story_jobs SET token=?,status='running',progress='正在处理',updated_at=? WHERE id=?",
            (token, utc_now(), job["id"]),
        )
        if job["kind"] == "create":
            c.execute("UPDATE story_drafts SET locked=1 WHERE id=?", (d["id"],))
        assets = [
            dict(t)
            for t in c.execute(
                "SELECT id,name,mime,preview FROM story_assets WHERE job_id=?",
                (job["id"],),
            )
        ]
        visible = (
            "1=1"
            if actor["role"] == "admin"
            else "(r.requester_id=:actor OR r.acceptance_owner_id=:actor)"
        )
        history = [
            dict(r)
            for r in c.execute(
                f"""SELECT r.work_item_id,r.title,r.requirement_summary,r.status,r.updated_at,
               (SELECT substr(raw_feedback,1,650) FROM acceptance_feedback f WHERE f.request_id=r.id ORDER BY f.id DESC LIMIT 1) feedback_note,
               (SELECT substr(scope_summary,1,650) FROM project_experiences e WHERE e.request_id=r.id AND e.status='verified') verified_scope,
               (SELECT overall_status FROM acceptance_feedback f WHERE f.request_id=r.id ORDER BY f.id DESC LIMIT 1) feedback
               FROM visible_delivery_requests r JOIN projects p ON p.id=r.project_id
               WHERE p.project_key=:project AND {visible} AND r.status='delivered'
               ORDER BY r.updated_at DESC LIMIT 240""",
                {"actor": actor["id"], "project": d["project_key"]},
            )
        ]
        for item in history:
            item["requirement_summary"] = public_text(item["requirement_summary"], 1400)
            item["feedback_note"] = public_text(item["feedback_note"], 650)
            item["verified_scope"] = public_text(item["verified_scope"], 650)
        return {
            "id": job["id"],
            "token": token,
            "kind": job["kind"],
            "payload": payload,
            "credential": credential,
            "actor": actor,
            "draft": d,
            "assets": assets,
            "history": history if job["kind"] in ("ask", "research") else [],
            "model_config": model_settings.current()
            if job["kind"] in ("ask", "research")
            else {},
        }


def verified(c, identifier, runner_id, token):
    job = one(
        c,
        "SELECT * FROM story_jobs WHERE id=? AND runner_id=?",
        (identifier, runner_id),
    )
    if not job or not job["token"] or not secrets.compare_digest(job["token"], token):
        raise PermissionError("执行凭据失效")
    return job


def update(identifier, runner_id, event):
    with transaction() as c:
        job = verified(c, identifier, runner_id, event["token"])
        if job["status"] != "running":
            return {"status": job["status"]}
        now = utc_now()
        status = event["status"]
        if status == "running":
            c.execute(
                "UPDATE story_jobs SET progress=?,partial=?,updated_at=? WHERE id=?",
                (event["progress"], event["partial"], now, identifier),
            )
            return {"status": status}
        kind = job["kind"]
        d = owned(
            c,
            one(c, "SELECT owner_id FROM story_drafts WHERE id=?", (job["draft_id"],))[
                "owner_id"
            ],
            job["draft_id"],
        )
        result = event["result"]
        progress = event["progress"]
        if status == "failed":
            if kind == "create" and not result.get("uncertain", True):
                c.execute("UPDATE story_drafts SET locked=0 WHERE id=?", (d["id"],))
            c.execute(
                "UPDATE story_assets SET job_id=NULL WHERE job_id=?", (identifier,)
            )
        elif kind == "create":
            wid = int(result["id"])
            if wid <= 0 or not re.match(r"^https?://[^/\s]+/", result["url"]):
                raise ValueError("无效的创建回执")
            c.execute(
                "UPDATE story_drafts SET created_item=?,item_url=?,revision=revision+1,updated_at=? WHERE id=?",
                (wid, result["url"], now, d["id"]),
            )
        elif kind == "review":
            confirmed = json.loads(job["payload"])
            fid = result.get("feature", {}).get("id")
            if result.get("needs_epic"):
                result = {"needs_epic": True}
            elif type(fid) is not int or not 0 < fid <= 2147483647:
                raise ValueError("未取得有效的项目专属特性")
            elif confirmed.get("feature_id") not in (None, fid):
                raise ValueError("特性编号与核对结果不符")
            result["credential_revision"] = confirmed["credential_revision"]
            result["id"] = identifier
            c.execute(
                "UPDATE story_drafts SET review=?,updated_at=? WHERE id=?",
                (dump(result), now, d["id"]),
            )
        else:
            doc = document(result["document"], d["project"])
            payload = json.loads(job["payload"])
            names = [
                i[0]
                for i in c.execute(
                    "SELECT name FROM story_assets WHERE job_id=?", (identifier,)
                )
            ]
            user_message = (
                payload["text"]
                if kind != "import"
                else f"导入 TFS #{payload['item']}\n" + result["import_text"]
            )
            user_turn = {"role": "user", "text": user_message, "files": names}
            if payload.get("answers"):
                if len(payload["answers"]) == 1:
                    user_turn["answer_to"] = payload["answers"][0]["question"]
                else:
                    user_turn["answers"] = payload["answers"]
            if payload.get("answer_to"):
                user_turn["answer_to"] = payload["answer_to"]
            # Keep the public pending list and revision-checked indexes stable.
            # Only the latest assistant turn needs a snapshot of the open cards.
            pending = result.get("pending", [])
            cards = {}
            if d["messages"]:
                last = d["messages"][-1]
                for card in [last.get("question"), *last.pop("cards", [])]:
                    if card and card["text"] in pending:
                        cards[card["text"]] = card
            for card in result.get("cards", []):
                if card["text"] in pending and (
                    card.get("options") or card["text"] not in cards
                ):
                    cards[card["text"]] = card
            messages = d["messages"] + [
                user_turn,
                {
                    "role": "assistant",
                    "text": result["reply"],
                    "question": result.get("question"),
                    "cards": [cards[p] for p in pending if p in cards],
                    "skills": result.get("skills", []),
                },
            ]
            c.execute(
                """UPDATE story_drafts SET title=?,document=?,messages=?,pending=?,sources=?,
                       revision=revision+1,imported_id=coalesce(imported_id,?),updated_at=? WHERE id=?""",
                (
                    doc["title"] or user_message[:75] or "新需求",
                    dump(doc),
                    dump(messages),
                    dump(pending),
                    dump(result.get("sources", [])),
                    payload["item"] if kind == "import" else None,
                    now,
                    d["id"],
                ),
            )
            c.execute(
                "UPDATE story_assets SET raw=NULL,preview='' WHERE job_id=?",
                (identifier,),
            )
        c.execute(
            "UPDATE story_jobs SET status=?,progress=?,partial='',updated_at=? WHERE id=?",
            (status, progress, now, identifier),
        )
        audit(c, d, kind + "." + status, {"job": identifier, "item": result.get("id")})
        return {"status": status}
