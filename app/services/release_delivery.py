"""Persist a complete multi-output release in one transaction."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, unquote, urlsplit

from ..db import transaction, utc_now
from .release_policy import release_outputs, requires_integrity


ACTIVE_RELEASE = {"capturing", "delivering", "releasing", "waiting_release"}


def _validate_release_urls(policy: dict, outputs: list[dict]) -> list[str]:
    base = urlsplit(policy.get("tfs_collection_url") or "")
    if len(outputs) < 2:
        raise ValueError("多产物发版必须提供完整交付结果")
    urls = []
    builds = set()
    for item in outputs:
        url = str(item.get("artifactsUrl") or "")
        parsed = urlsplit(url)
        build = item.get("buildId")
        project = str(item.get("tfsProject") or "")
        expected_path = base.path.rstrip("/") + f"/{project}/_build/results"
        query = parse_qs(parsed.query)
        if (item.get("result") != "succeeded" or item.get("expectedArtifactFound") is not True
                or item.get("artifactValid") is False or not project or "/" in project
                or type(build) is not int or build <= 0 or parsed.username or parsed.password or parsed.fragment
                or base.scheme not in {"http", "https"} or not base.netloc
                or parsed.scheme != base.scheme or parsed.netloc.casefold() != base.netloc.casefold()
                or unquote(parsed.path).casefold() != expected_path.casefold()
                or query.get("buildId") != [str(build)] or query.get("view") != ["artifacts"]):
            raise ValueError("交付结果中包含未验证或不属于当前 TFS 项目的产物")
        urls.append(url)
        builds.add((project.casefold(), build))
    if len(builds) != len(outputs):
        raise ValueError("发版结果包含重复的构建产物")
    return urls


def record(request_id: str, result: dict, *, batch_id: str = "") -> dict:
    with transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        task = conn.execute(
            "SELECT status,task_type,policy_snapshot FROM delivery_requests WHERE id=?", (request_id,),
        ).fetchone()
        if not task:
            raise ValueError("交付任务不存在")
        policy = json.loads(task["policy_snapshot"])
        if task["task_type"] != "development" or requires_integrity(policy):
            raise ValueError("当前任务需要使用已配置的专用交付方式")
        if batch_id:
            batch = conn.execute(
                """SELECT b.result FROM release_members m JOIN release_batches b ON b.id=m.batch_id
                   WHERE m.request_id=? AND b.id=? AND b.status='completed'""", (request_id, batch_id),
            ).fetchone()
            if not batch:
                raise ValueError("找不到当前任务的已完成发版批次")
            result = json.loads(batch["result"])
        outputs = release_outputs(result)
        urls = _validate_release_urls(policy, outputs)
        event_type = "release.shared" if batch_id else "release.completed"
        metadata = json.dumps({"action": "reuse", "batch_id": batch_id, "result": result} if batch_id else result,
                              ensure_ascii=False, sort_keys=True)
        if len(metadata) > 250000:
            raise ValueError("发版结果超过记录大小限制")
        existing = {item["external_url"]: item["id"] for item in conn.execute(
            """SELECT id,external_url FROM delivery_artifacts
               WHERE request_id=? AND kind='release_artifact' ORDER BY id DESC""", (request_id,),
        )}
        has_event = conn.execute(
            "SELECT 1 FROM delivery_events WHERE request_id=? AND event_type=? AND metadata=?",
            (request_id, event_type, metadata),
        ).fetchone()
        if has_event and all(url in existing for url in urls):
            return {"artifact_ids": [existing[url] for url in urls]}
        if task["status"] not in ACTIVE_RELEASE:
            raise ValueError("任务不在发版阶段")
        now = utc_now()
        prefix = "合并发版" if batch_id else "自动发版"
        for item, url in zip(outputs, urls, strict=True):
            if url in existing:
                continue
            name = f"{prefix} · {item.get('pipelineName') or 'TFS 流水线'} · Build #{item['buildId']}"
            existing[url] = conn.execute(
                """INSERT INTO delivery_artifacts(request_id,kind,name,external_url,created_at)
                   VALUES(?,'release_artifact',?,?,?)""", (request_id, name, url, now),
            ).lastrowid
        if not has_event:
            builds = "、".join(f"#{item['buildId']}" for item in outputs)
            message = f"{prefix}已记录 {len(outputs)} 项交付产物（Build {builds}）"
            conn.execute(
                """INSERT INTO delivery_events(request_id,event_type,level,message,metadata,created_at)
                   VALUES(?,?,'info',?,?,?)""", (request_id, event_type, message, metadata, now),
            )
        return {"artifact_ids": [existing[url] for url in urls]}
