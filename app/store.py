from __future__ import annotations

import json
import logging
import socket
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from .config import settings
from .db import (
    add_artifact, add_event, prior_request_history, request_detail, row, transaction,
    update_request, update_step, utc_now,
)
from .services.oss_storage import OssArtifactStorage, cleanup_local_deliveries
from .services import project_learning, model_settings, release_coordination, system_release, task_controls
from .services.command_logs import bounded_log
from .services.development_retry import CloudUnavailable, transient_connection


logger = logging.getLogger("autodev.remote_store")


def _configured_oss():
    if not settings.oss_enabled:
        return None
    return OssArtifactStorage(
        access_key_id=settings.aliyun_access_key_id,
        access_key_secret=settings.aliyun_access_key_secret,
        region=settings.oss_region,
        endpoint=settings.oss_endpoint,
        bucket=settings.oss_bucket,
        prefix=settings.oss_prefix,
        url_expire_seconds=settings.oss_url_expire_seconds,
        retention_days=settings.oss_retention_days,
    )


class LocalStore:
    def claim_diagram(self):
        from .services import business_logic_diagrams
        return business_logic_diagrams.claim(settings.runner_id)

    def update_diagram(self, job, **fields):
        from .services import business_logic_diagrams
        return business_logic_diagrams.generation_update(job["request_id"], settings.runner_id, job["claim_token"], **fields)

    def complete_diagram(self, job, explanation, raw):
        from .services import business_logic_diagrams
        return business_logic_diagrams.complete(job["request_id"], settings.runner_id, job["claim_token"], explanation, raw)

    def send_diagram_mail(self, job):
        from .services import business_logic_diagrams
        return business_logic_diagrams.send_claimed(job["request_id"], settings.runner_id, job["claim_token"])

    @staticmethod
    def record_verified_release(request_id: str, result: dict) -> dict:
        from .services.verified_release import record
        return record(request_id, result)

    @staticmethod
    def record_workflow_release(request_id: str, result: dict, *, batch_id: str = "") -> dict:
        from .services.release_delivery import record
        return record(request_id, result, batch_id=batch_id)

    def workshop_notify(self,job):
        from .services.workshop_mail import send_claimed
        return send_claimed(job['id'],settings.runner_id,job['claim_token'])

    def workshop_claim(self):
        from .services import theme_workshop
        return theme_workshop.claim(settings.runner_id)

    def workshop_update(self,job,**fields):
        from .services import theme_workshop
        return theme_workshop.update(job['id'],settings.runner_id,job['claim_token'],**fields)

    def workshop_upload(self,job,raw,kind):
        from .services import theme_workshop
        return theme_workshop.add_asset(job['design_id'],None,raw,kind+'.webp',job_id=job['id'],runner_id=settings.runner_id,claim_token=job['claim_token'],kind=kind)

    def workshop_asset(self,job,asset_id):
        item=row('SELECT local_path FROM theme_assets WHERE id=? AND design_id=?',(asset_id,job['design_id']))
        if not item:raise RuntimeError('作品素材不存在')
        return Path(item['local_path']).read_bytes()

    def claim_followup(self):
        from .services import request_followups
        return request_followups.claim(settings.runner_id)

    def followup_update(self, item, **fields):
        from .services import request_followups
        return request_followups.update(item['id'], settings.runner_id, item['claim_token'], **fields)

    def claim_project_qa(self):
        from .services import project_qa
        return project_qa.claim(settings.runner_id)

    def project_qa_update(self, job, **fields):
        from .services import project_qa
        return project_qa.runner_update(job["id"], settings.runner_id, job["claim_token"], **fields)

    def project_qa_asset(self, job, asset_id):
        from .services import project_qa
        return project_qa.runner_asset(job["id"], settings.runner_id, job["claim_token"], asset_id)["content"]

    def project_qa_complete_image(self, job, answer, raw, *, local_sources=None):
        return self.project_qa_update(job, status="completed", answer=answer, image=raw, local_sources=local_sources)

    def claim_system_release(self):
        return system_release.claim(settings.runner_id, str(uuid.uuid4()), supports_packages=True)

    def update_system_release(self, job, **fields):
        return system_release.update(job["id"], settings.runner_id, job["claim_token"], **fields)

    def system_release_storage(self):
        storage = _configured_oss()
        return storage.for_system_releases() if storage else None

    remote = False

    model_config = staticmethod(model_settings.for_request)
    release_claim = staticmethod(release_coordination.claim)
    release_finish = staticmethod(release_coordination.finish)
    control_update = staticmethod(task_controls.update)
    control_restart = staticmethod(task_controls.restart)

    def claim_control(self, active_ids):
        return task_controls.claim(settings.runner_id, active_ids, supports_stage_recovery=True)

    def next_queued(self) -> str | None:
        with transaction() as conn:
            item = conn.execute(
                """SELECT id FROM delivery_requests r WHERE status='queued'
                   AND NOT EXISTS (SELECT 1 FROM request_controls c JOIN delivery_requests s ON s.id=c.request_id
                     WHERE s.project_id=r.project_id AND c.action='rollback' AND c.status IN ('running','waiting_merge'))
                   ORDER BY created_at LIMIT 1"""
            ).fetchone()
            if not item:
                return None
            now = utc_now()
            changed = conn.execute(
                """UPDATE delivery_requests SET status='validating',started_at=COALESCE(started_at,?),updated_at=?
                   WHERE id=? AND status='queued'""",
                (now, now, item["id"]),
            ).rowcount
            return item["id"] if changed else None

    def next_waiting(self) -> str | None:
        now = utc_now()
        lease_until = (datetime.now(UTC) + timedelta(seconds=max(60, settings.poll_seconds * 3))).isoformat()
        with transaction() as conn:
            item = conn.execute(
                """SELECT id FROM delivery_requests
                   WHERE status IN ('waiting_merge','waiting_release','waiting_retry','waiting_analysis_sync') AND (next_poll_at IS NULL OR next_poll_at<=?)
                   ORDER BY updated_at LIMIT 1""",
                (now,),
            ).fetchone()
            if not item:
                return None
            conn.execute(
                "UPDATE delivery_requests SET next_poll_at=?,updated_at=? WHERE id=? AND status IN ('waiting_merge','waiting_release','waiting_retry','waiting_analysis_sync')",
                (lease_until, now, item["id"]),
            )
            return item["id"]

    @staticmethod
    def detail(request_id: str) -> dict[str, Any] | None:
        return request_detail(request_id)

    @staticmethod
    def update_request(request_id: str, **fields: Any) -> None:
        update_request(request_id, **fields)

    @staticmethod
    def update_step(request_id: str, step_code: str, status: str, message: str = "") -> None:
        update_step(request_id, step_code, status, message)

    @staticmethod
    def add_event(
        request_id: str,
        event_type: str,
        message: str,
        *,
        level: str = "info",
        metadata: dict[str, Any] | None = None,
        event_id: str | None = None,
    ) -> None:
        add_event(request_id, event_type, message, level=level, metadata=metadata, event_id=event_id)

    @staticmethod
    def add_artifact(request_id: str, kind: str, name: str, local_path: str = "", external_url: str = "") -> int:
        return add_artifact(request_id, kind, name, local_path, external_url)

    def get_status(self, request_id: str) -> str | None:
        item = row("SELECT status FROM delivery_requests WHERE id=?", (request_id,))
        return item["status"] if item else None

    @staticmethod
    def prior_requests(project_key: str, work_item_id: int, request_id: str, limit: int = 8) -> list[dict[str, Any]]:
        return prior_request_history(project_key, work_item_id, exclude_request_id=request_id, limit=limit)

    @staticmethod
    def ensure_acceptance(
        request_id: str, criteria: str | list[dict[str, Any]], revision: int | None = None,
        source: str = "requirement",
    ) -> dict[str, Any]:
        return project_learning.ensure_acceptance(request_id, criteria, revision=revision, source=source)

    @staticmethod
    def relevant_experiences(
        project_key: str, work_item_id: int, query: str, request_id: str = "", limit: int = 5,
    ) -> list[dict[str, Any]]:
        return project_learning.retrieve_lessons(project_key, work_item_id, query, request_id=request_id, limit=limit)

    @staticmethod
    def sync_experience(request_id: str) -> Any:
        return project_learning.sync_experience(request_id)

    def notify(self, request_id: str, *, action_required: bool, terminal: bool = False) -> None:
        raise RuntimeError("本地存储不使用远程通知接口")

    @staticmethod
    def queue_tianfu_review_notice(request_id: str) -> list[int]:
        from .services.pr_permission_mail import queue
        return queue(request_id)


class RemoteStore:
    """Cloud control-plane adapter used by the outbound-only Windows runner."""
    def claim_diagram(self):
        response = self._request("POST", "/api/runner/business-logic-diagrams/claim", json={"runner_id": self.runner_id})
        return None if response.status_code == 404 else self._json(response).get("job")

    def update_diagram(self, job, **fields):
        return self._json(self._request("PATCH", f'/api/runner/business-logic-diagrams/{job["request_id"]}', json={
            "runner_id": self.runner_id, "claim_token": job["claim_token"], **fields,
        }))

    def complete_diagram(self, job, explanation, raw):
        return self._json(self._request("POST", f'/api/runner/business-logic-diagrams/{job["request_id"]}/complete',
            data={"runner_id": self.runner_id, "claim_token": job["claim_token"], "explanation": explanation},
            files={"file": ("business-logic.png", raw, "image/png")}, timeout=httpx.Timeout(90, connect=15)))

    def send_diagram_mail(self, job):
        return self._json(self._request("POST", f'/api/runner/business-logic-diagrams/{job["request_id"]}/notify',
            json={"runner_id": self.runner_id, "claim_token": job["claim_token"]}))

    def record_verified_release(self, request_id: str, result: dict) -> dict:
        return self._json(self._request("POST", f"/api/runner/requests/{request_id}/verified-release", json={"result": result}))

    def record_workflow_release(self, request_id: str, result: dict, *, batch_id: str = "") -> dict:
        return self._json(self._request("POST", f"/api/runner/requests/{request_id}/workflow-release",
                                       json={"result": result, "batch_id": batch_id}))

    def workshop_notify(self,job):
        return self._json(self._request('POST',f'/api/runner/workshop/jobs/{job["id"]}/notify',json={
            'runner_id':self.runner_id,'claim_token':job['claim_token']}))['result']

    def workshop_claim(self):
        return self._json(self._request('POST','/api/runner/workshop/claim',json={'runner_id':self.runner_id})).get('job')

    def workshop_update(self,job,**fields):
        return self._json(self._request('PATCH',f'/api/runner/workshop/jobs/{job["id"]}',json={
            'runner_id':self.runner_id,'claim_token':job['claim_token'],**fields}))

    def workshop_upload(self,job,raw,kind):
        return self._json(self._request('POST',f'/api/runner/workshop/jobs/{job["id"]}/assets',
            data={'runner_id':self.runner_id,'claim_token':job['claim_token'],'kind':kind},
            files={'file':(kind+'.webp',raw,'image/webp')}))['asset']

    def workshop_asset(self,job,asset_id):
        response=self._request('GET',f'/api/runner/workshop/jobs/{job["id"]}/assets/{asset_id}',
            params={'runner_id':self.runner_id,'claim_token':job['claim_token']})
        response.raise_for_status();return response.content

    def claim_followup(self):
        return self._json(self._request('POST', '/api/runner/followups/claim', json={'runner_id': self.runner_id})).get('item')

    def followup_update(self, item, **fields):
        return self._json(self._request('PATCH', f"/api/runner/followups/{item['id']}", json={
            'runner_id': self.runner_id, 'claim_token': item['claim_token'], **fields,
        }))['item']

    def claim_project_qa(self):
        response = self._request("POST", "/api/runner/project-qa/claim", json={"runner_id": self.runner_id})
        return None if response.status_code == 404 else self._json(response).get("job")

    def project_qa_update(self, job, **fields):
        return self._json(self._request("PATCH", f"/api/runner/project-qa/{job['id']}", json={
            "runner_id": self.runner_id, "claim_token": job["claim_token"], **fields,
        }, timeout=12.0))

    def project_qa_asset(self, job, asset_id):
        response = self._request("GET", f"/api/runner/project-qa/{job['id']}/assets/{asset_id}", params={
            "runner_id": self.runner_id, "claim_token": job["claim_token"],
        })
        response.raise_for_status()
        return response.content

    def project_qa_complete_image(self, job, answer, raw, *, local_sources=None):
        data = {
            "runner_id": self.runner_id, "claim_token": job["claim_token"], "answer": answer,
        }
        if local_sources:
            data["local_sources"] = json.dumps(local_sources, ensure_ascii=False)
        return self._json(self._request("POST", f"/api/runner/project-qa/{job['id']}/complete-image", data=data,
                                        files={"file": ("project-design.png", raw, "application/octet-stream")}))

    def claim_system_release(self):
        response = self._request("POST", "/api/runner/system-releases/claim", json={
            "runner_id": self.runner_id, "claim_token": str(uuid.uuid4()), "supports_packages": True,
        }, timeout=12.0)
        return None if response.status_code == 404 else self._json(response).get("job")

    def update_system_release(self, job, **fields):
        return self._json(self._request("PATCH", f"/api/runner/system-releases/{job['id']}", json={
            "runner_id": self.runner_id, "claim_token": job["claim_token"], **fields,
        }, timeout=12.0))

    def system_release_storage(self):
        return self.oss_storage.for_system_releases() if self.oss_storage else None

    def claim_control(self, active_ids):
        return self._json(self._request('POST', '/api/runner/controls/claim', json={
            'runner_id': self.runner_id, 'active_ids': active_ids, 'supports_stage_recovery': True,
        })).get('control')

    def control_update(self, control_id, *, status, message, result):
        return self._json(self._request('PATCH', f'/api/runner/controls/{control_id}', json={'status': status, 'message': message, 'result': result}))

    def control_restart(self, control_id):
        return self._json(self._request('POST', f'/api/runner/controls/{control_id}/restart', json={}))['id']

    remote = True

    def __init__(self, cloud_url: str, token: str, runner_id: str) -> None:
        if not cloud_url:
            raise RuntimeError("本机执行器缺少 AUTODEV_CLOUD_URL")
        if not token:
            raise RuntimeError("本机执行器缺少 AUTODEV_RUNNER_TOKEN 或对应 _FILE")
        self.runner_id = runner_id
        self.execution_session_id = uuid.uuid4().hex
        self.client = httpx.Client(
            base_url=cloud_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}", "X-AutoDev-Runner-Id":runner_id,
                     "X-AutoDev-Execution-Session":self.execution_session_id},
            timeout=httpx.Timeout(60, connect=15),
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=20),
            follow_redirects=False,
        )
        self.oss_storage = _configured_oss()

    def close(self) -> None:
        self.client.close()

    def heartbeat(
        self,
        state: str = "idle",
        current_request_id: str | None = None,
        codex_usage: dict[str, Any] | None = None,
        current_request_ids: list[str] | None = None,
        max_concurrency: int | None = None,
        system_release_targets: dict[str, dict] | None = None,
        system_package_targets: dict[str, dict] | None = None,
    ) -> None:
        self._json(
            self._request(
                "POST",
                "/api/runner/heartbeat",
                json={
                    "runner_id": self.runner_id,
                    "execution_session_id": self.execution_session_id,
                    "hostname": socket.gethostname(),
                    "version": settings.runner_version,
                    "state": state,
                    "current_request_id": current_request_id,
                    "current_request_ids": current_request_ids or ([current_request_id] if current_request_id else []),
                    "max_concurrency": max_concurrency,
                    "codex_usage": codex_usage or {},
                    "system_release_targets": system_release_targets or {},
                    "system_package_targets": system_package_targets or {},
                },
            )
        )

    def sync_projects(self, projects: list[dict[str, Any]]) -> list[dict[str, Any]]:
        data = self._json(
            self._request(
                "PUT",
                "/api/runner/projects",
                json={"runner_id": self.runner_id, "projects": projects},
            )
        )
        return data.get("projects", [])

    def recover_interrupted(self) -> dict:
        return self._json(self._request('POST','/api/runner/recover-interrupted',json={
            'runner_id':self.runner_id,'execution_session_id':self.execution_session_id}))

    def claim_intake(self) -> dict[str, Any] | None:
        data = self._json(
            self._request("POST", "/api/runner/intakes/claim", json={"runner_id": self.runner_id})
        )
        return data.get("intake")

    def route_intake(
        self,
        intake_id: str,
        *,
        project_key: str | None = None,
        project_keys: list[str] | None = None,
        classification: list[dict[str, Any]] | None = None,
        work_item_title: str = "",
        error_message: str = "",
    ) -> list[str]:
        data = self._json(
            self._request(
                "POST",
                f"/api/runner/intakes/{intake_id}/route",
                json={
                    "runner_id": self.runner_id,
                    "project_key": project_key,
                    "project_keys": project_keys or ([project_key] if project_key else []),
                    "classification": classification or [],
                    "work_item_title": work_item_title,
                    "error_message": error_message,
                },
            )
        )
        return list(data.get("request_ids") or ([data["request_id"]] if data.get("request_id") else []))

    def finalize_joint(self, request_id: str) -> dict[str, Any]:
        return self._json(
            self._request("POST", f"/api/runner/requests/{request_id}/joint-finalize", json={})
        )

    def notify_joint_review(self, request_id: str) -> dict[str, Any]:
        return self._json(
            self._request("POST", f"/api/runner/requests/{request_id}/joint-review-notify", json={})
        )

    def next_queued(self) -> str | None:
        data = self._json(self._request("POST", "/api/runner/claim", json={"runner_id": self.runner_id}))
        item = data.get("request")
        return item["id"] if item else None

    def next_waiting(self) -> str | None:
        data = self._json(self._request("GET", "/api/runner/pollable", params={"runner_id": self.runner_id}))
        item = data.get("request")
        return item["id"] if item else None

    def detail(self, request_id: str) -> dict[str, Any] | None:
        response = self._request("GET", f"/api/runner/requests/{request_id}")
        if response.status_code == 404:
            return None
        return self._json(response)["request"]

    def list_tasks(self, limit: int = 80) -> list[dict[str, Any]]:
        data = self._json(
            self._request("GET", "/api/runner/tasks", params={"runner_id": self.runner_id, "limit": limit})
        )
        return data.get("tasks", [])

    def prior_requests(self, project_key: str, work_item_id: int, request_id: str, limit: int = 8) -> list[dict[str, Any]]:
        data = self._json(
            self._request(
                "GET",
                "/api/runner/request-history",
                params={
                    "project_key": project_key,
                    "work_item_id": work_item_id,
                    "request_id": request_id,
                    "limit": limit,
                },
            )
        )
        return list(data.get("history") or [])

    def codex_watch_active(self, request_id: str) -> bool:
        data = self._json(self._request("GET", f"/api/runner/requests/{request_id}/codex-watch/active"))
        return bool(data.get("active"))

    def ensure_acceptance(
        self, request_id: str, criteria: str | list[dict[str, Any]], revision: int | None = None,
        source: str = "requirement",
    ) -> dict[str, Any]:
        data = self._json(self._request(
            "POST", f"/api/runner/requests/{request_id}/acceptance",
            json={"criteria": criteria, "revision": revision, "source": source},
        ))
        return data["acceptance"]

    def relevant_experiences(
        self, project_key: str, work_item_id: int, query: str, request_id: str = "", limit: int = 5,
    ) -> list[dict[str, Any]]:
        data = self._json(self._request(
            "POST", "/api/runner/project-experiences/search",
            json={"project_key": project_key, "work_item_id": work_item_id,
                  "query": query[:12000], "request_id": request_id, "limit": max(1, min(10, limit))},
        ))
        return list(data.get("lessons") or [])

    def sync_experience(self, request_id: str) -> Any:
        data = self._json(self._request("POST", f"/api/runner/requests/{request_id}/experience", json={}))
        return data.get("experience")

    def publish_codex_events(self, request_id: str, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        self._json(
            self._request(
                "POST",
                f"/api/runner/requests/{request_id}/codex-watch/events",
                json={"events": events},
            )
        )

    def update_request(self, request_id: str, **fields: Any) -> None:
        self._json(self._request("PATCH", f"/api/runner/requests/{request_id}", json={"fields": fields}))

    def update_step(self, request_id: str, step_code: str, status: str, message: str = "") -> None:
        self._json(
            self._request(
                "PATCH",
                f"/api/runner/requests/{request_id}/steps/{step_code}",
                json={"status": status, "message": bounded_log(message)},
            )
        )

    def add_event(
        self,
        request_id: str,
        event_type: str,
        message: str,
        *,
        level: str = "info",
        metadata: dict[str, Any] | None = None,
        event_id: str | None = None,
    ) -> None:
        # Buffered progress is retried by DevelopmentProgress. Do not stall
        # the model's notification reader for four full HTTP timeouts.
        policy = {"attempts": 1, "timeout": httpx.Timeout(10, connect=5)} if event_id else {}
        self._json(
            self._request(
                "POST",
                f"/api/runner/requests/{request_id}/events",
                json={"event_type": event_type, "message": bounded_log(message), "level": level,
                      "metadata": metadata or {}, "event_id": event_id or uuid.uuid4().hex},
                **policy,
            )
        )

    def add_artifact(self, request_id: str, kind: str, name: str, local_path: str = "", external_url: str = "") -> int:
        data = {"kind": kind, "name": name, "external_url": external_url}
        if local_path:
            path = Path(local_path)
            if not path.is_file():
                raise RuntimeError(f"待上传交付物不存在：{path}")
            max_bytes = settings.max_artifact_mb * 1024 * 1024
            if path.stat().st_size >= max_bytes:
                raise RuntimeError(f"交付物 {path.name} 达到或超过上传限制，单个文件必须小于 {settings.max_artifact_mb} MB")
            if self.oss_storage:
                _, oss_url = self.oss_storage.upload(request_id, kind, name, path)
                data["external_url"] = oss_url
                response = self._request("POST", f"/api/runner/requests/{request_id}/artifacts", data=data)
            else:
                with path.open("rb") as stream:
                    response = self.client.post(
                        f"/api/runner/requests/{request_id}/artifacts",
                        data=data,
                        files={"file": (name, stream, "application/octet-stream")},
                        timeout=httpx.Timeout(900, connect=15),
                    )
        else:
            response = self._request("POST", f"/api/runner/requests/{request_id}/artifacts", data=data)
        return int(self._json(response)["artifact_id"])

    def cleanup_expired_artifacts(self) -> tuple[int, int]:
        remote_deleted = 0
        if self.oss_storage:
            releases = self.oss_storage.for_system_releases()
            remote_deleted = self.oss_storage.cleanup_expired_objects(exclude_prefixes=(releases.prefix + "/",))
            remote_deleted += releases.cleanup_expired_objects()
        local_deleted = cleanup_local_deliveries(settings.delivery_dir, settings.oss_retention_days)
        return remote_deleted, local_deleted

    def get_status(self, request_id: str) -> str | None:
        return self._json(self._request('GET', f'/api/runner/requests/{request_id}/status')).get('status')

    def model_config(self, request_id: str) -> dict:
        return self._json(self._request("POST", f"/api/runner/requests/{request_id}/model-config"))

    def release_claim(self, request_id: str) -> dict:
        return self._json(self._request("POST", f"/api/runner/requests/{request_id}/release-claim", json={"token": str(uuid.uuid4())}))

    def release_finish(self, request_id: str, batch_id: str, result: dict, *, failed: bool = False) -> dict:
        return self._json(self._request("POST", f"/api/runner/requests/{request_id}/release-finish", json={"batch_id": batch_id, "result": result, "failed": failed}))

    def notify(self, request_id: str, *, action_required: bool, terminal: bool = False) -> None:
        self._json(
            self._request(
                "POST",
                f"/api/runner/requests/{request_id}/notify",
                json={"action_required": action_required, "terminal": terminal},
            )
        )

    def queue_tianfu_review_notice(self, request_id: str) -> list[int]:
        response = self._request("POST", f"/api/runner/requests/{request_id}/review-permission-notify")
        return self._json(response)["queued_pr_ids"]

    def _request(self, method: str, url: str, *, attempts: int = 4, **kwargs: Any) -> httpx.Response:
        transient_statuses = {429, 502, 503, 504}
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                response = self.client.request(method, url, **kwargs)
                if response.status_code not in transient_statuses or attempt + 1 == attempts:
                    return response
                last_error = RuntimeError(f"HTTP {response.status_code}")
            except httpx.TransportError as exc:
                if not transient_connection(exc):
                    raise RuntimeError(f"云端连接失败：{exc}") from exc
                last_error = exc
                if attempt + 1 == attempts:
                    raise CloudUnavailable(f"云端连接失败：{exc}") from exc
            delay = 0.4 * (2 ** attempt)
            logger.warning(
                "云端接口暂时不可用，%.1f 秒后重试 (%s/%s) method=%s path=%s error=%s",
                delay,
                attempt + 2,
                attempts,
                method,
                url,
                last_error,
            )
            time.sleep(delay)
        raise RuntimeError(f"云端接口调用失败：{last_error}")

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        if response.is_redirect:
            raise RuntimeError("云端地址发生重定向，请把 AUTODEV_CLOUD_URL 配置为最终 HTTPS 地址")
        if response.status_code in {408, 429, 502, 503, 504}:
            raise CloudUnavailable(f"云端接口暂时不可用（HTTP {response.status_code}）")
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text
            raise RuntimeError(f"云端接口失败 ({response.status_code})：{detail}") from exc
        return response.json()
