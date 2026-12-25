from __future__ import annotations

import json
import html
import os
import re
import shutil
import subprocess
import threading
import zipfile
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .config import settings
from .db import utc_now
from .domain import (
    DELIVERY_OPTION_AUTO_RELEASE,
    DELIVERY_OPTION_LICENSE_REQUEST,
    DELIVERY_OPTION_MERGE_SCREENSHOT,
    REVIEW_DELIVERY_MODES,
    SICHUAN_APPROVAL_DELIVERY_MODES,
    DeliveryMode,
    RunStatus,
    TaskType,
)
from .services.codex_runner import CodexRunner
from .services.artifact_contract import enforce_artifact_policy, tianfu_starter
from .services.starter_config import separate_starter_configs
from .services.database_audit import DatabaseWriteJournal
from .services.development_retry import DevelopmentProgress, retry_cloud
from .services.task_cancellation import TaskCancelled as Cancelled
from .services.commit_policy import (
    assert_delivery_history, committable_changes, stage_delivery_changes, preserve_validation_before_sync,
)
from .services.delivery import (
    ArtifactService,
    Mailer,
    changed_files,
    git,
    protected_changes,
    repository_short_name,
    run_command,
)
from .services.tfs import CHONGQING_REVIEW_PROJECT, TIANFU_REVIEW_PROJECT, TfsClient, TfsConnectionError
from .services import java_code_checks, pr_validation_recovery, sonar_learning, submission_verification, tfs_merge_checks
from .services.analysis_sync import report_ready
from .services.command_logs import bounded_log, progress_text
from .services.pipeline_release import TfsPipelineReleaseError, TfsPipelineReleaseService
from .services.process_env import git_authenticated_env, sanitized_process_env
from .services.project_learning import work_item_criteria
from .project_catalog import load_project_presets, resolve_projects_for_work_item
from .services.development_risks import development_risks, critical_risk
from .services.quality_gates import (
    evaluate_analysis_quality,
    evaluate_development_quality,
    normalize_acceptance_ledger,
)
from .live_stream import LiveCodexPublisher
from .store import LocalStore


logger = logging.getLogger("autodev.worker")


class Worker:
    _workspace_lock = threading.RLock()

    def __init__(self, store=None) -> None:
        self.store = store or LocalStore()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self._jobs: set[threading.Thread] = set()
        self._active_lock = threading.RLock()
        self._active_request_ids: set[str] = set()
        self.workshop_active_count = 0
        self.project_qa_active = False
        self.qa_wakeup = threading.Event()
        self.system_release_active = False
        public_base_url = settings.cloud_url or settings.public_base_url if self.store.remote else settings.public_base_url
        self.artifacts = ArtifactService(
            recorder=self.store.add_artifact,
            detail_loader=self.store.detail,
            public_base_url=public_base_url,
        )
        self.mailer = Mailer()

    def start(self) -> None:
        with self._active_lock:
            if self._jobs or (self.thread and self.thread.is_alive()):
                return
            self.stop_event.clear()
            self.thread = threading.Thread(target=self._loop, name="autodev-dispatch", daemon=True)
            self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.qa_wakeup.set()
        self.join(timeout=5)

    def join(self, timeout: float | None = None) -> None:
        deadline = time.monotonic() + timeout if timeout is not None else None
        if self.thread:
            self.thread.join(timeout=timeout)
        with self._active_lock:
            jobs = tuple(self._jobs)
        for job in jobs:
            job.join(timeout=max(0, deadline - time.monotonic()) if deadline is not None else None)

    def _dispatch(self, operation, *args, background: bool) -> None:
        if not background:
            operation(*args)
            return

        def run():
            try:
                operation(*args)
            except Exception:
                logger.exception("执行器后台操作异常")
            finally:
                with self._active_lock:
                    self._jobs.discard(threading.current_thread())

        job = threading.Thread(target=run, name="autodev-task", daemon=True)
        with self._active_lock:
            self._jobs.add(job)
            try:
                job.start()
            except RuntimeError:
                self._jobs.discard(job)
                job = None
        if job is None:
            operation(*args)

    def _dispatch_request(self, request_id: str, operation, *, background: bool) -> None:
        with self._active_lock:
            if request_id in self._active_request_ids:
                return
            self._active_request_ids.add(request_id)

        def run():
            try:
                operation(request_id)
            finally:
                self._set_active(request_id, False)

        self._dispatch(run, background=background)

    @property
    def current_request_ids(self) -> list[str]:
        with self._active_lock:
            return sorted(self._active_request_ids)

    @property
    def current_request_id(self) -> str | None:
        active = self.current_request_ids
        return active[0] if active else None

    def _set_active(self, request_id: str, active: bool) -> None:
        with self._active_lock:
            if active:
                self._active_request_ids.add(request_id)
            else:
                self._active_request_ids.discard(request_id)

    def progress_output(self, request_id: str, event_type: str):
        last_message, last_at = "", 0.0

        def publish(line: str) -> None:
            nonlocal last_message, last_at
            kind = "deployment.output" if line.startswith("部署验证") else event_type
            transition = False
            if event_type == "release.output" and kind == event_type:
                match = re.match(r"build (\d+): status=(\w+) result=(\w+)", line)
                transition = bool(match) or line.startswith(("TFS 查询重试", "TFS 查询恢复"))
                if match:
                    build, status, result = match.groups()
                    state = {"notStarted": "等待 TFS 构建代理", "inProgress": "正在构建",
                             "completed": {"succeeded": "构建成功", "failed": "构建失败"}.get(result, result)}.get(status, status)
                    line = f"TFS Build #{build} {state}"
            moment = time.monotonic()
            if not line or line == last_message or (not transition and kind == event_type and moment - last_at < 3):
                return
            try:
                self.store.add_event(request_id, kind, line)
            except Exception:
                logger.warning("实时进展上报失败 request_id=%s", request_id)
            last_message, last_at = line, moment

        return publish

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            processed = False
            try:
                processed = self.process_once(background=True)
            except Exception:
                # 单个任务的异常会在 run_request/poll_merge 中落库；这里避免工作线程退出。
                logger.exception("任务轮询循环发生异常")
            if not processed:
                # Q&A shares the live notification but keeps its own claim
                # and single-flight lock. Do not poll all build queues on a ping.
                until = time.monotonic() + settings.poll_seconds
                while not self.stop_event.is_set() and time.monotonic() < until:
                    if not self.qa_wakeup.wait(max(0, until - time.monotonic())):
                        break
                    self.qa_wakeup.clear()
                    if not self.stop_event.is_set():
                        try:
                            self._process_project_qa(background=True)
                        except Exception:
                            logger.exception("问答领取失败，将在下次轮询时重试")

    def process_once(self, *, background: bool = False) -> bool:
        controlled = self._process_control(background=background)
        routed = False
        if self.store.remote:
            intake = self.store.claim_intake()
            if intake:
                routed = True
                self._dispatch(self._route_intake, intake, background=background)
        followup = self._process_followup(background=background)
        workshop = self._process_workshop(background=background)
        queued = self.store.next_queued()
        if queued:
            logger.info("开始执行研发任务 request_id=%s", queued)
            self._dispatch_request(queued, self.run_request, background=background)
            if not background:
                return True
        waiting = self.store.next_waiting()
        if waiting:
            logger.info("检查 PR 合并状态 request_id=%s", waiting)
            self._dispatch_request(waiting, self.poll_merge, background=background)
        project_qa = self._process_project_qa(background=background)
        system_release = self._process_system_release(background=background)
        return bool(routed or controlled or followup or workshop or queued or waiting or project_qa or system_release)

    def _process_system_release(self, *, background: bool = False) -> bool:
        claim = getattr(self.store, "claim_system_release", None)
        if not callable(claim) or self.system_release_active:
            return False
        job = claim()
        if not job:
            return False
        self.system_release_active = True
        self._dispatch(self._run_system_release, job, background=background)
        return True

    def _run_system_release(self, job: dict) -> None:
        try:
            from .services.system_release_runner import execute
            execute(self.store, job, self.stop_event)
        finally:
            self.system_release_active = False

    def _process_project_qa(self, *, background: bool = False) -> bool:
        claim = getattr(self.store, "claim_project_qa", None)
        if not callable(claim):
            return False
        with self._active_lock:
            if self.project_qa_active:
                return False
            self.project_qa_active = True
        try:
            job = claim()
        except Exception:
            with self._active_lock:
                self.project_qa_active = False
            raise
        if not job:
            with self._active_lock:
                self.project_qa_active = False
            return False
        self._dispatch(self._run_project_qa, job, background=background)
        return True

    def _run_project_qa(self, job: dict) -> None:
        try:
            from .services.project_qa_runner import process_turn
            process_turn(self.store, job, self.stop_event)
        finally:
            with self._active_lock:
                self.project_qa_active = False
            self.qa_wakeup.set()

    def _process_workshop(self, *, background: bool = False) -> bool:
        with self._active_lock:
            if self.workshop_active_count:
                return False
            self.workshop_active_count = 1
        try:
            claim_diagram = getattr(self.store, "claim_diagram", None)
            diagram = claim_diagram() if callable(claim_diagram) else None
            claim = getattr(self.store, "workshop_claim", None)
            job = claim() if not isinstance(diagram, dict) and callable(claim) else None
        except Exception:
            with self._active_lock:
                self.workshop_active_count = 0
            raise
        if not isinstance(diagram, dict) and not isinstance(job, dict):
            with self._active_lock:
                self.workshop_active_count = 0
            return False
        self._dispatch(self._run_workshop, diagram, job, background=background)
        return True

    def _run_workshop(self, diagram, job) -> None:
        try:
            if isinstance(diagram, dict):
                from .services.business_logic_runner import process_diagram
                process_diagram(self.store, diagram, self.stop_event)
            else:
                from .services.workshop_runner import WorkshopProcessor
                WorkshopProcessor(self.store).run(job, self.stop_event)
        finally:
            with self._active_lock:
                self.workshop_active_count -= 1

    def _process_followup(self, *, background: bool = False) -> bool:
        claim = getattr(self.store, 'claim_followup', None)
        item = claim() if callable(claim) else None
        if not isinstance(item, dict):
            return False
        self._dispatch_request(item["request_id"], lambda _request_id: self._run_followup(item), background=background)
        return True

    def _run_followup(self, item: dict) -> None:
        request_id = item['request_id']
        heartbeat_done = threading.Event()
        progress, thread_id = '正在核对交付代码与历史记录', ''
        deadline = time.monotonic() + 1200
        def cancelled():
            return self.stop_event.is_set() or time.monotonic() > deadline
        def heartbeat():
            while not heartbeat_done.wait(25):
                try:
                    self.store.followup_update(item, progress=progress, thread_id=thread_id)
                except Exception:
                    logger.warning('追问心跳失败 followup_id=%s', item['id'])
        heartbeat_thread = threading.Thread(target=heartbeat, name='autodev-followup-heartbeat', daemon=True)
        heartbeat_thread.start()
        try:
            detail = self.store.detail(request_id)
            if not detail or detail['status'] != 'delivered':
                raise RuntimeError('原任务已不处于交付状态，追问已停止')
            cwd = settings.data_dir / 'followups' / item['id']
            cwd.mkdir(parents=True, exist_ok=True)
            def on_event(event_type, message):
                nonlocal progress, thread_id
                if event_type == 'followup.thread':
                    thread_id = message
                elif event_type == 'devcore.event':
                    progress = str(message)[:500]
            result = CodexRunner().answer_followup(cwd=cwd, detail=detail, question=item['question'],
                history=item.get('history') or [], model_config=item['model_config'], on_event=on_event,
                is_cancelled=cancelled)
            heartbeat_done.set()
            heartbeat_thread.join(timeout=1)
            self.store.followup_update(item, status='completed', answer=result.result['answer'], thread_id=result.thread_id)
        except Exception as exc:
            heartbeat_done.set()
            heartbeat_thread.join(timeout=1)
            try:
                self.store.followup_update(item, status='failed', error_message=CodexRunner._failure_message({'message': str(exc)}))
            except Exception:
                logger.exception('追问结果上报失败 followup_id=%s', item['id'])
        finally:
            heartbeat_done.set()

    def _route_intake(self, intake: dict) -> None:
        try:
            projects, item, classification = resolve_projects_for_work_item(intake["work_item_id"])
            project_keys = [str(project["project_key"]) for project in projects]
            request_ids = self.store.route_intake(
                intake["id"],
                project_key=project_keys[0],
                project_keys=project_keys,
                classification=classification,
                work_item_title=str(item.get("title") or ""),
            )
            logger.info(
                "TFS 需求已自动归类 intake_id=%s work_item_id=%s projects=%s area_path=%s request_ids=%s",
                intake["id"], intake["work_item_id"], project_keys, item.get("area_path", ""), request_ids,
            )
        except Exception as exc:
            message = str(exc)[:2000]
            self.store.route_intake(intake["id"], error_message=message)
            logger.warning(
                "TFS 需求自动匹配项目失败 intake_id=%s work_item_id=%s error=%s",
                intake["id"], intake["work_item_id"], message,
            )

    def _process_control(self, *, background: bool = False) -> bool:
        claim = getattr(self.store, 'claim_control', None)
        if not callable(claim):
            return False
        control = claim(self.current_request_ids)
        if not isinstance(control, dict):
            return False
        self._dispatch_request(control["request_id"], lambda _request_id: self._run_control(control), background=background)
        return True

    def _run_control(self, control: dict) -> None:
        from .services import stage_recovery

        def save(status, message, result):
            control['result'] = result
            self.store.control_update(control['id'], status=status, message=message, result=result)
        try:
            detail = self.store.detail(control['request_id'])
            if control['action'] == 'rollback':
                from .services.code_rollback import execute
                save(*execute(control, detail, save))
            elif control['action'] in stage_recovery.CONTROL_ACTIONS:
                result = control.get("result") or {}
                self._recover_delivery_stage(detail, result["plan"])
                save("completed", "原任务已从已核对的阶段完成交付", result)
            elif control['action'] in {'cancel', 'restart'}:
                result = control.get('result') or {}
                result['pull_requests'] = []
                if not detail['policy_snapshot'].get('simulation_mode'):
                    tfs = TfsClient(detail['policy_snapshot']['tfs_collection_url'])
                    for state in detail.get('repository_states') or []:
                        ids = {int(state['pr_id'])} if state.get('pr_id') else set()
                        if state.get('branch') and state.get('status') not in {'prepared', 'base_synced'}:
                            # A create-PR response may have been lost after TFS accepted it.
                            ids.update(tfs.active_pull_requests_for_branch(state['repository_path'], state['branch'], state.get('base_branch') or detail['policy_snapshot'].get('base_branch') or 'dev'))
                        for pr_id in sorted(ids):
                            status = tfs.abandon_pull_request(state['repository_path'], pr_id)
                            result['pull_requests'].append({'id': pr_id, 'status': status})
                save('running', '原任务已停止；未合并 PR 已关闭，已合并代码保留', result)
                if control['action'] == 'restart':
                    request_id = self.store.control_restart(control['id'])
                    result['new_request_id'] = request_id
                    save('completed', '已从最新目标分支重新排队，使用新会话与新工作区', result)
                else:
                    save('completed', '任务已停止；已合并代码与已启动的外部发版不自动撤销', result)
            else:
                raise RuntimeError("执行器尚未支持此任务操作")
        except Exception as exc:
            if control['action'] in stage_recovery.CONTROL_ACTIONS and self.store.get_status(control['request_id']) not in {
                "delivered", "failed", "cancelled", "rejected",
            }:
                self._fail(control['request_id'], exc)
            save('failed', str(exc)[:3000], control.get('result') or {})

    def _recover_delivery_stage(self, detail: dict, recovery: dict) -> None:
        from .services import stage_recovery

        if not detail or stage_recovery.plan(detail, include_queued=True) != recovery:
            raise RuntimeError("交付检查点已变化，请重新核对任务")
        request_id = detail["id"]
        self._check_cancelled(request_id)
        project = enforce_artifact_policy(detail["policy_snapshot"])
        if recovery["action"] == stage_recovery.SYNC:
            self.artifacts.consolidate_sql(request_id, detail)
            detail = self.store.detail(request_id)
            blockers = self.artifacts.validate_artifact_policy(request_id, project)
            if blockers:
                raise RuntimeError("交付物复核未通过：" + "；".join(blockers))
            self.store.update_request(request_id, status=RunStatus.DELIVERING.value, current_step="deliver",
                                      completed_at=None, error_message="", progress=96)
            self.store.update_step(request_id, "deliver", "running", "使用原交付物恢复同步")
            self._synchronize_development_delivery(request_id, detail, project, resume=True)
            return

        self._collect_delivery_assets(request_id, detail, project)
        self.store.update_request(request_id, status=RunStatus.RELEASING.value, current_step="release",
                                  completed_at=None, error_message="", progress=93)
        self.store.update_step(request_id, "release", "running", recovery["description"])
        try:
            result = TfsPipelineReleaseService(on_progress=self.progress_output(request_id, "deployment.output")).retry_deployment(
                str(project.get("name") or detail["project_name"]), definition_id=recovery["definition_id"],
                build_id=recovery["build_id"],
            )
        except TfsPipelineReleaseError as exc:
            if exc.result.get("buildId") == recovery["build_id"]:
                self.store.add_event(request_id, "release.failed", "部署恢复未通过验证", level="error",
                                     metadata=stage_recovery.failed_release_metadata(exc.result))
            raise
        self._check_cancelled(request_id)
        from .services.deployment_sql14 import deploy_sql
        sql_message = deploy_sql(self, request_id, self.store.detail(request_id), project, result=result)
        self._record_release_result(request_id, result, project)
        self.store.update_step(request_id, "release", "completed", sql_message or "使用原构建产物完成部署验证")
        self._finish_development_delivery(request_id, self.store.detail(request_id), project)

    @staticmethod
    def _verify_build_baseline(worktree: Path, state: dict) -> None:
        target = state.get('base_branch') or 'dev'
        env = git_authenticated_env(settings.tfs_pat) if settings.tfs_pat else sanitized_process_env()
        git(worktree, 'fetch', 'origin', target, env=env)
        head = git(worktree, 'rev-parse', 'HEAD')
        remote = git(worktree, 'rev-parse', f'origin/{target}')
        if head != remote or head != state.get('base_branch_commit'):
            raise RuntimeError(f'{state.get("name", "仓库")} 构建提交与已推送的最新 {target} 不一致，未执行打包')

    def run_request(self, request_id: str) -> None:
        detail = self.store.detail(request_id)
        if not detail:
            return
        project = enforce_artifact_policy(detail["policy_snapshot"])
        task_type = str(detail.get("task_type") or TaskType.DEVELOPMENT.value)
        analysis_task = task_type == TaskType.ANALYSIS.value
        try:
            self._check_cancelled(request_id)
            self.store.update_request(request_id, status=RunStatus.VALIDATING.value, started_at=detail.get("started_at") or utc_now(), progress=5)
            self.store.update_step(request_id, "validate", "running", "正在读取并校验 TFS 需求")
            work_item = self._validate(detail, project)
            history_context = self.store.prior_requests(
                str(project.get("project_key") or detail.get("project_key") or ""),
                int(work_item["id"]),
                request_id,
            )
            self.store.update_request(
                request_id,
                title=work_item["title"],
                requirement_summary=self._plain_text(work_item.get("description", ""))[:60000],
                work_item_revision=work_item.get("revision"),
                history_context=history_context,
                error_message="",
                progress=15,
            )
            criteria, acceptance_source = work_item_criteria(work_item)
            acceptance_context = self.store.ensure_acceptance(
                request_id,
                criteria,
                revision=work_item.get("revision"),
                source=acceptance_source,
            )
            sonar_history = acceptance_context.pop("sonar_history", [])
            if not analysis_task and not project.get("simulation_mode"):
                project = {**project, "sonar_history": sonar_history}
                if sonar_history:
                    self.store.add_event(
                        request_id, "learning.sonar_loaded",
                        f"已载入 {len(sonar_history)} 条 Sonar 规则记录，按本项目历史 PR 去重排序",
                        metadata={"rules": sonar_history},
                    )
            project_lessons = self.store.relevant_experiences(
                str(project.get("project_key") or detail.get("project_key") or ""),
                int(work_item["id"]),
                "\n".join(self._plain_text(work_item.get(field, "")) for field in ("title", "description")),
                request_id=request_id,
                limit=5,
            )
            self.store.update_request(request_id, project_lesson_context=project_lessons)
            self.store.add_event(
                request_id, "learning.context_loaded",
                f"已冻结 {len(acceptance_context.get('items') or [])} 项验收标准，检索项目经验 {len(project_lessons)} 条；本轮不接入测试环境验证",
                metadata={"experience_ids": [item.get("id") for item in project_lessons]},
            )
            self.store.update_step(
                request_id,
                "validate",
                "completed",
                f"需求准入通过：{work_item.get('work_item_type', '—')} / {work_item.get('state', '—')}，revision {work_item.get('revision', '—')}",
            )
            self.store.add_event(request_id, "tfs.validated", f"TFS #{work_item['id']} 准入校验通过")
            self.store.add_event(
                request_id,
                "history.loaded",
                f"已检索同项目同需求历史记录 {len(history_context)} 条",
                metadata={"request_ids": [item.get("id") for item in history_context]},
            )
            self._validate_delivery_plan(request_id, detail, project)
            self._check_cancelled(request_id)

            self.store.update_request(request_id, current_step="prepare", progress=22)
            self.store.update_step(
                request_id,
                "prepare",
                "running",
                "正在创建只读分析工作区" if analysis_task else "正在创建隔离工作区",
            )
            repository_states: list[dict] = []
            if project.get("simulation_mode"):
                worktree, base_commit, branch = None, "demo-base-commit", f"feature/{work_item['id']}-demo"
            elif detail.get("supplement_answers") and self._resumable_worktrees(detail):
                repository_states = detail["repository_states"]
                workspace_paths = [Path(state["worktree_path"]) for state in repository_states]
                worktree = workspace_paths[0] if len(workspace_paths) == 1 else workspace_paths[0].parent
                base_commit = repository_states[0]["base_commit"]
                branch = detail.get("branch_name") or repository_states[0]["branch"]
                self.store.add_event(
                    request_id,
                    "workspace.resumed",
                    f"复用待补充任务的 {len(repository_states)} 个隔离仓库继续研发",
                )
            else:
                worktree, repository_states, branch = self._prepare_worktrees(request_id, work_item, project)
                base_commit = repository_states[0]["base_commit"]
            self.store.update_request(
                request_id,
                branch_name=branch,
                base_commit=base_commit,
                repository_states=repository_states,
            )
            repository_count = len(repository_states) or 1
            self.store.update_step(
                request_id,
                "prepare",
                "completed",
                self._workspace_prepared_message(project, repository_states, branch, repository_count),
            )
            self._check_cancelled(request_id)

            self.store.update_request(request_id, status=RunStatus.DEVELOPING.value, current_step="develop", progress=32)
            self.store.update_step(
                request_id,
                "develop",
                "running",
                "DevCore 正在结合代码、TFS 与开发库定位问题" if analysis_task else "正在拆解需求并核对 Git 仓库",
            )
            paths: list[str] = []
            if project.get("simulation_mode"):
                result = (
                    self._simulate_analysis(request_id, work_item)
                    if analysis_task
                    else self._simulate_development(request_id, work_item, acceptance_context)
                )
                codex_thread_id = "demo-thread"
            else:
                live_publisher = LiveCodexPublisher(request_id, self.store)
                progress_events = DevelopmentProgress(self.store, request_id, self.stop_event)
                try:
                    run = self._run_with_recovery(
                        request_id=request_id,
                        repository_states=repository_states,
                        cwd=worktree,
                        work_item=work_item,
                        project=project,
                        history_context=history_context,
                        acceptance_context=acceptance_context,
                        project_lessons=project_lessons,
                        on_event=progress_events,
                        on_live_event=live_publisher.emit,
                        resume_thread_id=detail.get("codex_thread_id") if detail.get("supplement_answers") else None,
                        supplement_requests=detail.get("supplement_requests") or [],
                        supplement_answers=detail.get("supplement_answers") or [],
                        task_type=task_type,
                        model_config=retry_cloud(lambda: self.store.model_config(request_id), wait=self.stop_event.wait),
                        repository_plan=detail.get("repository_plan") if not detail.get("supplement_answers") else None,
                    )
                    progress_events.finish()
                finally:
                    live_publisher.close()
                result, codex_thread_id = run.result, run.thread_id
                for state in repository_states:
                    state["changed_files"] = (changed_files if analysis_task else committable_changes)(Path(state["worktree_path"]), state["base_commit"])
                changed_states = [state for state in repository_states if state["changed_files"]]
                paths = [
                    f"{state['name']}/{relative}"
                    for state in changed_states
                    for relative in state["changed_files"]
                ]
                self.store.update_request(request_id, repository_states=repository_states)
                if analysis_task and paths:
                    self.store.update_request(
                        request_id,
                        codex_thread_id=codex_thread_id,
                        result_summary=str(result.get("summary") or ""),
                        analysis_result=result,
                    )
                    raise RuntimeError(
                        "问题分析任务必须保持工作区零改动，但检测到文件变化：" + "、".join(paths[:20])
                    )
                blocked = protected_changes(paths, project.get("protected_patterns", []))
                if blocked:
                    self.store.update_request(
                        request_id,
                        status=RunStatus.WAITING_APPROVAL.value,
                        current_step="develop",
                        progress=48,
                        codex_thread_id=codex_thread_id,
                        error_message="检测到受保护路径变更：" + "、".join(blocked),
                    )
                    self.store.update_step(request_id, "develop", "failed", "需要管理员确认共享/受保护代码影响")
                    self.store.add_event(request_id, "policy.protected_change", "检测到受保护路径变更，任务已暂停", level="warning", metadata={"paths": blocked})
                    return
            summary = result.get("summary", "")
            self.store.update_request(
                request_id,
                project_retrospective=result.get("project_retrospective") or {},
                lesson_usage=self._validated_lesson_usage(result.get("lesson_usage"), project_lessons),
            )
            acceptance_ledger = normalize_acceptance_ledger(result) if not analysis_task else []
            if acceptance_ledger and acceptance_context.get("items"):
                by_id = {str(item["id"]): item for item in acceptance_ledger}
                acceptance_ledger = [
                    {
                        **by_id.get(str(item["id"]), {
                            "status": "partial", "repositories": [], "files": [], "tests": [],
                            "evidence": ["本轮研发结果未映射该冻结验收项"],
                        }),
                        "id": item["id"], "criterion": item["criterion"],
                    }
                    for item in acceptance_context["items"]
                ]
                result["acceptance_ledger"] = acceptance_ledger
            if acceptance_ledger:
                self.store.update_request(request_id, acceptance_ledger=acceptance_ledger)
            if analysis_task:
                analysis_gate = evaluate_analysis_quality(project, result, history_context)
                self.store.update_request(
                    request_id,
                    result_summary=summary,
                    analysis_result=result,
                    codex_thread_id=codex_thread_id,
                    quality_gate_result=analysis_gate,
                )
                if analysis_gate["warnings"]:
                    self.store.add_event(
                        request_id,
                        "quality.analysis_warning",
                        "；".join(analysis_gate["warnings"]),
                        level="warning",
                        metadata=analysis_gate,
                    )
                if analysis_gate["blockers"] and result.get("decision") == "completed":
                    raise RuntimeError("问题分析质量门禁未通过：" + "；".join(analysis_gate["blockers"]))
                if result.get("changed_files"):
                    raise RuntimeError("问题分析任务报告了代码文件变更，已拒绝生成分析交付")
            supplement_requests = self._normalize_supplement_requests(result.get("supplement_requests"))
            if result.get("decision") == "needs_input" or supplement_requests:
                if not supplement_requests:
                    supplement_requests = [{
                        "id": "missing-critical-information",
                        "question": "请补充 DevCore 结论中指出的关键业务信息。",
                        "reason": summary or "当前缺少继续可靠研发所必需的信息。",
                        "suggested_answer": "请给出明确的数据来源、业务口径或权限规则。",
                        "required": True,
                    }]
                requested_at = utc_now()
                self.store.update_request(
                    request_id,
                    status=RunStatus.WAITING_INPUT.value,
                    current_step="clarify",
                    progress=50,
                    codex_thread_id=codex_thread_id,
                    result_summary=summary,
                    supplement_requests=supplement_requests,
                    supplement_requested_at=requested_at,
                    error_message="",
                )
                self.store.update_step(
                    request_id,
                    "develop",
                    "completed",
                    summary or ("问题分析需要补充关键信息" if analysis_task else "需求分析完成，需要补充关键信息"),
                )
                self.store.update_step(
                    request_id,
                    "clarify",
                    "running",
                    f"等待补充 {len(supplement_requests)} 项关键信息",
                )
                self.store.add_event(
                    request_id,
                    "development.input_required",
                    f"DevCore 需要补充 {len(supplement_requests)} 项关键信息后继续{'分析' if analysis_task else '研发'}",
                    level="warning",
                    metadata={"requests": supplement_requests},
                )
                self._send_status_email(request_id, action_required=True)
                return
            if analysis_task:
                self.store.update_step(request_id, "develop", "completed", summary or "问题分析完成")
                self.store.update_step(request_id, "clarify", "skipped", "本轮分析无需补充信息")
                self.store.add_event(
                    request_id,
                    "analysis.completed",
                    summary or "DevCore 问题分析完成",
                    metadata=result,
                )
                self._complete_analysis(request_id, result)
                return
            mode = DeliveryMode(detail["delivery_mode"])
            warnings, blockers = development_risks(result, legacy_review=mode.value in SICHUAN_APPROVAL_DELIVERY_MODES)
            requirement_text = "\n".join(
                str(work_item.get(field) or "")
                for field in ("title", "description")
            )
            quality_gate = evaluate_development_quality(
                project,
                repository_states,
                result,
                requirement_text=requirement_text,
            )
            self.store.update_request(
                request_id,
                acceptance_ledger=acceptance_ledger,
                quality_gate_result=quality_gate,
            )
            if quality_gate["warnings"]:
                warnings.extend(quality_gate["warnings"])
            if quality_gate["blockers"]:
                blockers.extend(quality_gate["blockers"])
            self.store.add_event(
                request_id,
                "quality.gates_completed",
                f"研发质量门禁：{quality_gate['status']}，检查 {len(quality_gate['checks'])} 项",
                level="warning" if quality_gate["status"] != "passed" else "info",
                metadata=quality_gate,
            )
            if warnings:
                self.store.add_event(request_id, "review.advisory", "研发风险提示：" + "；".join(warnings), level="warning")
            if blockers:
                if not any(critical_risk(value) for value in blockers):
                    raise RuntimeError("自动修复后仍有真实研发缺项，已保留工作现场（不要求管理员审批证据）：" + "；".join(blockers))
                risk_text = "；".join(blockers)
                self.store.update_request(
                    request_id,
                    status=RunStatus.WAITING_APPROVAL.value,
                    current_step="develop",
                    progress=48,
                    codex_thread_id=codex_thread_id,
                    result_summary=summary,
                    error_message="发现阻塞风险，需要人工确认：" + risk_text,
                )
                self.store.update_step(request_id, "develop", "failed", "发现阻塞风险，需要人工确认")
                self.store.add_event(request_id, "review.risk_found", risk_text, level="warning")
                self._send_status_email(request_id, action_required=True)
                return
            if result.get("decision") == "already_satisfied":
                if paths:
                    raise RuntimeError("需求声明已在目标分支实现，但工作区仍产生代码变更")
                self.store.update_request(
                    request_id,
                    result_summary=summary,
                    codex_thread_id=codex_thread_id,
                    progress=88,
                )
                self.store.update_step(request_id, "develop", "completed", summary or "已验证目标分支现有实现")
                self.store.update_step(request_id, "clarify", "skipped", "现有实现证据充分，无需补充")
                self._complete_existing_implementation(request_id, result)
                return
            if not project.get("simulation_mode") and not paths:
                raise RuntimeError("DevCore 执行完成，但没有产生代码变更")
            self.store.update_request(request_id, result_summary=summary, codex_thread_id=codex_thread_id, progress=55)
            self.store.update_step(request_id, "develop", "completed", summary or "代码修改完成")
            if not detail.get("supplement_answers"):
                self.store.update_step(request_id, "clarify", "skipped", "本轮研发无需补充信息")
            self.store.add_event(request_id, "development.completed", summary or "DevCore 自动研发完成", metadata=result)
            self._check_cancelled(request_id)

            if mode == DeliveryMode.LOCAL_PACKAGE and not project.get("simulation_mode") and any(
                java_code_checks.required_merge_builds(project, state) for state in changed_states
            ):
                raise RuntimeError("已配置 TFS 合并验证的仓库需要使用 PR 交付")
            self.store.update_request(request_id, status=RunStatus.SUBMITTING.value, current_step="submit", progress=62)
            if separate_starter_configs(self, request_id, project, repository_states, quality_gate):
                changed_states = [state for state in repository_states if state["changed_files"]]
                if not changed_states:
                    self.store.update_step(request_id, "submit", "skipped", "本次仅交付 Starter 配置，无需提交代码或创建 PR")
                    self.store.update_request(request_id, status=RunStatus.DELIVERING.value, current_step="deliver", progress=91)
                    self._complete_delivery(request_id)
                    return
            verification_command = str(project.get("verification_command") or project.get("build_command") or "").strip()
            verify_before_push = (mode != DeliveryMode.LOCAL_PACKAGE and not project.get("simulation_mode")
                                  and bool(verification_command))
            if mode.value in SICHUAN_APPROVAL_DELIVERY_MODES and not project.get("simulation_mode") and not verification_command:
                raise RuntimeError("四川自动审核交付必须配置构建/校验命令，校验通过后才允许服务账号批准")
            submit_message = "正在提交并推送代码"
            if verify_before_push:
                submit_message = "正在准备本地提交"
            elif mode == DeliveryMode.LOCAL_PACKAGE:
                submit_message = "本地交付策略已锁定：正在提交代码并同步至最新目标分支"
            self.store.update_step(request_id, "submit", "running", submit_message)
            if mode == DeliveryMode.LOCAL_PACKAGE:
                self.store.add_event(
                    request_id,
                    "delivery.policy_enforced",
                    "本地交付不按改动大小或接口影响跳过：必须先提交目标分支，再基于最新目标分支构建打包",
                )
            if project.get("simulation_mode"):
                commit_hash = "demo" + request_id.replace("-", "")[:8]
            else:
                for state in changed_states:
                    state_worktree = Path(state["worktree_path"])
                    scanned = {"java_report": state["java_code_check"]} if state.get("java_code_check") else {}
                    commit_hash = self._commit_and_push(
                        state_worktree, detail, work_item, project, state["branch"], base_commit=state["base_commit"],
                        push=not verify_before_push, **scanned,
                    )
                    state["commit_hash"] = commit_hash
                    if not verify_before_push:
                        state["status"] = "pushed"
                    self.store.update_request(request_id, repository_states=repository_states)

                if verify_before_push:
                    self.store.update_step(request_id, "submit", "running", "正在执行 PR 前构建和校验")
                    output = submission_verification.verify(self, detail, project, worktree, changed_states, verification_command)
                    fingerprints = {state["name"]: state["commit_hash"] for state in changed_states}
                    self.store.update_request(
                        request_id, repository_states=repository_states,
                        recovery_context={"kind": "submission", "state": "checkpoint", "verified_commits": fingerprints},
                    )
                    self.store.add_event(request_id, "verification.completed", "PR 前构建/校验通过",
                                         metadata={"output_tail": progress_text(output, 1000), "commits": fingerprints})
                    self.store.update_step(request_id, "submit", "running", "校验通过，正在推送已验证的提交")
                    for state in changed_states:
                        self._push_feature_commit(Path(state["worktree_path"]), request_id, state["branch"], state["commit_hash"])
                        state["status"] = "pushed"
                        self.store.update_request(request_id, repository_states=repository_states)

                for state in changed_states:
                    self.artifacts.collect_changed_assets(
                        request_id,
                        Path(state["worktree_path"]),
                        state["base_commit"],
                        project,
                        repository_name=state["name"],
                        declared_assets=quality_gate.get("delivery_assets") or [],
                        changed_paths=[item["path"] for item in quality_gate.get("delivery_assets") or []
                                       if item["repository"] == state["name"]],
                    )
                commits = [state["commit_hash"] for state in changed_states]
                if mode == DeliveryMode.LOCAL_PACKAGE:
                    commits = self._merge_local_package_to_base(
                        request_id,
                        project,
                        repository_states,
                        changed_states,
                    )
                commit_hash = commits[0]
                self.store.update_request(request_id, repository_states=repository_states)
            self.store.update_request(request_id, commit_hash=commit_hash)

            if mode == DeliveryMode.LOCAL_PACKAGE:
                target_branches = "、".join(
                    dict.fromkeys(str(state.get("base_branch") or "dev") for state in repository_states)
                ) if repository_states else project.get("base_branch", "dev")
                self.store.update_step(
                    request_id,
                    "submit",
                    "completed",
                    f"代码已提交至 {target_branches}，构建基线 {commit_hash[:12]}",
                )
                self._deliver_local_package(request_id, detail, project, worktree, work_item)
                return

            if project.get("simulation_mode"):
                pr = self._create_pr(request_id, detail, project, worktree, work_item, branch)
                pull_requests = [(None, pr)]
            else:
                pull_requests = []
                for state in changed_states:
                    pr = self._create_pr(
                        request_id,
                        detail,
                        project,
                        Path(state["worktree_path"]),
                        work_item,
                        state["branch"],
                        target_branch=state["base_branch"],
                        defer_auto_complete=bool(tfs_merge_checks.required_build_definitions(project, state)),
                    )
                    state.update({"pr_id": pr["id"], "pr_url": pr["url"], "status": "waiting_merge"})
                    self.store.update_request(request_id, repository_states=repository_states)
                    pull_requests.append((state, pr))
                self.store.update_request(request_id, repository_states=repository_states)
            primary_pr = pull_requests[0][1]
            self.store.update_request(request_id, pr_id=primary_pr["id"], pr_url=primary_pr["url"], progress=76)
            pr_numbers = "、".join(f"#{item[1]['id']}" for item in pull_requests)
            self.store.update_step(request_id, "submit", "completed", f"PR {pr_numbers} 已创建并关联需求")

            if mode.value in SICHUAN_APPROVAL_DELIVERY_MODES:
                if project.get("simulation_mode"):
                    self.store.add_event(request_id, "pr.approved", "演示模式：四川审核服务账号已批准 PR")
                else:
                    self._approve_sichuan_pull_requests(
                        request_id,
                        TfsClient(project["tfs_collection_url"], review_project=project.get("project_key", "")),
                        pull_requests,
                        project,
                    )
            else:
                if not (detail.get("joint_group_id") and self.store.remote):
                    self._send_status_email(request_id, action_required=True)
                    self.store.add_event(request_id, "mail.action_required", "已邮件通知项目经理安排产品部审核并合并 PR")

            self.store.update_request(
                request_id,
                status=RunStatus.WAITING_MERGE.value,
                current_step="deliver",
                progress=82,
                next_poll_at=(datetime.now(UTC) + timedelta(seconds=settings.poll_seconds)).isoformat(),
            )
            self.store.update_step(request_id, "deliver", "running", "本机执行器正在循环检测 PR 合并状态")
            self.store.add_event(request_id, "pr.waiting_merge", f"开始监控 PR {pr_numbers} 合并状态")
            if (
                mode == DeliveryMode.PRODUCT_MANUAL_REVIEW
                and detail.get("joint_group_id")
                and self.store.remote
            ):
                review_notice = self.store.notify_joint_review(request_id)
                if not review_notice.get("sent"):
                    self.store.add_event(
                        request_id,
                        "joint.review_email_deferred",
                        "等待同组产品审核项目全部创建 PR 后统一发送审核通知",
                    )
        except Cancelled:
            self._cancel(request_id)
        except TfsConnectionError as exc:
            # Only the read-only preflight may replay the whole workflow safely.
            if self.store.get_status(request_id) == RunStatus.VALIDATING.value:
                self.store.update_request(request_id, status=RunStatus.WAITING_RETRY.value, error_message=str(exc))
                self.store.add_event(request_id, "tfs.connection_retry", "TFS 读取暂时中断；保留原会话和工作区，稍后自动重试", level="warning")
                self._schedule_next_poll(request_id, backoff=True)
            else:
                self._fail(request_id, exc)
        except Exception as exc:
            self._fail(request_id, exc)

    def _run_with_recovery(self, *, request_id: str, repository_states: list[dict], **kwargs):
        """Let the same Codex thread repair ordinary gaps before escalating anything."""
        def checkpoint(**fields):
            retry_cloud(lambda: self.store.update_request(request_id, **fields), wait=self.stop_event.wait)

        def check():
            retry_cloud(lambda: self._check_cancelled(request_id), wait=self.stop_event.wait)

        audit = DatabaseWriteJournal(settings.data_dir / "runner" / "database-audit" / f"{request_id}.json")
        if audit.entries:
            kwargs["project"] = {**kwargs["project"], "development_instructions":
                str(kwargs["project"].get("development_instructions") or "")
                + "\n本任务先前数据库写入记录（仅 ID/用途/状态/指纹，请核对是否已保存业务 SQL，勿重复执行）：\n"
                + json.dumps(list(audit.entries.values()), ensure_ascii=False)}
        if kwargs.get("task_type") == TaskType.DEVELOPMENT.value and repository_states:
            def save_plan(plan: dict) -> None:
                check()
                saved = {**plan, "revision": revision}
                checkpoint(repository_plan=saved)
                kwargs["repository_plan"] = saved
                kwargs["on_event"]("workspace.plan_recorded", plan["summary"],
                                   metadata={"repositories": [entry["name"] for entry in plan["repositories"]]})
                retry_cloud(lambda: self.store.update_step(request_id, "develop", "running",
                                                           "DevCore 正在实现需求并验证变更"), wait=self.stop_event.wait)

            revision = kwargs["work_item"].get("revision")
            previous = kwargs.get("repository_plan") or {}
            if previous.get("status") != "planned" or previous.get("revision") != revision:
                kwargs["repository_plan"] = None
            kwargs["repository_names"] = [state["name"] for state in repository_states]
            kwargs["on_repository_plan"] = save_plan
        for attempt in range(3):
            check()
            run = CodexRunner().run(**kwargs, is_cancelled=lambda: self.store.get_status(request_id) == 'cancelled',
                                    on_database_write=audit.observe, retry_wait=self.stop_event.wait,
                                    on_thread_started=lambda thread_id: checkpoint(codex_thread_id=thread_id))
            check()
            checkpoint(codex_thread_id=run.thread_id, result_summary=str(run.result.get("summary") or ""))
            if kwargs.get("task_type") == "analysis":
                return run
            run.result["database_write_calls"] = list(audit.entries.values())
            from .services.repository_composition import unregistered_workspaces
            run.result["workspace_scope_errors"] = unregistered_workspaces(repository_states)
            reports = []
            for state in repository_states:
                state["changed_files"] = committable_changes(Path(state["worktree_path"]), state["base_commit"])
                state.pop("java_code_check", None)
                if report := java_code_checks.scan(kwargs["project"], state):
                    state["java_code_check"] = report
                    reports.append(report)
                    if report.get("status") != "skipped":
                        self.store.add_event(
                            request_id, "development.sonar_preflight", java_code_checks.report_message(report),
                            level="info" if report["status"] == "passed" else "warning",
                            metadata={"attempt": attempt + 1, "repository": state["name"], "status": report["status"],
                                      "rules": sonar_learning.rule_ids([i["rule"] for i in report.get("findings", [])]),
                                      "sonar": report.get("sonar", {}), "blocking_count": report.get("blocking_count")},
                        )
            run.result["java_code_checks"] = reports
            frozen = (kwargs.get("acceptance_context") or {}).get("items") or []
            if frozen:
                mapped = {str(item.get("id")): item for item in normalize_acceptance_ledger(run.result)}
                run.result["acceptance_ledger"] = [
                    {**mapped.get(str(item["id"]), {"status": "partial"}), "id": item["id"], "criterion": item["criterion"]}
                    for item in frozen
                ]
            _, blockers = development_risks(run.result)
            gate = evaluate_development_quality(kwargs["project"], repository_states, run.result)
            blockers.extend(gate["blockers"])
            if any(report["status"] == "unavailable" and report["mode"] == "enforce" for report in reports):
                return run  # An unavailable runner tool is not a code repair.
            if run.result.get("decision") == "needs_input":
                blockers.extend(str(item.get("question") or "") + " " + str(item.get("reason") or "") for item in run.result.get("supplement_requests") or [])
                if not blockers:
                    blockers.append("请自主查明本次需求缺少的信息")
            if not blockers or any(critical_risk(value) for value in blockers):
                return run
            if attempt == 2:
                raise RuntimeError("已在原会话自动补齐两轮，仍无法完成：" + "；".join(blockers)[:2000])
            self.store.add_event(request_id, "development.auto_recovery", f"正在自主补齐第 {attempt + 1}/2 轮，无需管理员确认：" + "；".join(blockers), level="warning")
            kwargs["resume_thread_id"] = run.thread_id
            kwargs["project"] = {**kwargs["project"], "development_instructions": str(kwargs["project"].get("development_instructions") or "") + "\n平台自动自检反馈（不是管理员补充）：请先按你的最佳建议修复以下缺项，继续当前工作区，不要索要普通技术确认，不得伪造通过：\n" + "\n".join(blockers)}
        raise AssertionError("unreachable")

    def poll_merge(self, request_id: str) -> None:
        detail = self.store.detail(request_id)
        if detail and detail["status"] == RunStatus.WAITING_ANALYSIS_SYNC.value:
            try:
                if not report_ready(detail):
                    raise RuntimeError("缺少已完成的分析结果或报告，不能重试同步")
                self._complete_analysis(request_id, detail["analysis_result"])
            except Cancelled:
                self._cancel(request_id)
            except Exception as exc:
                self._fail(request_id, exc)
            return
        if detail and detail["status"] == RunStatus.WAITING_RETRY.value:
            if (detail.get('recovery_context') or {}).get('kind')=='submission':
                try:
                    from .services.submission_recovery import resume
                    resume(self,request_id)
                except Cancelled:
                    self._cancel(request_id)
                except TfsConnectionError as exc:
                    self.store.update_request(request_id,status=RunStatus.WAITING_RETRY.value,error_message=str(exc))
                    self._schedule_next_poll(request_id,backoff=True)
                except Exception as exc:
                    self._fail(request_id,exc)
            else:
                self.run_request(request_id)
            return
        if detail and detail["status"] == RunStatus.WAITING_RELEASE.value:
            try:
                self._check_cancelled(request_id)
                self._complete_delivery(request_id)
            except Cancelled:
                self._cancel(request_id)
            except Exception as exc:
                self._fail(request_id, exc)
            return
        if not detail or detail["status"] != RunStatus.WAITING_MERGE.value:
            return
        project = detail["policy_snapshot"]
        try:
            if project.get("simulation_mode"):
                if not detail.get("merge_commit"):
                    self._schedule_next_poll(request_id)
                    return
                pr = {
                    "id": detail["pr_id"], "status": "completed", "title": detail["title"],
                    "repository": project.get("project_key", "demo-repo"),
                    "source_branch": detail.get("branch_name"), "target_branch": project.get("base_branch", "dev"),
                    "merge_commit": detail["merge_commit"], "closed_date": utc_now(),
                }
                if pr["status"] == "completed":
                    self._finish_merged_request(request_id, pr)
                else:
                    self._schedule_next_poll(request_id)
                return

            repository_states = [state for state in detail.get("repository_states", [])
                                 if state.get("pr_id") or state.get("delivery_only_configs")]
            if not repository_states:
                repository_states = [
                    {
                        "name": Path(project["repository_path"]).name,
                        "repository_path": project["repository_path"],
                        "pr_id": detail["pr_id"],
                        "pr_url": detail["pr_url"],
                    }
                ]
            tfs = TfsClient(project["tfs_collection_url"], review_project=project.get("project_key", ""))
            automatic_review = detail.get("delivery_mode") in SICHUAN_APPROVAL_DELIVERY_MODES
            completed: list[tuple[dict, dict]] = []
            pending: list[int] = []
            auto_complete_waiting: list[int] = []
            validation_notes: list[str] = []
            for state in repository_states:
                if not state.get("pr_id") and state.get("delivery_only_configs"):
                    continue
                pr = tfs.get_pull_request(state["repository_path"], int(state["pr_id"]))
                if pr["status"] == "abandoned":
                    raise RuntimeError(f"{state['name']} 的 PR #{state['pr_id']} 已被放弃，无法完成交付")
                pr_validation_recovery.reconcile_pushed_repair(
                    self, detail, repository_states, state, pr.get("source_commit"),
                )
                if pr["status"] == "completed" and pr.get("merge_commit"):
                    pr_validation_recovery.record_merged_repair(self, detail, state, pr)
                    if state.get("java_code_check") and not state.get("java_merge_check"):
                        pr_validation_recovery.record_java_merge_checks(self, detail, state, pr, tfs)
                    state["status"] = "completed"
                    state["merge_commit"] = pr["merge_commit"]
                    completed.append((state, pr))
                else:
                    state["status"] = "waiting_merge"
                    pr_id = int(state["pr_id"])
                    auto_complete_enabled = bool(pr.get("auto_complete_enabled"))
                    state["auto_complete_enabled"] = auto_complete_enabled
                    state["merge_status"] = pr.get("merge_status") or ""
                    pending.append(pr_id)
                    if pr["status"] == "completed":
                        validation_notes.append(f"PR #{pr_id} 已完成，正在等待 TFS 返回合并提交")
                    else:
                        note = pr_validation_recovery.maintain(
                            self, detail, repository_states, state, pr, tfs, automatic_review=automatic_review,
                        )
                        if note:
                            validation_notes.append(note)
                        elif automatic_review and not auto_complete_enabled:
                            validation_notes.append(f"PR #{pr_id} 正在等待自动审核和自动完成")
                        elif auto_complete_enabled:
                            auto_complete_waiting.append(pr_id)
            if pending:
                self.store.update_request(request_id, repository_states=repository_states)
                if (automatic_review and project.get("project_key") == TIANFU_REVIEW_PROJECT
                        and any(state.get("status") == "waiting_merge"
                                and (state.get("pr_validation") or {}).get("review_permission_error")
                                for state in repository_states)):
                    self.store.queue_tianfu_review_notice(request_id)
                if auto_complete_waiting:
                    waiting_numbers = "、".join(f"#{pr_id}" for pr_id in auto_complete_waiting)
                    validation_notes.append(
                        f"PR {waiting_numbers} 已启用自动完成，正在等待代码扫描与合并策略通过",
                    )
                    if any(
                        int(state.get("pr_id") or 0) in auto_complete_waiting
                        and not state.get("auto_complete_waiting_notified_at")
                        for state in repository_states
                    ):
                        notified_at = utc_now()
                        for state in repository_states:
                            if int(state.get("pr_id") or 0) in auto_complete_waiting:
                                state["auto_complete_waiting_notified_at"] = notified_at
                        self.store.update_request(request_id, repository_states=repository_states)
                        self.store.add_event(
                            request_id,
                            "pr.auto_complete_waiting",
                            f"PR {waiting_numbers} 已设置自动完成，通过所需检查后自动合并",
                            metadata={"pending_pr_ids": auto_complete_waiting},
                        )
                progress = "。".join(validation_notes) if validation_notes else (
                    f"仍有 {len(pending)} 个 PR 尚未合并：" + "、".join(f"#{pr_id}" for pr_id in pending)
                )
                self.store.update_step(request_id, "deliver", "running", progress)
                previous = next((step.get("message") for step in detail.get("steps") or []
                                 if step.get("step_code") == "deliver"), "")
                if progress != previous:
                    self.store.add_event(request_id, "pr.polled", progress)
                self._schedule_next_poll(request_id)
            else:
                self._finish_merged_repositories(request_id, repository_states, completed)
        except Exception as exc:
            if self.store.get_status(request_id) != RunStatus.WAITING_MERGE.value:
                self._fail(request_id, exc)
            else:
                self.store.add_event(request_id, "pr.poll_failed", str(exc), level="warning")
                self._schedule_next_poll(request_id, backoff=True)

    def _validate(self, detail: dict, project: dict) -> dict:
        if not project.get("enabled"):
            raise RuntimeError("项目已停用，不允许发起自动研发")
        if project.get("simulation_mode"):
            return {
                "id": detail["work_item_id"], "revision": 1,
                "title": f"演示需求 #{detail['work_item_id']} · 全自主业务能力优化",
                "state": "已评审", "work_item_type": "用户情景",
                "area_path": project.get("tfs_area_path", ""),
                "description": "演示模式需求说明，用于验证三种交付流程。",
                "acceptance_criteria": "功能完成；交付物可下载；邮件信息完整。",
            }
        item = TfsClient(project["tfs_collection_url"]).get_work_item(detail["work_item_id"])
        allowed_types = project.get("allowed_work_item_types") or ["用户情景"]
        allowed_states = list(project.get("allowed_states") or ["已评审"])
        restart_source = (detail.get('repair_context') or {}).get('_restart_source_id')
        if restart_source:
            source = self.store.detail(restart_source)
            if (not source or source.get('status') != 'cancelled'
                    or source.get('project_id') != detail.get('project_id')
                    or source.get('work_item_id') != detail.get('work_item_id')
                    or not any(c.get('action') == 'restart' and c.get('result', {}).get('new_request_id') == detail['id'] for c in source.get('controls', []))):
                raise RuntimeError('重新开始的来源任务无法核验')
            allowed_states.extend(['已解决', '已关闭'])
        if detail.get("parent_request_id"):
            parent = self.store.detail(detail["parent_request_id"])
            if not parent or parent.get("status") != RunStatus.DELIVERED.value or (
                parent.get("project_id") != detail.get("project_id")
                or parent.get("work_item_id") != detail.get("work_item_id")
                or not (detail.get("failed_item_ids") or (
                    detail.get("repair_context", {}).get("unspecified_scope")
                    and detail.get("repair_context", {}).get("feedback_id")
                ))
            ):
                raise RuntimeError("关联返修缺少同项目已交付原任务或明确未通过验收项")
            # Delivery has already resolved the original story. Rework must not require
            # an unrelated user to manually reopen it, nor relax ordinary intake rules.
            allowed_states.extend(["已解决", "已关闭"])
        if item["work_item_type"] not in allowed_types:
            raise RuntimeError(
                f"TFS #{item['id']} 类型为 {item['work_item_type']}，项目仅允许：{'、'.join(allowed_types)}"
            )
        if item["state"] not in allowed_states:
            raise RuntimeError(
                f"TFS #{item['id']} 状态为 {item['state']}，项目仅允许：{'、'.join(allowed_states)}"
            )
        configured_area = project.get("tfs_area_path", "")
        if configured_area and not item["area_path"].startswith(configured_area):
            raise RuntimeError(f"需求区域 {item['area_path']} 不在项目准入范围 {configured_area} 内")
        title_keywords = [str(value).strip() for value in project.get("routing_title_keywords", []) if str(value).strip()]
        requirement_text = " ".join(
            (
                str(item.get("title") or ""),
                self._plain_text(item.get("description", "")),
                self._plain_text(item.get("acceptance_criteria", "")),
            )
        ).casefold()
        normalized_requirement = re.sub(r"\s+", "", requirement_text)
        if title_keywords and not any(re.sub(r"\s+", "", keyword.casefold()) in normalized_requirement for keyword in title_keywords):
            raise RuntimeError(
                f"需求内容未命中项目“{project.get('name', project.get('project_key', ''))}”"
                f"的识别关键字：{'、'.join(title_keywords)}"
            )
        if not item.get("description"):
            raise RuntimeError("需求描述为空，无法自动研发")
        catalog = load_project_presets()
        if any(entry.get("project_key") == project.get("project_key") for entry in catalog):
            matched, _, _ = resolve_projects_for_work_item(item["id"], catalog, work_item=item)
            if project.get("project_key") not in {entry["project_key"] for entry in matched}:
                raise RuntimeError("任务项目快照与最新需求识别不一致，请重新发起；未创建工作区或修改代码")
        return item

    @staticmethod
    def _validated_lesson_usage(value: object, lessons: list[dict]) -> list[dict]:
        supplied = {str(item.get("id")) for item in lessons}
        result = []
        seen = set()
        for entry in value if isinstance(value, list) else []:
            if not isinstance(entry, dict):
                continue
            key = str(entry.get("experience_id") or "")
            if key not in supplied or key in seen or entry.get("decision") not in {"adopted", "not_applicable", "conflict"}:
                continue
            seen.add(key)
            result.append({
                "experience_id": key, "decision": entry["decision"],
                "reason": str(entry.get("reason") or "")[:2000],
                "evidence": str(entry.get("evidence") or "")[:2000],
            })
        return result

    @staticmethod
    def _configured_repository_paths(project: dict) -> list[Path]:
        configured = project.get("repository_paths") or [project.get("repository_path", "")]
        repositories: list[Path] = []
        seen: set[str] = set()
        for value in configured:
            if not str(value).strip():
                continue
            repo = Path(value).resolve()
            key = str(repo).casefold()
            if key in seen:
                continue
            seen.add(key)
            if not repo.is_dir() or not (repo / ".git").exists():
                raise RuntimeError(f"项目仓库路径无效：{repo}")
            repositories.append(repo)
        if not repositories:
            raise RuntimeError("项目未配置可用的 Git 仓库")
        expected = project.get("repository_expectations") or {}
        by_name = {repo.name: repo for repo in repositories}
        for name, remote_name in expected.items():
            if name not in by_name:
                raise RuntimeError(f"项目缺少必需仓库 {name}，未开始研发")
            from urllib.parse import unquote
            remote = git(by_name[name], "remote", "get-url", "origin").strip().rstrip("/")
            actual = unquote(remote.rsplit("/", 1)[-1]).removesuffix(".git")
            if actual.casefold() != remote_name.casefold():
                raise RuntimeError(f"{name} 的 origin 仓库不符合项目约定，应为 {remote_name}；未开始研发")
        names = [repo.name.casefold() for repo in repositories]
        if len(names) != len(set(names)):
            raise RuntimeError("多仓项目存在同名仓库目录，无法创建隔离工作区")
        from .services.companion_repositories import validate_configuration
        validate_configuration(project, repositories)
        return repositories

    @staticmethod
    def _repository_base_branch(project: dict, repository: Path) -> str:
        default_branch = str(project.get("base_branch") or "dev").strip() or "dev"
        overrides = project.get("repository_base_branches") or {}
        if not isinstance(overrides, dict):
            raise RuntimeError("项目 repository_base_branches 必须是仓库名到分支名的映射")
        candidates = {repository.name.casefold(), str(repository).casefold()}
        for key, value in overrides.items():
            if str(key).strip().casefold() not in candidates:
                continue
            branch = str(value).strip()
            if not branch:
                raise RuntimeError(f"仓库 {repository.name} 的基础分支配置为空")
            return branch
        return default_branch

    @staticmethod
    def _workspace_prepared_message(
        project: dict,
        repository_states: list[dict],
        branch: str,
        repository_count: int,
    ) -> str:
        if not repository_states:
            return (
                f"已从最新 origin/{project.get('base_branch', 'dev')} 创建分支 {branch}，"
                f"隔离仓库 {repository_count} 个"
            )
        branches = list(dict.fromkeys(str(state.get("base_branch") or "dev") for state in repository_states))
        source = "、".join(f"origin/{item}" for item in branches)
        return f"已按 {source} 创建分支 {branch}，隔离仓库 {repository_count} 个"

    def _prepare_worktrees(
        self,
        request_id: str,
        work_item: dict,
        project: dict,
    ) -> tuple[Path, list[dict], str]:
        repositories = self._configured_repository_paths(project)
        fetch_env = git_authenticated_env(settings.tfs_pat) if settings.tfs_pat else sanitized_process_env()
        base_branch_name = f"feature/{work_item['id']}-{settings.tfs_user_alias}"
        from .services.companion_repositories import feature_branch
        base_branch_name = feature_branch(project, base_branch_name)
        workspace_root = settings.worktree_dir / request_id
        states: list[dict] = []
        attempted: list[tuple[Path, Path]] = []
        # 同一仓库的 fetch/worktree 元数据共用 Git 锁；只串行化准备阶段，Codex 与构建仍可并行。
        with self._workspace_lock:
            current_action = "准备 Git 隔离工作区"
            branch = base_branch_name
            try:
                for repo in repositories:
                    base_branch = self._repository_base_branch(project, repo)
                    current_action = f"启用仓库长路径支持（{repo.name}）"
                    subprocess.run(
                        ["git", "-C", str(repo), "config", "core.longpaths", "true"],
                        check=True,
                        capture_output=True,
                        text=True,
                        env=sanitized_process_env(),
                    )
                    current_action = f"更新基础分支（{repo.name}）"
                    # A single-branch clone may only track dev. Fetching dev-limit
                    # by name alone updates FETCH_HEAD but leaves origin/dev-limit stale.
                    refspec = (f"refs/heads/{base_branch}:refs/remotes/origin/{base_branch}"
                               if tianfu_starter(project, repo.name) else base_branch)
                    subprocess.run(
                        ["git", "-C", str(repo), "fetch", "origin", refspec],
                        check=True,
                        capture_output=True,
                        text=True,
                        env=fetch_env,
                    )
                from .services.repository_composition import validate_starter_composition
                validate_starter_composition(project, repositories)
                branch_exists = any(
                    subprocess.run(
                        ["git", "-C", str(repo), "show-ref", "--verify", "--quiet", f"refs/heads/{base_branch_name}"],
                        env=sanitized_process_env(),
                    ).returncode == 0
                    for repo in repositories
                )
                if branch_exists:
                    suffix = datetime.now().strftime("%Y%m%d-%H%M%S")
                    branch = f"{branch}-{suffix}"
                workspace_root.mkdir(parents=True, exist_ok=True)
                for repo in repositories:
                    base_branch = self._repository_base_branch(project, repo)
                    base_commit = git(repo, "rev-parse", f"origin/{base_branch}")
                    worktree = workspace_root / repo.name
                    if worktree.exists():
                        raise RuntimeError(f"任务工作区已存在，需要人工确认后重试：{worktree}")
                    current_action = f"创建隔离工作区（{repo.name}）"
                    attempted.append((repo, worktree))
                    subprocess.run(
                        ["git", "-C", str(repo), "worktree", "add", "-b", branch, str(worktree), f"origin/{base_branch}"],
                        check=True,
                        capture_output=True,
                        text=True,
                        env=sanitized_process_env(),
                    )
                    states.append(
                        {
                            "name": repo.name,
                            "repository_short_name": repository_short_name(repo.name),
                            "repository_path": str(repo),
                            "worktree_path": str(worktree),
                            "base_branch": base_branch,
                            "base_commit": base_commit,
                            "branch": branch,
                            "changed_files": [],
                            "status": "prepared",
                        }
                    )
            except subprocess.CalledProcessError as exc:
                self._rollback_worktrees(attempted, workspace_root, branch)
                output = exc.stderr or exc.stdout or ""
                lines = [line.strip() for line in str(output).replace("\r", "\n").splitlines() if line.strip()]
                detail = "\n".join(lines[-8:]) or str(exc)
                raise RuntimeError(f"{current_action}失败：{detail}") from exc
            except Exception:
                self._rollback_worktrees(attempted, workspace_root, branch)
                raise
        codex_workspace = states[0]["worktree_path"] if len(states) == 1 else str(workspace_root)
        self.store.add_event(
            request_id,
            "workspace.prepared",
            f"已准备 {len(states)} 个隔离仓库：{'、'.join(state['name'] for state in states)}",
            metadata={"repositories": states},
        )
        return Path(codex_workspace), states, branch

    @staticmethod
    def _resumable_worktrees(detail: dict) -> bool:
        states = detail.get("repository_states") or []
        return bool(states) and all(
            isinstance(state, dict)
            and state.get("worktree_path")
            and Path(state["worktree_path"]).is_dir()
            for state in states
        )

    @staticmethod
    def _normalize_supplement_requests(value: object) -> list[dict]:
        if not isinstance(value, list):
            return []
        normalized: list[dict] = []
        seen: set[str] = set()
        for index, item in enumerate(value, 1):
            if not isinstance(item, dict):
                continue
            question = str(item.get("question") or "").strip()
            if not question:
                continue
            request_id = re.sub(r"[^a-zA-Z0-9_.-]+", "-", str(item.get("id") or f"item-{index}")).strip("-")
            request_id = request_id or f"item-{index}"
            if request_id in seen:
                request_id = f"{request_id}-{index}"
            seen.add(request_id)
            normalized.append(
                {
                    "id": request_id[:80],
                    "question": question[:1000],
                    "reason": str(item.get("reason") or "").strip()[:1500],
                    "suggested_answer": str(item.get("suggested_answer") or "").strip()[:1000],
                    "required": bool(item.get("required", True)),
                }
            )
        return normalized

    @staticmethod
    def _rollback_worktrees(attempted: list[tuple[Path, Path]], workspace_root: Path, branch: str) -> None:
        """Rollback only the worktrees and branches created by the current preparation attempt."""
        clean_env = sanitized_process_env()
        for repo, worktree in reversed(attempted):
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree)],
                capture_output=True,
                text=True,
                env=clean_env,
            )
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "prune"],
                capture_output=True,
                text=True,
                env=clean_env,
            )
            if subprocess.run(
                ["git", "-C", str(repo), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                capture_output=True,
                env=clean_env,
            ).returncode == 0:
                subprocess.run(
                    ["git", "-C", str(repo), "branch", "-D", branch],
                    capture_output=True,
                    text=True,
                    env=clean_env,
                )
            if worktree.exists():
                shutil.rmtree(worktree, ignore_errors=True)
        try:
            workspace_root.rmdir()
        except OSError:
            # 只移除本次创建后已为空的任务根目录，绝不清理预先存在的未知内容。
            pass

    def _commit_and_push(
        self, worktree: Path, detail: dict, work_item: dict, project: dict, branch: str, *,
        base_commit: str | None = None, java_report: dict | None = None, push: bool = True,
    ) -> str:
        self._check_cancelled(detail['id'])
        title = re.sub(r"[\r\n]+", " ", work_item["title"]).strip()[:72]
        area = work_item.get("area_path", "").split("\\")[-1] or project.get("name", "项目")
        subject = f"feat(#{work_item['id']}):{area}-{title}"
        git(worktree, "config", "user.name", os.getenv("AUTODEV_GIT_NAME", "AutoDev Codex"))
        git(worktree, "config", "user.email", os.getenv("AUTODEV_GIT_EMAIL", "autodev@localhost"))
        if base_commit:
            assert_delivery_history(worktree, base_commit, project=project)
        included, excluded = stage_delivery_changes(worktree, project=project)
        if java_report:
            java_code_checks.verify_staged(java_report, {
                "worktree_path": str(worktree), "base_commit": base_commit,
            })
        if excluded:
            self.store.add_event(detail["id"], "git.validation_excluded", "本地验证文件不进入代码提交：" + "、".join(excluded[:20]), metadata={"paths": excluded, "preserved_locally": True})
        if not included:
            raise RuntimeError("排除测试 Python 脚本和 docs JSON 后，没有可提交的业务代码变更；本地验证材料已保留")
        result = subprocess.run(
            ["git", "-C", str(worktree), "diff", "--cached", "--quiet"],
            env=sanitized_process_env(),
        )
        if result.returncode == 0:
            raise RuntimeError("没有可提交的代码变更")
        git(worktree, "commit", "--no-verify", "-m", subject)
        commit_hash = git(worktree, "rev-parse", "HEAD")
        if push:
            self._push_feature_commit(worktree, detail["id"], branch, commit_hash, subject=subject)
        return commit_hash

    def _push_feature_commit(self, worktree: Path, request_id: str, branch: str, commit_hash: str, *,
                             subject: str | None = None) -> None:
        if git(worktree, "branch", "--show-current") != branch or git(worktree, "rev-parse", "HEAD") != commit_hash:
            raise RuntimeError("待推送的任务分支或提交已变化")
        if subject is None:
            subject = git(worktree, "log", "-1", "--format=%s", commit_hash)
        push_env = git_authenticated_env(settings.tfs_pat) if settings.tfs_pat else sanitized_process_env()
        self._check_cancelled(request_id)
        ref = f"refs/heads/{branch}"
        git(worktree, "push", "--no-verify", "origin", f"{commit_hash}:{ref}", env=push_env)
        git(worktree, "config", f"branch.{branch}.remote", "origin")
        git(worktree, "config", f"branch.{branch}.merge", ref)
        self.store.add_event(request_id, "git.pushed", subject, metadata={"branch": branch, "commit": commit_hash})

    def _merge_local_package_to_base(
        self,
        request_id: str,
        project: dict,
        repository_states: list[dict],
        changed_states: list[dict],
    ) -> list[str]:
        """将本地打包任务的提交快进到最新目标分支，并返回最终构建提交。"""
        changed_names = {str(state["name"]) for state in changed_states}
        git_env = git_authenticated_env(settings.tfs_pat) if settings.tfs_pat else sanitized_process_env()
        final_commits: list[str] = []

        for state in repository_states:
            worktree = Path(state["worktree_path"])
            repository_name = str(state["name"])
            target_branch = str(state.get("base_branch") or project.get("base_branch") or "dev")
            feature_branch = str(state["branch"])
            changed = repository_name in changed_names

            def record_commits(commits):
                state['delivered_commits'] = commits
                self.store.update_request(request_id, repository_states=repository_states)

            stash = preserve_validation_before_sync(worktree)
            if stash:
                state["local_validation_stash"] = stash
                self.store.add_event(request_id, "git.validation_preserved", f"{repository_name} 的本地验证材料已保存至 Git stash，不随目标分支推送", metadata={"repository": repository_name, "stash": stash})

            final_commit = self._sync_local_package_repository(
                worktree,
                repository_name=repository_name,
                feature_branch=feature_branch,
                target_branch=target_branch,
                changed=changed,
                git_env=git_env,
                cancel_check=lambda: self._check_cancelled(request_id),
                on_delivery_commits=record_commits,
            )
            state["commit_hash"] = final_commit
            state["base_branch_commit"] = final_commit
            state["status"] = "base_pushed" if changed else "base_synced"
            if changed:
                final_commits.append(final_commit)
                self.store.add_event(
                    request_id,
                    "git.base_pushed",
                    f"{repository_name} 已提交至 {target_branch}，将基于该分支最新代码构建",
                    metadata={
                        "repository": repository_name,
                        "feature_branch": feature_branch,
                        "target_branch": target_branch,
                        "commit": final_commit,
                    },
                )
            else:
                self.store.add_event(
                    request_id,
                    "git.base_synced",
                    f"{repository_name} 无本次改动，构建工作区已同步至最新 {target_branch}",
                    metadata={
                        "repository": repository_name,
                        "target_branch": target_branch,
                        "commit": final_commit,
                    },
                )

        if not final_commits:
            raise RuntimeError("本地打包任务没有可提交到目标分支的代码变更")
        return final_commits

    @staticmethod
    def _sync_local_package_repository(
        worktree: Path,
        *,
        repository_name: str,
        feature_branch: str,
        target_branch: str,
        changed: bool,
        git_env: dict[str, str],
        cancel_check=None,
        on_delivery_commits=None,
    ) -> str:
        remote_target = f"origin/{target_branch}"
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            if cancel_check:
                cancel_check()
            git(worktree, "fetch", "origin", target_branch, env=git_env)
            if changed:
                rebase = subprocess.run(
                    ["git", "-C", str(worktree), "rebase", remote_target],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=git_env,
                    check=False,
                )
                if rebase.returncode:
                    subprocess.run(
                        ["git", "-C", str(worktree), "rebase", "--abort"],
                        capture_output=True,
                        text=True,
                        env=git_env,
                        check=False,
                    )
                    output = (rebase.stderr or rebase.stdout or "").strip()
                    raise RuntimeError(
                        f"{repository_name} 无法合入最新 {target_branch}，请解决代码冲突后重新发起：{output[-1200:]}"
                    )

                # 功能分支此前已推送；rebase 可能改变提交号，只允许覆盖本任务自己的远端功能分支。
                if cancel_check:
                    cancel_check()
                delivery_commits = git(worktree, 'rev-list', '--reverse', f'{remote_target}..HEAD').splitlines()
                if delivery_commits and on_delivery_commits:
                    on_delivery_commits(delivery_commits)
                git(worktree, "push", "--no-verify", "--force-with-lease", "origin", feature_branch, env=git_env)
                if cancel_check:
                    cancel_check()
                push = subprocess.run(
                    ["git", "-C", str(worktree), "push", "--no-verify", "origin", f"HEAD:refs/heads/{target_branch}"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=git_env,
                    check=False,
                )
                if push.returncode:
                    output = (push.stderr or push.stdout or "").strip()
                    concurrent_update = any(
                        marker in output.casefold()
                        for marker in ("non-fast-forward", "fetch first")
                    )
                    if concurrent_update and attempt < max_attempts:
                        continue
                    raise RuntimeError(
                        f"{repository_name} 提交至 {target_branch} 失败；未执行打包：{output[-1600:]}"
                    )
            else:
                git(worktree, "merge", "--ff-only", remote_target, env=git_env)

            git(worktree, "fetch", "origin", target_branch, env=git_env)
            local_commit = git(worktree, "rev-parse", "HEAD", env=git_env)
            remote_commit = git(worktree, "rev-parse", remote_target, env=git_env)
            if local_commit == remote_commit:
                return local_commit
            if not changed:
                git(worktree, "merge", "--ff-only", remote_target, env=git_env)
                return git(worktree, "rev-parse", "HEAD", env=git_env)
            if attempt == max_attempts:
                raise RuntimeError(
                    f"{repository_name} 的 {target_branch} 在提交后再次更新，无法确认构建基线；未执行打包"
                )

        raise RuntimeError(f"{repository_name} 无法同步最新 {target_branch}；未执行打包")

    def _create_pr(
        self,
        request_id: str,
        detail: dict,
        project: dict,
        worktree: Path | None,
        work_item: dict,
        branch: str,
        *,
        target_branch: str | None = None,
        defer_auto_complete: bool = False,
    ) -> dict:
        self._check_cancelled(request_id)
        if project.get("simulation_mode"):
            pr_id = 8000 + int(work_item["id"]) % 1000
            url = f"{project['tfs_collection_url']}/{project['tfs_project']}/_git/demo/pullrequest/{pr_id}"
            return {"id": pr_id, "url": url}
        title = f"feat(#{work_item['id']}):{work_item['title'][:80]}"
        description = f"自动研发任务：{request_id}\n需求：#{work_item['id']}\n\n{detail.get('result_summary','')}"
        result = TfsClient(project["tfs_collection_url"]).create_pull_request(
            str(worktree), branch, target_branch or project.get("base_branch", "dev"), title, work_item["id"], description,
            auto_complete=not defer_auto_complete and detail.get("delivery_mode") not in SICHUAN_APPROVAL_DELIVERY_MODES,
        )
        return {"id": int(result["PullRequestId"]), "url": result["WebUrl"], "status": result.get("Status")}

    def _approve_sichuan_pull_requests(
        self, request_id: str, tfs: TfsClient, pull_requests: list[tuple[dict, dict]], project: dict,
    ) -> None:
        if project.get("project_key") == TIANFU_REVIEW_PROJECT:
            self.store.add_event(request_id, "pr.auto_review_queued", "天府断面已进入逐 PR 自动审核")
            return
        chongqing = project.get("project_key") == CHONGQING_REVIEW_PROJECT
        reviewer = settings.tfs_chongqing_reviewer_name if chongqing else project.get("reviewer_name") or settings.tfs_reviewer_name
        for state, pr in pull_requests:
            self._check_cancelled(request_id)
            pr_id = pr["id"]
            metadata = {"pr_id": pr_id, "repository": state["name"]}
            if pr.get("status") != "completed" and tfs_merge_checks.required_build_definitions(project, state):
                self.store.add_event(request_id, "pr.merge_checks_waiting",
                                     f"PR #{pr_id} 等待合并预览的正式构建扫描回执", metadata=metadata)
                continue
            expected = {"expected_source": state.get("commit_hash")} if chongqing else {}
            if pr.get("status") != "completed" and tfs.approve_pull_request(state["repository_path"], pr_id, **expected):
                role = "重庆市调审核人" if chongqing else "四川审核人"
                self.store.add_event(request_id, "pr.approved", f"{role} {reviewer} 已批准 PR #{pr_id}", metadata=metadata)
            else:
                self.store.add_event(
                    request_id, "pr.already_merged", f"PR #{pr_id} 已合并，本次未写入自动审核投票",
                    level="warning", metadata=metadata,
                )

    def _deliver_local_package(self, request_id: str, detail: dict, project: dict, worktree: Path | None, work_item: dict) -> None:
        self._check_cancelled(request_id)
        self.store.update_request(request_id, status=RunStatus.BUILDING.value, current_step="deliver", progress=74)
        self.store.update_step(request_id, "deliver", "running", "代码已提交目标分支；正在基于最新目标分支强制构建并归集交付物")
        self.store.add_event(request_id, "build.started", "本地构建已开始")
        if project.get("simulation_mode"):
            self._create_demo_artifacts(request_id, include_package=True)
            self.store.add_event(request_id, "build.completed", "演示构建已完成")
        else:
            build_command = project.get("build_command", "").strip()
            if not build_command:
                raise RuntimeError("本地打包交付方式必须配置 build_command")
            latest = self.store.detail(request_id)
            states = latest.get('repository_states') or []
            for state in states:
                self._verify_build_baseline(Path(state['worktree_path']), state)
            build_env = self._build_environment(latest, states)
            primary = next((s for s in states if Path(s['worktree_path']) == worktree), states[0] if states else {})
            build_env.update(AUTODEV_BUILD_COMMIT=str(primary.get('base_branch_commit') or ''),
                             AUTODEV_DELIVERY_BASE_COMMIT=str(primary.get('base_commit') or ''),
                             AUTODEV_CHANGED_FILES=json.dumps(primary.get('changed_files') or [], ensure_ascii=False),
                             AUTODEV_TARGET_BRANCH=str(primary.get('base_branch') or project.get('base_branch') or 'dev'))
            output = run_command(
                build_command, worktree, env_overrides=build_env,
                cancel_check=lambda: self._check_cancelled(request_id),
                on_output=self.progress_output(request_id, "build.output"),
            )
            self.store.add_event(request_id, "build.completed", "本地构建命令执行成功", metadata={"output_tail": output[-1000:]})
            self.artifacts.collect_packages(
                request_id,
                worktree,
                project.get("package_patterns", []),
                artifact_policy=project.get("artifact_policy") or {},
            )
        self._complete_delivery(request_id)

    def resume_local_delivery(self, request_id: str) -> None:
        """Maintenance recovery from a frozen pushed commit, with no new model turn."""
        detail = self.store.detail(request_id)
        if not detail or detail.get('status') != 'failed' or detail.get('current_step') != 'deliver':
            raise RuntimeError('只有交付阶段失败的任务可以从已提交代码恢复')
        if detail.get('task_type') == 'analysis' or detail.get('delivery_mode') != 'local_package' or detail.get('joint_group_id'):
            raise RuntimeError('当前恢复入口仅支持独立的本地打包研发任务')
        if any(c.get('status') in {'pending', 'running', 'waiting_merge'} for c in detail.get('controls', [])):
            raise RuntimeError('任务有未完成的控制操作，不能恢复打包')
        states = detail.get('repository_states') or []
        if not states or any(s.get('status') != 'base_pushed' or not s.get('base_branch_commit') for s in states):
            raise RuntimeError('没有可核对的已推送构建基线，拒绝恢复打包')
        for state in states:
            self._verify_build_baseline(Path(state['worktree_path']), state)
        self._check_cancelled(request_id)
        self.store.update_request(request_id, error_message='', completed_at=None, email_sent_at=None)
        self.store.add_event(request_id, 'delivery.resumed', '复用已提交代码恢复交付，不重新研发、不再次提交代码',
                             metadata={'build_commits': [s['base_branch_commit'] for s in states]})
        try:
            self._deliver_local_package(request_id, detail, detail['policy_snapshot'], Path(states[0]['worktree_path']),
                                        {'id': detail['work_item_id']})
        except Cancelled:
            self._cancel(request_id)
        except Exception as exc:
            self._fail(request_id, exc)
            raise

    @staticmethod
    def _build_environment(detail: dict, repository_states: list[dict]) -> dict[str, str]:
        changed_names = [
            str(state.get("name") or "").strip()
            for state in repository_states
            if str(state.get("name") or "").strip() and state.get("changed_files")
        ]
        return {
            "AUTODEV_CHANGED_REPOSITORIES": json.dumps(changed_names, ensure_ascii=False),
            "AUTODEV_REPOSITORY_BRANCHES": json.dumps({state["name"]: state.get("base_branch", "dev") for state in repository_states}, ensure_ascii=False),
            "AUTODEV_REPOSITORY_PROFILES": json.dumps({spec["name"]: spec.get("maven_profile", "") for spec in
                (detail.get("policy_snapshot", {}).get("quality_profile") or {}).get("companion_repositories", [])}, ensure_ascii=False),
            "AUTODEV_WORK_ITEM_ID": str(detail.get("work_item_id") or ""),
            "AUTODEV_REQUEST_ID": str(detail.get("id") or ""),
            "AUTODEV_APP_FRONTEND_SOURCE": next((str(state.get("repository_path") or "") for state in repository_states
                                                  if state.get("name") == "dcsd-app-ui"), ""),
        }

    def _deliver_reviewed_local_package(self, request_id: str, repository_states: list[dict]) -> None:
        """Build only repositories changed by a PR, from their merged target-branch commits."""
        detail = self.store.detail(request_id)
        project = detail["policy_snapshot"]
        changed_states = [state for state in repository_states if state.get("changed_files")]
        if not changed_states:
            raise RuntimeError("审核合并完成，但没有识别到需要打包的前端或后端仓库")
        git_env = git_authenticated_env(settings.tfs_pat) if settings.tfs_pat else sanitized_process_env()
        for state in changed_states:
            worktree = Path(state["worktree_path"])
            target_branch = str(state.get("base_branch") or project.get("base_branch") or "dev")
            remote_target = f"origin/{target_branch}"
            git(worktree, "fetch", "origin", target_branch, env=git_env)
            merged_commit = str(state.get("merge_commit") or state.get("commit_hash") or "").strip()
            if merged_commit:
                contains_merge = subprocess.run(
                    ["git", "-C", str(worktree), "merge-base", "--is-ancestor", merged_commit, remote_target],
                    capture_output=True,
                    text=True,
                    env=git_env,
                    check=False,
                )
                if contains_merge.returncode:
                    raise RuntimeError(
                        f"{state['name']} 的 PR 合并提交尚未出现在 {remote_target}，未开始打包"
                    )
            git(worktree, "checkout", "--detach", remote_target, env=git_env)
            state["build_commit"] = git(worktree, "rev-parse", "HEAD", env=git_env)
            state["status"] = "merged_build_ready"

        workspace_root = Path(changed_states[0]["worktree_path"]).parent
        build_command = str(project.get("build_command") or "").strip()
        if not build_command:
            raise RuntimeError("四川审核后本地打包交付必须配置 build_command")
        self.store.update_request(
            request_id,
            status=RunStatus.BUILDING.value,
            current_step="release",
            progress=92,
            repository_states=repository_states,
        )
        changed_label = "、".join(state["name"] for state in changed_states)
        self.store.update_step(
            request_id,
            "release",
            "running",
            f"PR 已合并，正在按变更端构建：{changed_label}",
        )
        output = run_command(
            build_command,
            workspace_root,
            env_overrides=self._build_environment(detail, changed_states),
            cancel_check=lambda: self._check_cancelled(request_id),
            on_output=self.progress_output(request_id, "build.output"),
        )
        self.store.add_event(
            request_id,
            "build.completed",
            f"已按变更端完成本地打包：{changed_label}",
            metadata={"repositories": [state["name"] for state in changed_states], "output_tail": output[-1000:]},
        )
        self.artifacts.collect_packages(
            request_id,
            workspace_root,
            project.get("package_patterns", []),
            artifact_policy=project.get("artifact_policy") or {},
        )
        self.store.update_step(request_id, "release", "completed", f"已生成 {changed_label} 的本地交付包")
        self._complete_delivery(request_id)

    def _finish_merged_request(self, request_id: str, pr: dict) -> None:
        detail = self.store.detail(request_id)
        options = self._delivery_options(detail)
        needs_capture = bool(
            (not detail.get("delivery_mode") or detail.get("delivery_mode") in REVIEW_DELIVERY_MODES)
            and options & {DELIVERY_OPTION_MERGE_SCREENSHOT, DELIVERY_OPTION_LICENSE_REQUEST}
        )
        self.store.update_request(
            request_id,
            status=RunStatus.CAPTURING.value if needs_capture else RunStatus.DELIVERING.value,
            progress=91,
            merge_commit=pr.get("merge_commit"),
        )
        self.store.add_event(request_id, "pr.merged", f"PR #{pr['id']} 已合并", metadata=pr)
        if needs_capture:
            screenshot_id = self.artifacts.create_merge_evidence(
                request_id,
                pr,
                detail["pr_url"],
                repository_name=str(pr.get("repository") or detail["policy_snapshot"].get("project_key") or "repository"),
            )
            self.store.add_event(
                request_id,
                "pr.screenshot_captured",
                f"PR #{pr['id']} 的真实浏览器页面截图已生成",
                metadata={"artifact_id": screenshot_id},
            )
        if detail["policy_snapshot"].get("simulation_mode"):
            self._create_demo_artifacts(
                request_id,
                include_package=detail.get("delivery_mode") == DeliveryMode.SICHUAN_REVIEW_LOCAL_PACKAGE.value,
            )
        self._complete_delivery(request_id)

    def _finish_merged_repositories(
        self,
        request_id: str,
        repository_states: list[dict],
        completed: list[tuple[dict, dict]],
    ) -> None:
        detail = self.store.detail(request_id)
        options = self._delivery_options(detail)
        needs_capture = bool(
            (not detail.get("delivery_mode") or detail.get("delivery_mode") in REVIEW_DELIVERY_MODES)
            and options & {DELIVERY_OPTION_MERGE_SCREENSHOT, DELIVERY_OPTION_LICENSE_REQUEST}
        )
        self.store.update_request(
            request_id,
            status=RunStatus.CAPTURING.value if needs_capture else RunStatus.DELIVERING.value,
            progress=91,
        )
        merge_commits: list[str] = []
        for state, pr in completed:
            state["status"] = "completed"
            state["merge_commit"] = pr.get("merge_commit")
            if pr.get("merge_commit"):
                merge_commits.append(pr["merge_commit"])
            self.store.add_event(
                request_id,
                "pr.merged",
                f"{state['name']} 的 PR #{pr['id']} 已合并",
                metadata=pr,
            )
            if needs_capture:
                screenshot_id = self.artifacts.create_merge_evidence(
                    request_id,
                    pr,
                    state.get("pr_url", ""),
                    repository_name=state["name"],
                )
                state["merge_screenshot_artifact_id"] = screenshot_id
                self.store.add_event(
                    request_id,
                    "pr.screenshot_captured",
                    f"{state.get('repository_short_name') or repository_short_name(state['name'])} · PR #{pr['id']} 的真实浏览器页面截图已生成",
                    metadata={"artifact_id": screenshot_id, "repository": state["name"]},
                )
        self.store.update_request(
            request_id,
            repository_states=repository_states,
            merge_commit=merge_commits[0] if merge_commits else None,
        )
        if detail.get("delivery_mode") == DeliveryMode.SICHUAN_REVIEW_LOCAL_PACKAGE.value:
            self._deliver_reviewed_local_package(request_id, repository_states)
            return
        self._complete_delivery(request_id)

    def _complete_existing_implementation(self, request_id: str, result: dict) -> None:
        """Close a duplicate run after latest-target-branch verification, without creating another PR."""
        self._check_cancelled(request_id)
        detail = self.store.detail(request_id)
        if not detail:
            raise RuntimeError("历史实现验证任务不存在")
        project = detail["policy_snapshot"]
        self.store.update_request(
            request_id,
            status=RunStatus.DELIVERING.value,
            current_step="deliver",
            progress=94,
            error_message="",
        )
        self.store.update_step(request_id, "submit", "skipped", "最新目标分支已包含完整实现，不重复提交代码")
        self.store.update_step(request_id, "release", "skipped", "本次为历史实现复核，不重复构建或发版")
        self.store.update_step(request_id, "deliver", "running", "正在生成历史实现验证报告")
        existing = result.get("existing_implementation") or {}
        lines = [
            f"# TFS #{detail['work_item_id']} 历史实现验证报告",
            "",
            str(result.get("summary") or "最新目标分支已包含需求实现。"),
            "",
            "## 提交与 PR",
            "",
        ]
        lines.extend(f"- 提交：{value}" for value in existing.get("source_commits") or [])
        lines.extend(f"- PR：{value}" for value in existing.get("source_prs") or [])
        if not (existing.get("source_commits") or existing.get("source_prs")):
            lines.append("- 未提供编号，详见代码证据")
        lines.extend(["", "## 代码与验收证据", ""])
        lines.extend(f"- {value}" for value in existing.get("evidence") or [])
        for item in detail.get("acceptance_ledger") or []:
            lines.append(f"- {item.get('id')} · {item.get('criterion')}：{item.get('status')}")
        report_name = f"TFS-{detail['work_item_id']}-历史实现验证报告.md"
        report_path = self.artifacts.request_dir(request_id) / report_name
        report_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
        self.store.add_artifact(request_id, "verification_report", report_name, str(report_path))
        self.store.add_event(
            request_id,
            "development.already_satisfied",
            "已确认最新目标分支包含完整实现，本次未重复创建提交或 PR",
            metadata=existing,
        )
        detail = self.store.detail(request_id) or detail
        self._check_cancelled(request_id)
        if detail.get("joint_group_id") and self.store.remote:
            self.store.update_request(
                request_id, completed_at=utc_now(), status=RunStatus.DELIVERED.value,
                current_step="deliver", progress=100,
            )
            self.store.update_step(request_id, "deliver", "completed", "历史实现复核完成，等待联合项目全部完成后统一回写 TFS")
            self.store.finalize_joint(request_id)
            return
        if not project.get("simulation_mode"):
            tfs_result = TfsClient(project["tfs_collection_url"]).complete_delivery(
                int(detail["work_item_id"]), self.artifacts.delivery_manifest_html(detail), actual_version="V1.0",
            )
            self.store.add_event(request_id, "tfs.delivery_completed", "历史实现已核验，TFS 已更新为已解决，实际交付版本 V1.0", metadata=tfs_result)
        completed_at = utc_now()
        self.store.update_request(request_id, completed_at=completed_at)
        self._send_status_email(request_id, action_required=False)
        self.store.update_request(
            request_id,
            status=RunStatus.DELIVERED.value,
            current_step="deliver",
            progress=100,
        )
        self.store.update_step(request_id, "deliver", "completed", "历史实现验证报告已生成，未重复研发")

    def _complete_analysis(self, request_id: str, result: dict) -> None:
        """Persist and deliver a read-only problem-analysis result without entering the code pipeline."""
        self._check_cancelled(request_id)
        detail = self.store.detail(request_id)
        if not detail:
            raise RuntimeError("问题分析任务不存在")
        self.store.update_request(
            request_id,
            status=RunStatus.DELIVERING.value,
            current_step="deliver",
            progress=92,
            analysis_result=result,
            result_summary=str(result.get("summary") or ""),
            error_message="",
        )
        self.store.update_step(request_id, "submit", "skipped", "问题分析任务不提交代码")
        self.store.update_step(request_id, "release", "skipped", "问题分析任务不构建、不审核、不发版")
        self.store.update_step(request_id, "deliver", "running", "正在生成分析报告并同步 TFS")

        if not any(a.get("kind") == "analysis_report" for a in detail.get("artifacts", [])):
            report_name = f"TFS-{detail['work_item_id']}-问题分析报告.md"
            report_path = self.artifacts.request_dir(request_id) / report_name
            report_path.write_text(self._analysis_report_markdown(detail, result), encoding="utf-8")
            self.store.add_artifact(request_id, "analysis_report", report_name, str(report_path))
            self.store.add_event(
                request_id,
                "analysis.report_generated",
                "结构化问题分析报告已生成",
                metadata={
                    "confidence": result.get("confidence"),
                    "is_data_issue": bool(result.get("is_data_issue")),
                    "code_change_needed": bool(result.get("code_change_needed")),
                },
            )
        detail = self.store.detail(request_id) or detail

        try:
            self._sync_analysis_report(request_id, detail, result)
        except Cancelled:
            raise
        except Exception as exc:
            self._check_cancelled(request_id)
            reason = "TFS 字段或状态规则校验未通过" if "TF401320" in str(exc) else "TFS 同步或邮件通知暂未完成"
            message = f"分析已完成，报告可下载；{reason}，系统将在 5 分钟后自动重试，无需重新分析。"
            self.store.update_request(
                request_id, status=RunStatus.WAITING_ANALYSIS_SYNC.value,
                error_message=message, completed_at=None,
                next_poll_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            )
            self.store.update_step(request_id, "deliver", "pending", message)
            self.store.add_event(request_id, "analysis.sync_pending", message, level="warning",
                                 metadata={"error": str(exc)[:4000]})
            logger.exception("分析报告交付待同步 request_id=%s", request_id)

    def _sync_analysis_report(self, request_id: str, detail: dict, result: dict) -> None:
        project = detail["policy_snapshot"]
        if not project.get("simulation_mode"):
            self._check_cancelled(request_id)
            manifest = self._analysis_manifest_html(detail, result)
            tfs_client = TfsClient(project["tfs_collection_url"])
            if detail.get("joint_group_id") and self.store.remote:
                tfs_client.update_delivery_artifacts(int(detail["work_item_id"]), manifest)
                self.store.add_event(
                    request_id,
                    "tfs.analysis_updated",
                    "本项目问题分析结论已写入 TFS，等待联合分析全部完成后统一更新为已解决，实际交付版本 V1.0",
                )
            else:
                tfs_result = tfs_client.complete_analysis(int(detail["work_item_id"]), manifest, actual_version="V1.0")
                self.store.add_event(
                    request_id,
                    "tfs.analysis_resolved",
                    "问题分析结论与报告获取路径已写入 TFS，需求状态已更新为已解决，实际交付版本 V1.0",
                    metadata={"tfs": tfs_result},
                )

        self._check_cancelled(request_id)
        completed_at = utc_now()
        self.store.update_request(request_id, completed_at=completed_at)
        if detail.get("joint_group_id") and self.store.remote:
            self.store.update_request(
                request_id,
                status=RunStatus.DELIVERED.value,
                current_step="deliver",
                progress=100,
            )
            self.store.update_step(request_id, "deliver", "completed", "本项目问题分析完成，等待联合项目汇总")
            result_state = self.store.finalize_joint(request_id)
            if result_state.get("finalized"):
                self.store.add_event(request_id, "joint.analysis_completed", "联合问题分析已完成并汇总交付")
            return

        self._send_status_email(request_id, action_required=False)
        self.store.update_request(
            request_id,
            status=RunStatus.DELIVERED.value,
            current_step="deliver",
            progress=100,
        )
        self.store.update_step(request_id, "deliver", "completed", "分析报告已生成，TFS 已解决并完成邮件通知")
        self.store.add_event(request_id, "analysis.delivered", "问题分析报告交付完成")

    def _analysis_report_markdown(self, detail: dict, result: dict) -> str:
        confidence = {"high": "高", "medium": "中", "low": "低"}.get(
            str(result.get("confidence") or ""), "未标注"
        )

        def bullets(values: list | None, empty: str = "无") -> str:
            items = [str(item).strip() for item in (values or []) if str(item).strip()]
            return "\n".join(f"- {item}" for item in items) if items else f"- {empty}"

        evidence_lines = []
        for item in result.get("evidence") or []:
            if not isinstance(item, dict):
                continue
            evidence_lines.append(
                f"- **{item.get('kind') or 'evidence'}** · `{item.get('source') or '未标注来源'}`\n"
                f"  {item.get('detail') or '—'}"
            )
        evidence = "\n".join(evidence_lines) or "- 暂无可复核证据"
        environment = result.get("environment") or {}
        conflicts = "\n".join(
            f"- 历史任务 `{item.get('request_id') or '未知'}`：{item.get('conflict') or '结论不同'}；"
            f"处理：{item.get('resolution') or '未说明'}；证据：{item.get('evidence') or '—'}"
            for item in result.get("historical_conflicts") or []
            if isinstance(item, dict)
        ) or "- 未发现需要说明的历史结论差异"
        quality = detail.get("quality_gate_result") or {}
        return f"""# TFS #{detail['work_item_id']} 问题分析报告

## 基本信息

- 项目：{detail.get('project_name') or detail.get('policy_snapshot', {}).get('name') or '—'}
- 问题：{detail.get('title') or '—'}
- 分析人：AutoDev · DevCore
- 结论可信度：{confidence}
- 问题分类：{result.get('issue_classification') or 'unknown'}
- 是否属于数据问题：{'是' if result.get('is_data_issue') else '否'}
- 是否建议转为自主研发：{'是' if result.get('code_change_needed') else '否'}
- 核验环境：{environment.get('label') or '未标注'}
- 数据来源：{environment.get('data_source') or '未标注'}
- 观察时间：{environment.get('observed_at') or '未标注'}

## 分析结论

{result.get('summary') or '—'}

## 根本原因

{result.get('root_cause') or '尚未形成唯一根因'}

## 证据链

{evidence}

## 影响范围

{bullets(result.get('affected_scope'))}

## 建议动作

{bullets(result.get('recommended_actions'))}

## 风险与限制

{bullets(result.get('risks'))}

## 数据库核验

{bullets(result.get('database_operations'))}

## 历史分析对照

{conflicts}

## 分析质量门禁

- 状态：{quality.get('status') or '未执行'}
{bullets(quality.get('warnings'), empty='无提醒')}

---

本报告由 AutoDev 问题分析流程自动生成。本轮保持代码工作区零改动，未提交代码、未创建 PR、未构建或发版。
"""

    def _analysis_manifest_html(self, detail: dict, result: dict) -> str:
        report = next(
            (item for item in detail.get("artifacts", []) if item.get("kind") == "analysis_report"),
            None,
        )
        report_url = self.artifacts.artifact_url(report) if report else settings.public_base_url
        evidence = "".join(
            f"<li><strong>{html.escape(str(item.get('source') or item.get('kind') or '证据'))}：</strong>"
            f"{html.escape(str(item.get('detail') or '—'))}</li>"
            for item in result.get("evidence") or []
            if isinstance(item, dict)
        ) or "<li>暂无可复核证据</li>"
        return (
            "<div><p><strong>AutoDev 问题分析完成</strong></p>"
            f"<p><strong>分析结论：</strong>{html.escape(str(result.get('summary') or '—'))}</p>"
            f"<p><strong>根本原因：</strong>{html.escape(str(result.get('root_cause') or '尚未形成唯一根因'))}</p>"
            f"<p><strong>结论可信度：</strong>{html.escape(str(result.get('confidence') or '—'))}</p>"
            f"<ul>{evidence}</ul>"
            f'<p><a href="{html.escape(report_url, quote=True)}">下载完整问题分析报告</a></p></div>'
        )

    def _complete_delivery(self, request_id: str) -> None:
        self._check_cancelled(request_id)
        detail = self.store.detail(request_id)
        project = enforce_artifact_policy(detail["policy_snapshot"])
        self._collect_delivery_assets(request_id, detail, project)
        detail = self.store.detail(request_id)
        options = self._delivery_options(detail)
        if detail["delivery_mode"] in REVIEW_DELIVERY_MODES and DELIVERY_OPTION_AUTO_RELEASE in options:
            if not self._coordinated_release(request_id, detail, project):
                return
            self.store.update_request(
                request_id,
                status=RunStatus.RELEASING.value,
                current_step="release",
                progress=93,
            )
            self.store.update_step(request_id, "release", "running", "正在核对自动发版与本次数据库交付")
            from .services.deployment_sql14 import deploy_sql
            sql_message = deploy_sql(self, request_id, self.store.detail(request_id), project)
            self.store.update_step(request_id, "release", "completed",
                                   sql_message or "TFS 自动发版成功，发布产物链接已生成")
            detail = self.store.detail(request_id)
        elif detail["delivery_mode"] == DeliveryMode.SICHUAN_REVIEW_LOCAL_PACKAGE.value:
            # The reviewed local-package flow completed this step immediately before final delivery.
            pass
        else:
            reason = "本地打包项目不执行 TFS 自动发版" if detail["delivery_mode"] not in REVIEW_DELIVERY_MODES else "发起人未选择自动发版"
            self.store.update_step(request_id, "release", "skipped", reason)
        from .services.companion_repositories import deliver_packages, specifications
        if specifications(project):
            deliver_packages(self, request_id)
            detail = self.store.detail(request_id)
            if any(state.get("companion_delivery") for state in detail.get("repository_states") or []):
                message = "主程序发版与接口程序打包均已完成" if DELIVERY_OPTION_AUTO_RELEASE in options else "接口程序已合入目标分支并生成系统包"
                self.store.update_step(request_id, "release", "completed", message)
        self._finish_development_delivery(request_id, detail, project)

    def _finish_development_delivery(self, request_id: str, detail: dict, project: dict) -> None:
        options = self._delivery_options(detail)
        self.store.update_request(request_id, status=RunStatus.DELIVERING.value, current_step="deliver", progress=96)
        self.store.add_event(request_id, "delivery.started", "开始核对交付物并同步交付结果")
        self._check_cancelled(request_id)
        if (
            detail["delivery_mode"] in REVIEW_DELIVERY_MODES
            and DELIVERY_OPTION_LICENSE_REQUEST in options
        ):
            self._ensure_license_application(request_id, detail, project)
            detail = self.store.detail(request_id)
        artifact_policy = project.get("artifact_policy") or {}
        artifact_blockers = self.artifacts.validate_artifact_policy(request_id, project)
        if artifact_policy:
            gate = dict(detail.get("quality_gate_result") or {})
            checks = list(gate.get("checks") or [])
            checks = [item for item in checks if item.get("id") != "artifact-contract"]
            checks.append(
                {
                    "id": "artifact-contract",
                    "name": "项目交付物契约",
                    "status": "blocked" if artifact_blockers else "passed",
                    "detail": "；".join(artifact_blockers) if artifact_blockers else "交付物类型、扩展名和必需包均符合项目白名单",
                    "evidence": [str(item.get("name") or "") for item in detail.get("artifacts") or []],
                }
            )
            gate["checks"] = checks
            gate["blockers"] = list(dict.fromkeys([*(gate.get("blockers") or []), *artifact_blockers]))
            gate["status"] = "blocked" if gate["blockers"] else (gate.get("status") or "passed")
            self.store.update_request(request_id, quality_gate_result=gate)
            detail = self.store.detail(request_id)
        if artifact_blockers:
            raise RuntimeError("交付物契约未通过：" + "；".join(artifact_blockers))
        if artifact_policy.get("require_manifest"):
            self.artifacts.create_delivery_validation_manifest(request_id, detail)
            self.store.add_event(request_id, "artifact.manifest_created", "已生成交付文件 SHA256 与构建提交清单")
            detail = self.store.detail(request_id)
        if detail.get("joint_group_id") and self.store.remote:
            self._check_cancelled(request_id)
            completed_at = utc_now()
            self.store.update_request(
                request_id,
                status=RunStatus.DELIVERED.value,
                current_step="deliver",
                progress=100,
                completed_at=completed_at,
            )
            self.store.update_step(
                request_id,
                "deliver",
                "completed",
                "本项目交付已完成，正在等待联合研发中的其他项目",
            )
            self.store.add_event(
                request_id,
                "joint.child_completed",
                f"联合研发子任务已完成：{detail.get('project_name') or project.get('name')}",
                metadata={"joint_group_id": detail["joint_group_id"]},
            )
            result = self.store.finalize_joint(request_id)
            if result.get("finalized"):
                self.store.add_event(request_id, "joint.delivery_completed", "全部联合项目已完成并汇总交付")
            return
        self._synchronize_development_delivery(request_id, detail, project)

    def _synchronize_development_delivery(self, request_id: str, detail: dict, project: dict, *, resume=False) -> None:
        from .services.stage_recovery import recorded

        self.store.add_event(request_id, "delivery.sync_started", "交付物已核对，开始同步交付结果")
        if not project.get("simulation_mode") and not (resume and recorded(detail, "tfs.delivery_completed")):
            self._check_cancelled(request_id)
            manifest = self.artifacts.delivery_manifest_html(detail)
            tfs_result = TfsClient(project["tfs_collection_url"]).complete_delivery(
                detail["work_item_id"], manifest, actual_version="V1.0"
            )
            self.store.add_event(
                request_id,
                "tfs.delivery_completed",
                f"TFS 已更新为{tfs_result['state']}，实际交付版本 V1.0，交付产物路径已写入",
                metadata=tfs_result,
            )
        # Freeze the completion timestamp before rendering the final email so the
        # timeline never falls back to the misleading "进行中" placeholder.
        completed_at = utc_now()
        self._check_cancelled(request_id)
        self.store.update_request(request_id, completed_at=completed_at)
        if not (resume and recorded(detail, "mail.delivery_sent")):
            self._send_status_email(request_id, action_required=False)
        self.store.update_request(request_id, status=RunStatus.DELIVERED.value, current_step="deliver", progress=100)
        self.store.update_step(request_id, "deliver", "completed", "交付产物与通知邮件已生成，TFS 状态及实际交付版本已更新")
        self.store.add_event(request_id, "delivery.completed", "需求研发交付完成")

    @staticmethod
    def _delivery_options(detail: dict) -> set[str]:
        configured = detail.get("delivery_options")
        # Keep explicit auto-release consent; obsolete screenshot/License options no longer produce extras.
        return {DELIVERY_OPTION_AUTO_RELEASE} if DELIVERY_OPTION_AUTO_RELEASE in (configured or []) else set()

    def _collect_delivery_assets(self, request_id: str, detail: dict, project: dict) -> None:
        """Cover resumed/older reviewed tasks too, without collecting concurrent target-branch changes."""
        if project.get("simulation_mode"):
            return
        declared = (detail.get("quality_gate_result") or {}).get("delivery_assets") or []
        for state in detail.get("repository_states") or []:
            root = Path(str(state.get("worktree_path") or ""))
            if not state.get("worktree_path") or not root.is_dir() or not state.get("base_commit"):
                continue
            if state.get("changed_files"):
                self.artifacts.collect_menu_links(
                    request_id, root, state["base_commit"], repository_name=state.get("name") or "",
                    commit=state.get("commit_hash") or "", changed_paths=state["changed_files"],
                    declarations=(detail.get("quality_gate_result") or {}).get("menu_changes") or [],
                )
            self.artifacts.collect_changed_assets(
                request_id, root, state["base_commit"], project,
                repository_name=str(state.get("name") or ""), declared_assets=declared,
                changed_paths=([item["path"] for item in declared if item["repository"] == state.get("name")]
                               if "delivery_assets" in (detail.get("quality_gate_result") or {})
                               else state.get("changed_files") or []),
            )
        refreshed = self.store.detail(request_id) or detail
        found = {(item.get("kind"), item.get("name")) for item in refreshed.get("artifacts") or []}
        missing = [f"{item['repository']}/{item['path']}" for item in declared
                   if (item["kind"], f"{item['repository']}/{item['path']}") not in found]
        if missing:
            raise RuntimeError("交付文件归集不完整，保留当前现场：" + "、".join(missing))
        blockers = self.artifacts.delivery_file_blockers(refreshed.get("artifacts") or [])
        if blockers:
            raise RuntimeError("交付文件复核未通过：" + "；".join(blockers))
        self.artifacts.consolidate_sql(request_id, refreshed)

    def _validate_delivery_plan(self, request_id: str, detail: dict, project: dict) -> None:
        if detail.get("task_type") == TaskType.ANALYSIS.value:
            return
        if detail["delivery_mode"] not in REVIEW_DELIVERY_MODES:
            return
        options = self._delivery_options(detail)
        if DELIVERY_OPTION_AUTO_RELEASE not in options:
            if project.get("artifact_policy", {}).get("require_packages") and not project.get("simulation_mode"):
                raise RuntimeError("审核交付需要业务系统包，请启用自动发版；SQL 脚本和必要配置会自动随附")
            return
        if project.get("simulation_mode"):
            self.store.add_event(
                request_id,
                "release.plan_validated",
                "演示模式：自动发版计划已确认",
            )
            return
        plan = TfsPipelineReleaseService().resolve_plan(str(project.get("name") or detail.get("project_name") or ""))
        self.store.add_event(
            request_id,
            "release.plan_validated",
            (
                f"自动发版计划：{plan.get('standardName')} / {plan.get('pipelineName')} "
                f"(ID {plan.get('definitionId')}) / {plan.get('sourceBranch')} / {plan.get('definitionUrl')}"
            ),
            metadata=plan,
        )

    def _coordinated_release(self, request_id: str, detail: dict, project: dict) -> bool:
        from .services.release_policy import commits_for_release, existing_proof, release_outputs, requires_integrity, verified
        existing = next((item for item in detail.get("artifacts") or [] if item.get("kind") == "release_artifact"), None)
        if existing:
            if requires_integrity(project):
                existing_proof(detail, existing["external_url"])
            return True
        decision = self.store.release_claim(request_id)
        action = decision["action"]
        if action == "stop":
            return False
        if action == "wait":
            message = decision["message"]
            self.store.update_request(request_id, status=RunStatus.WAITING_RELEASE.value, current_step="release", progress=92)
            self.store.update_step(request_id, "release", "running", message)
            self.store.add_event(request_id, "release.deferred", message)
            self._schedule_next_poll(request_id)
            return False
        if action == "failed":
            raise RuntimeError(decision["message"])
        if action == "run":
            self.store.update_request(request_id, status=RunStatus.RELEASING.value, current_step="release", progress=93)
            self.store.update_step(request_id, "release", "running", "同项目研发已就绪，正在统一发版")
            self.store.add_event(request_id, "release.batch_claimed", "已领取同项目唯一发版批次", metadata=decision)
            try:
                self._check_cancelled(request_id)
                from .services.companion_repositories import deliver_packages, specifications
                if specifications(project):
                    for member_id in dict.fromkeys([request_id, *(decision.get("members") or [])]):
                        member = self.store.detail(member_id)
                        if member_id != request_id and member and member["status"] in {"cancelled", "rejected"}:
                            continue
                        try:
                            deliver_packages(self, member_id)
                        except Cancelled:
                            if member_id == request_id:
                                raise
                            self.store.add_event(request_id, "companion.member_cancelled", "合并发版中的接口打包任务已取消", metadata={"request_id": member_id})
                if requires_integrity(project):
                    members = [detail]
                    for member_id in decision.get("members") or []:
                        if member_id != request_id:
                            member = self.store.detail(member_id)
                            if not member:
                                raise RuntimeError("合并发版成员记录缺失，不能遗漏需求提交后继续发版")
                            members.append(member)
                    result = self._ensure_auto_release(request_id, detail, project, required_commits=commits_for_release(members))
                else:
                    result = self._ensure_auto_release(request_id, detail, project)
            except Exception as exc:
                self.store.release_finish(request_id, decision["batch_id"], {"error": str(exc)[:2000]}, failed=True)
                if isinstance(exc, TfsPipelineReleaseError) and exc.result:
                    from .services.stage_recovery import failed_release_metadata
                    reason = str(exc) if exc.result.get("queryFailure") else "发版流程未完成"
                    self.store.add_event(request_id, "release.failed", reason, level="error",
                                         metadata=failed_release_metadata(exc.result))
                raise
            self.store.release_finish(request_id, decision["batch_id"], result)
        else:
            result = decision["result"]
            if requires_integrity(project) and not verified(result):
                raise RuntimeError("同项目共享产物未通过依赖与包内文件校验，不能复用旧交付包")
            if len(release_outputs(result)) > 1:
                self.store.record_workflow_release(request_id, result, batch_id=decision["batch_id"])
                return True
            self.store.add_artifact(request_id, "release_artifact", f"合并发版 · {result.get('pipelineName')} · Build #{result.get('buildId')}", external_url=result["artifactsUrl"])
            self.store.add_event(request_id, "release.shared", "已复用同项目统一发版产物，无需重复发版", metadata=decision)
        return True

    def _ensure_auto_release(self, request_id: str, detail: dict, project: dict, *, required_commits: dict | None = None) -> dict:
        from .services.release_policy import commits_for_release, existing_proof, recorded_workflow, requires_integrity
        existing = next(
            (item for item in detail.get("artifacts", []) if item.get("kind") == "release_artifact"),
            None,
        )
        if existing:
            if requires_integrity(project):
                return existing_proof(detail, existing["external_url"])
            return recorded_workflow(detail) or {"artifactsUrl": existing["external_url"], "pipelineName": existing["name"]}
        if project.get("simulation_mode"):
            build_id = 1100000 + int(detail["work_item_id"]) % 100000
            artifacts_url = (
                f"{project['tfs_collection_url']}/DCS/_build/results?buildId={build_id}"
                "&view=artifacts&pathAsName=false&type=publishedArtifacts"
            )
            result = {
                "standardName": project.get("name") or detail.get("project_name"),
                "pipelineName": "AutoDev 演示发版流水线",
                "definitionId": 9000,
                "sourceBranch": "refs/heads/dev",
                "buildId": build_id,
                "buildNumber": f"demo-{build_id}",
                "result": "succeeded",
                "artifacts": ["drop"],
                "artifactsUrl": artifacts_url,
            }
        else:
            service = TfsPipelineReleaseService(on_progress=self.progress_output(request_id, "release.output"))
            plan = service.resolve_plan(str(project.get("name") or detail.get("project_name") or ""))
            self.store.add_event(
                request_id,
                "release.started",
                (
                    f"开始自动发版：{plan.get('pipelineName')} (ID {plan.get('definitionId')}) / "
                    f"{plan.get('sourceBranch')}"
                    + ("；" + plan["workflowSummary"] if plan.get("workflowSummary") else "")
                ),
                metadata=plan,
            )
            name = str(project.get("name") or detail.get("project_name") or "")
            if requires_integrity(project):
                result = service.run(name, required_commits=required_commits or commits_for_release([detail]), require_integrity=True)
            else:
                result = service.run(name)
            self._check_cancelled(request_id)
            service.validate_delivery_plan(plan, result)
            if result.get("retryCount"):
                failed_builds = [
                    f"#{item.get('buildId')}"
                    for item in result.get("retryHistory", [])
                    if item.get("buildId")
                ]
                self.store.add_event(
                    request_id,
                    "release.retried",
                    (
                        f"检测到构建机 Maven 缓存解析瞬时故障，已自动重试 {result['retryCount']} 次"
                        + (f"（原失败 Build {'、'.join(failed_builds)}）" if failed_builds else "")
                    ),
                    level="warning",
                    metadata={"retry_history": result.get("retryHistory", [])},
                )
        self._record_release_result(request_id, result, project)
        return result

    def _record_release_result(self, request_id: str, result: dict, project: dict) -> None:
        from .services.release_policy import release_outputs, requires_integrity

        if requires_integrity(project):
            self.store.record_verified_release(request_id, result)
            return
        if len(release_outputs(result)) > 1:
            self.store.record_workflow_release(request_id, result)
            return
        self.store.add_artifact(
            request_id,
            "release_artifact",
            f"自动发版 · {result.get('pipelineName')} · Build #{result.get('buildId')}",
            external_url=str(result["artifactsUrl"]),
        )
        self.store.add_event(
            request_id,
            "release.completed",
            (
                f"自动发版成功：Build #{result.get('buildId')} / {result.get('buildNumber')} / "
                f"产物 {', '.join(result.get('artifacts') or [])}"
            ),
            metadata=result,
        )

    def _ensure_license_application(self, request_id: str, detail: dict, project: dict) -> None:
        existing = next(
            (item for item in detail.get("artifacts", []) if item.get("kind") == "license_request"),
            None,
        )
        if existing:
            return

        if project.get("simulation_mode"):
            license_id = 900000 + int(detail["work_item_id"]) % 100000
            license_url = (
                f"{project['tfs_collection_url']}/{settings.tfs_license_project}"
                f"/_workitems/edit/{license_id}"
            )
            self.store.add_artifact(
                request_id,
                "license_request",
                f"License 授权申请 #{license_id}",
                external_url=license_url,
            )
            self.store.add_event(
                request_id,
                "license.created",
                f"演示模式：License 授权申请 #{license_id} 已生成",
                metadata={"license_id": license_id, "url": license_url},
            )
            return

        screenshots = [item for item in detail.get("artifacts", []) if item.get("kind") == "merge_screenshot"]
        if not screenshots:
            raise RuntimeError("截图交付缺少 PR 合并截图，无法创建 License 授权申请")

        local_candidates = sorted(self.artifacts.request_dir(request_id).glob("pr-*-merged-*.png"))
        sources: list[tuple[str, str]] = []
        for index, artifact in enumerate(screenshots):
            local_path = str(artifact.get("local_path") or "")
            if local_path and Path(local_path).is_file():
                source = local_path
            else:
                pr_number = re.search(r"PR #(\d+)", str(artifact.get("name") or ""))
                matching = (
                    list(self.artifacts.request_dir(request_id).glob(f"pr-{pr_number.group(1)}-merged-*.png"))
                    if pr_number
                    else []
                )
                if matching:
                    source = str(matching[0])
                elif index < len(local_candidates):
                    source = str(local_candidates[index])
                else:
                    source = self.artifacts.artifact_url(artifact)
            sources.append((str(artifact.get("name") or f"PR 合并截图 {index + 1}"), source))

        license_item = TfsClient(project["tfs_collection_url"]).create_license_application(
            request_id=request_id,
            source_work_item_id=int(detail["work_item_id"]),
            delivery_project_name=str(project.get("name") or detail.get("project_name") or "网络发令"),
            screenshot_sources=sources,
        )
        self.store.add_artifact(
            request_id,
            "license_request",
            f"License 授权申请 #{license_item['id']} · {license_item['title']}",
            external_url=license_item["url"],
        )
        self.store.add_event(
            request_id,
            "license.created" if license_item.get("created") else "license.reused",
            (
                f"License 授权申请 #{license_item['id']} 已创建并指派给周丹平"
                if license_item.get("created")
                else f"已复用现有 License 授权申请 #{license_item['id']}"
            ),
            metadata=license_item,
        )

    def _send_status_email(self, request_id: str, *, action_required: bool, terminal: bool = False) -> None:
        if self.store.remote:
            self.store.notify(request_id, action_required=action_required, terminal=terminal)
            return
        detail = self.store.detail(request_id)
        if terminal and detail.get("email_sent_at"):
            return
        project = detail["policy_snapshot"]
        recipients = list(detail.get("notification_emails") or [detail["requester_email"]])
        recipients.extend(email.strip() for email in project.get("notification_cc", "").split(",") if email.strip())
        recipients = list(dict.fromkeys(email.strip() for email in recipients if email and email.strip()))
        terminal_status = detail["status"] if terminal else None
        subject = self.mailer.delivery_subject(
            detail,
            action_required=action_required,
            terminal_status=terminal_status,
        )
        html_body = self.mailer.delivery_html(
            detail,
            action_required=action_required,
            terminal_status=terminal_status,
        )
        if not self.mailer.configured():
            name = (
                "terminal-email-preview.html"
                if terminal
                else ("review-email-preview.html" if action_required else "delivery-email-preview.html")
            )
            path = self.artifacts.request_dir(request_id) / name
            path.write_text(html_body, encoding="utf-8")
            self.store.add_artifact(request_id, "email_preview", path.name, str(path))
            self.store.add_event(request_id, "mail.preview", "SMTP 尚未配置，已生成邮件预览", level="warning")
            if terminal:
                self.store.update_request(request_id, email_sent_at=utc_now())
            return
        attachments = [Path(item["local_path"]) for item in detail["artifacts"] if item["kind"] == "merge_screenshot" and item["local_path"]]
        self.mailer.send(to=recipients, subject=subject, html_body=html_body, attachments=attachments)
        if terminal or not action_required:
            self.store.update_request(request_id, email_sent_at=utc_now())
        if not terminal and not action_required:
            self.store.add_event(request_id, "mail.delivery_sent", "已发送最终交付邮件")

    def _send_terminal_email(self, request_id: str) -> None:
        try:
            self._send_status_email(request_id, action_required=False, terminal=True)
        except Exception as exc:
            logger.exception("任务终态通知邮件发送失败 request_id=%s", request_id)
            self.store.add_event(
                request_id,
                "mail.terminal_failed",
                f"任务终态通知邮件发送失败：{str(exc)[:1000]}",
                level="error",
            )

    def _simulate_development(self, request_id: str, work_item: dict, acceptance: dict | None = None) -> dict:
        self.store.add_event(request_id, "devcore.thread", "演示模式：DevCore 研发线程已启动")
        self.store.add_event(request_id, "devcore.event", "演示模式：完成需求分析、代码修改与风险检查")
        return {
            "decision": "completed",
            "summary": f"已完成“{work_item['title']}”的演示开发，并验证交付流程。",
            "changed_files": ["src/demo/FeatureService.java", "config/application-demo.yml", "sql/upgrade.sql"],
            "acceptance_mapping": ["自动研发入口可用", "交付产物可追踪"],
            "acceptance_ledger": [
                {
                    "id": item["id"], "criterion": item["criterion"], "status": "completed",
                    "repositories": ["demo"], "files": ["src/demo/FeatureService.java"],
                    "tests": ["仅演示流程自检，未执行真实测试环境验证"], "evidence": ["simulation_mode"],
                }
                for item in (acceptance or {}).get("items", [])
            ] or [
                {
                    "id": "AC-1", "criterion": "自动研发入口可用", "status": "completed",
                    "repositories": ["demo"], "files": ["src/demo/FeatureService.java"],
                    "tests": ["演示流程测试"], "evidence": ["任务进入研发流水线"],
                },
                {
                    "id": "AC-2", "criterion": "交付产物可追踪", "status": "completed",
                    "repositories": ["demo"], "files": ["config/application-demo.yml", "sql/upgrade.sql"],
                    "tests": ["交付物归集测试"], "evidence": ["演示包、配置和 SQL 已归集"],
                },
            ],
            "business_invariants": [],
            "database_validation": {
                "status": "not_applicable", "environment": "演示环境",
                "connection_name": "", "checks": [],
            },
            "visual_validation": {"status": "not_applicable", "routes": [], "viewports": [], "screenshots": [], "notes": []},
            "deployment_validation": {
                "asset_manifest_checked": False, "directory_layout_checked": False,
                "cache_strategy_checked": False, "notes": ["演示任务不涉及真实前端部署"],
            },
            "menu_changes": [],
            "existing_implementation": {"verified": False, "source_commits": [], "source_prs": [], "evidence": []},
            "risks": [], "blocking_risks": [], "sql_changes": ["sql/upgrade.sql"],
            "config_changes": ["config/application-demo.yml"], "database_operations": [], "supplement_requests": [],
        }

    def _simulate_analysis(self, request_id: str, work_item: dict) -> dict:
        self.store.add_event(request_id, "devcore.thread", "演示模式：DevCore 问题分析会话已启动")
        self.store.add_event(request_id, "devcore.event", "演示模式：已完成代码、配置与开发库证据核验")
        return {
            "decision": "completed",
            "summary": f"已完成“{work_item['title']}”的问题分析，工作区保持零改动。",
            "root_cause": "演示数据中的调用条件未满足，导致前端请求参数为空。",
            "confidence": "high",
            "is_data_issue": True,
            "code_change_needed": False,
            "issue_classification": "data",
            "environment": {
                "label": "演示开发环境", "data_source": "本机演示 DM7 数据",
                "observed_at": utc_now(), "verified": True,
            },
            "historical_conflicts": [],
            "changed_files": [],
            "evidence": [
                {
                    "kind": "code",
                    "source": "src/demo/FeatureService.java:42",
                    "detail": "条件过滤后未对空参数进行提示。",
                },
                {
                    "kind": "database",
                    "source": "本机 DM7 开发库只读查询",
                    "detail": "演示业务记录与当前组织关系不匹配。",
                },
            ],
            "affected_scope": ["当前演示账号与对应业务记录"],
            "recommended_actions": ["核对业务数据的组织关系", "如需增加空参数提示，可转为自主研发任务"],
            "risks": [],
            "database_operations": ["只读核验演示表结构与样例数据，未执行写入"],
            "supplement_requests": [],
        }

    def _create_demo_artifacts(self, request_id: str, *, include_package: bool) -> None:
        target = self.artifacts.request_dir(request_id)
        if include_package:
            sql = target / "sql" / "upgrade.sql"
            config = target / "config" / "application-demo.yml"
            sql.parent.mkdir(parents=True, exist_ok=True)
            config.parent.mkdir(parents=True, exist_ok=True)
            sql.write_text("-- 演示 SQL，正式任务将交付真实变更\nSELECT 1;\n", encoding="utf-8")
            config.write_text("autodev:\n  enabled: true\n", encoding="utf-8")
            self.store.add_artifact(request_id, "sql", "upgrade.sql", str(sql))
            self.store.add_artifact(request_id, "config", "application-demo.yml", str(config))
            archive = target / "package" / "demo-delivery.zip"
            archive.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
                package.writestr("README.txt", "全自主研发演示交付包")
            self.store.add_artifact(request_id, "package", archive.name, str(archive))

    def _schedule_next_poll(self, request_id: str, *, backoff: bool = False) -> None:
        delay = settings.poll_seconds * (3 if backoff else 1)
        self.store.update_request(request_id, next_poll_at=(datetime.now(UTC) + timedelta(seconds=delay)).isoformat())

    @staticmethod
    def _plain_text(value: str) -> str:
        return re.sub(r"<[^>]+>", " ", value or "").replace("&nbsp;", " ").strip()

    def _check_cancelled(self, request_id: str) -> None:
        if self.store.get_status(request_id) == RunStatus.CANCELLED.value:
            raise Cancelled()

    def _cancel(self, request_id: str) -> None:
        detail = self.store.detail(request_id)
        self.store.update_request(request_id, status=RunStatus.CANCELLED.value, completed_at=utc_now())
        self.store.add_event(request_id, "request.cancelled", "任务已取消", level="warning")
        if detail and detail.get("joint_group_id") and self.store.remote:
            self.store.finalize_joint(request_id)
            return
        self._send_terminal_email(request_id)

    def _fail(self, request_id: str, exc: Exception) -> None:
        if self.store.get_status(request_id) == 'cancelled':
            self._cancel(request_id)
            return
        message = bounded_log(str(exc), 1800)
        logger.exception("研发任务失败 request_id=%s: %s", request_id, message)
        detail = self.store.detail(request_id)
        self.store.update_request(request_id, status=RunStatus.FAILED.value, error_message=message, completed_at=utc_now())
        if detail and detail.get("current_step"):
            self.store.update_step(request_id, detail["current_step"], "failed", message[:1000])
        try:
            self.store.add_event(request_id, "request.failed", message, level="error")
        except Exception:
            logger.exception('失败事件写入异常，仍继续发送终态通知 request_id=%s', request_id)
        if detail and detail.get("joint_group_id") and self.store.remote:
            self.store.finalize_joint(request_id)
            return
        self._send_terminal_email(request_id)


worker = Worker()
