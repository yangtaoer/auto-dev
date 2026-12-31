from __future__ import annotations

import fnmatch
import base64
import hashlib
import html
import json
import mimetypes
import re
import shutil
import smtplib
import ssl
import subprocess
import os
import signal
import time
from datetime import UTC, datetime, timedelta, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime as format_rfc_datetime, make_msgid
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlencode, urlsplit

from ..config import settings
from ..db import add_artifact, request_detail
from ..domain import DELIVERY_MODE_LABELS, STATUS_LABELS, DeliveryMode, RunStatus, TaskType, visible_delivery_artifacts
from .blocker_summary import summarize_blocker
from .process_env import sanitized_process_env
from .menu_links import menu_link_from_view_path, menu_path, resolve_menu_links
from .command_logs import capture_progress, clean_log, decode_output, command_failure
from .artifact_content import ArtifactContentError, decode_artifact_text, read_artifact_bytes, read_oss_artifact
from .artifact_contract import CHANGED_ASSET_KINDS, PACKAGE_EXTENSIONS, changed_asset_kind, configuration_template, enforce_artifact_policy, matches_patterns
from .delivery_sql import (
    JOINT_SQL_BUNDLE_NAME, SQL_BUNDLE_HEADER, SQL_BUNDLE_NAME, bundle_delivery_sql,
    delivery_script_problem, sql_bundle_sections,
)


BRAND_MARK_CID = "autodev-brand-mark"
BRAND_MARK_PATH = Path(__file__).resolve().parents[1] / "static" / "brand" / "autodev-email-mark.png"


def _parse_mail_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _format_mail_datetime(value: str | None, fallback: str = "—") -> str:
    try:
        parsed = _parse_mail_datetime(value)
    except (TypeError, ValueError):
        return fallback
    if not parsed:
        return fallback
    return parsed.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S") + "（UTC+8）"


def run_command(
    command: str,
    cwd: Path,
    timeout_minutes: int = 60,
    *,
    env_overrides: dict[str, str] | None = None,
    cancel_check: Callable[[], None] | None = None,
    on_output: Callable[[str], None] | None = None,
) -> str:
    process_env = sanitized_process_env()
    if env_overrides:
        process_env.update({str(key): str(value) for key, value in env_overrides.items()})
    if on_output:
        if cancel_check:
            cancel_check()
        result = capture_progress(command, cwd=cwd, env=process_env, shell=True, timeout=timeout_minutes * 60,
                                  cancel_check=cancel_check, on_output=on_output)
        if result.returncode:
            raise command_failure(result.returncode, result.stdout, result.stderr, process_env.get("AUTODEV_REQUEST_ID", ""))
        return clean_log(decode_output(result.stdout) + "\n" + decode_output(result.stderr))[-5000:]
    if cancel_check:
        cancel_check()
        with subprocess.Popen(command, cwd=cwd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=process_env,
                              start_new_session=os.name != 'nt',
                              creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0) as process:
            deadline = time.monotonic() + timeout_minutes * 60
            try:
                while True:
                    cancel_check()
                    if time.monotonic() >= deadline:
                        raise TimeoutError('构建命令执行超时')
                    try:
                        stdout, stderr = process.communicate(timeout=2)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            except BaseException:
                if process.poll() is None:
                    if os.name == 'nt':
                        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True, check=False)
                    else:
                        os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    if os.name != 'nt':
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    process.communicate(timeout=10)
                raise
            cancel_check()
            if process.returncode:
                raise command_failure(process.returncode, stdout, stderr, process_env.get('AUTODEV_REQUEST_ID', ''))
            return clean_log(decode_output(stdout) + '\n' + decode_output(stderr))[-5000:]
    result = subprocess.run(
        command,
        cwd=cwd,
        shell=True,
        capture_output=True,
        timeout=timeout_minutes * 60,
        env=process_env,
        check=False,
    )
    output = clean_log(decode_output(result.stdout) + "\n" + decode_output(result.stderr))
    if result.returncode:
        raise command_failure(result.returncode, result.stdout, result.stderr, process_env.get('AUTODEV_REQUEST_ID', ''))
    return output[-5000:]


def git(worktree: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", "-C", str(worktree), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env or sanitized_process_env(),
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"git {' '.join(args)} 失败: {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


def changed_files(worktree: Path, base_commit: str) -> list[str]:
    tracked = git(worktree, "diff", "--name-only", base_commit, "--")
    untracked = git(worktree, "ls-files", "--others", "--exclude-standard")
    paths = [line.replace("\\", "/") for output in (tracked, untracked) for line in output.splitlines() if line.strip()]
    return list(dict.fromkeys(paths))


def added_files(worktree: Path, base_commit: str) -> list[str]:
    tracked = git(worktree, "diff", "--name-only", "--diff-filter=A", base_commit, "--")
    untracked = git(worktree, "ls-files", "--others", "--exclude-standard")
    paths = [line.replace("\\", "/") for output in (tracked, untracked) for line in output.splitlines() if line.strip()]
    return list(dict.fromkeys(paths))


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    return matches_patterns(path, patterns)


def protected_changes(paths: list[str], patterns: list[str]) -> list[str]:
    return [path for path in paths if matches_any(path, patterns)]


def repository_short_name(repository_name: str) -> str:
    """Build the compact repository label used by screenshot deliverables and the UI."""
    value = str(repository_name or "repository").strip().strip("/\\")
    value = Path(value).name or "repository"
    for prefix in ("dcsd-", "th-dc-biz-"):
        if value.lower().startswith(prefix):
            value = value[len(prefix):]
            break
    for suffix in ("-sichuancd-dm", "-sichuancd", "-dm"):
        if value.lower().endswith(suffix):
            value = value[: -len(suffix)]
            break
    return value or "repository"


class ArtifactService:
    def __init__(
        self,
        *,
        recorder: Callable[[str, str, str, str, str], int] | None = None,
        detail_loader: Callable[[str], dict[str, Any] | None] | None = None,
        public_base_url: str | None = None,
    ) -> None:
        self.recorder = recorder or add_artifact
        self.detail_loader = detail_loader or request_detail
        self.public_base_url = public_base_url or settings.public_base_url

    def record(self, request_id: str, kind: str, name: str, local_path: str = "", external_url: str = "") -> int:
        return self.recorder(request_id, kind, name, local_path, external_url)

    def request_dir(self, request_id: str) -> Path:
        path = settings.delivery_dir / request_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def collect_changed_assets(
        self,
        request_id: str,
        worktree: Path,
        base_commit: str,
        project: dict,
        *,
        repository_name: str = "",
        declared_assets: list[dict[str, Any]] | None = None,
        changed_paths: list[str] | None = None,
    ) -> list[int]:
        ids: list[int] = []
        paths = changed_files(worktree, base_commit) if changed_paths is None else changed_paths
        project = enforce_artifact_policy(project)
        declared = {
            str(item.get("path") or "").replace("\\", "/"): str(item.get("kind") or "")
            for item in declared_assets or []
            if str(item.get("repository") or "").casefold() == repository_name.casefold()
        }
        frozen = {
            item["path"]: item["delivery_sha256"] for item in declared_assets or []
            if item.get("repository") == repository_name and item.get("kind") == "config"
            and item.get("delivery_sha256")
        }
        paths = list(dict.fromkeys([*paths, *declared]))
        existing = {
            (item.get("kind"), item.get("name")): item
            for item in (self.detail_loader(request_id) or {}).get("artifacts", [])
        }
        root = worktree.resolve()
        for relative in paths:
            kind = changed_asset_kind(relative, project, declared_kind=declared.get(relative, ""))
            if not kind:
                continue
            if repository_name and Path(repository_name).name != repository_name:
                raise RuntimeError("交付仓库名称必须是单层目录名")
            delivery_relative = Path(repository_name) / relative if repository_name else Path(relative)
            key = (kind, delivery_relative.as_posix())
            target = self.request_dir(request_id) / kind / delivery_relative
            if relative in frozen:
                # The working file is now the upstream version. Never collect it
                # over a template saved before submission, including on resume.
                if (key not in existing or not target.is_file()
                        or hashlib.sha256(target.read_bytes()).hexdigest() != frozen[relative]):
                    raise RuntimeError(f"已归集的独立配置丢失或内容变化：{key[1]}")
                ids.append(int(existing[key]["id"]))
                continue
            source = (worktree / relative).resolve()
            if not source.is_relative_to(root):
                raise RuntimeError(f"交付文件不能引用仓库外路径：{relative}")
            if not source.is_file():
                continue
            data = source.read_bytes()
            try:
                content = decode_artifact_text(data)
            except ArtifactContentError as exc:
                raise RuntimeError(f"{delivery_relative.as_posix()}：{exc}") from exc
            problem = delivery_script_problem(kind, content)
            if problem:
                raise RuntimeError(f"{delivery_relative.as_posix()}：{problem}")
            target.parent.mkdir(parents=True, exist_ok=True)
            if kind == "config":
                target.write_bytes(configuration_template(content).encode("utf-8"))
            else:
                target.write_bytes(data)
            if key in existing:
                ids.append(int(existing[key]["id"]))
            else:
                artifact_id = self.record(request_id, kind, delivery_relative.as_posix(), str(target))
                existing[key] = {"id": artifact_id}
                ids.append(artifact_id)
        return ids

    def collect_menu_links(
        self, request_id: str, worktree: Path, base_commit: str, *, repository_name: str = "",
        commit: str = "", changed_paths: list[str] | None = None, declarations: list[dict] | None = None,
    ) -> list[int]:
        if changed_paths is not None and not (declarations or any(
            name.lower().endswith((".view.xml", ".html", ".htm")) for name in changed_paths
        )):
            return []
        if commit:
            additions = git(worktree, "-c", "core.quotepath=false", "diff", "--name-only",
                            "--diff-filter=A", base_commit, commit, "--").splitlines()
        else:
            additions = added_files(worktree, base_commit)
        if changed_paths is not None:
            scope = {p.replace("\\", "/") for p in changed_paths}
            additions = [p for p in additions if p in scope]
        paths = resolve_menu_links(repository_name, additions, changed_paths or [], declarations or [])
        if not paths:
            return []
        ids: list[int] = []
        existing = {
            menu_path(item.get("external_url") or item.get("name"))
            for item in (self.detail_loader(request_id) or {}).get("artifacts", [])
            if item.get("kind") == "menu_link"
        }
        for menu_link in paths:
            if menu_link in existing:
                continue
            ids.append(self.record(request_id, "menu_link", menu_link, external_url=menu_link))
            existing.add(menu_link)
        return ids

    def artifact_url(self, artifact: dict) -> str:
        return str(artifact.get("external_url") or f"{self.public_base_url}/api/artifacts/{artifact['id']}")

    def consolidate_sql(self, request_id: str, detail: dict, *, joint: bool = False) -> int | None:
        kind, name = ("joint_sql", JOINT_SQL_BUNDLE_NAME) if joint else ("sql", SQL_BUNDLE_NAME)
        items = detail.get("artifacts") or []
        existing = next((item for item in items if item.get("kind") == kind and item.get("name") == name), None)
        if existing:
            return int(existing["id"])
        scripts = [item for item in visible_delivery_artifacts("", items) if item["kind"] == "sql"]
        if len(scripts) < 2:
            return None
        declarations = (detail.get("quality_gate_result") or {}).get("delivery_assets") or []
        purposes = {f"{item['repository']}/{item['path']}": str(item.get("purpose") or "")
                    for item in declarations if item.get("kind") == "sql"}
        limit = settings.max_artifact_mb * 1024 * 1024
        remaining = limit
        sources = []
        for script in scripts:
            source_name = str(script["name"])
            # The Windows runner has the task's frozen source copy even if the
            # cloud record points at OSS or the backend's filesystem.
            local = (settings.delivery_dir / request_id / "sql" / source_name).resolve()
            source = script
            if local.is_relative_to(settings.delivery_dir.resolve()) and local.is_file():
                source = {**script, "local_path": str(local)}
            try:
                raw = read_artifact_bytes(source, settings.delivery_dir, remaining)
                if len(raw) >= remaining:
                    raise ArtifactContentError("SQL 合并文件超出交付大小限制")
                remaining -= len(raw)
                content = decode_artifact_text(raw).replace("\r\n", "\n").replace("\r", "\n")
            except ArtifactContentError as exc:
                raise RuntimeError(f"无法合并交付 SQL {source_name}：{exc}") from exc
            if problem := delivery_script_problem("sql", content):
                raise RuntimeError(f"{source_name}：{problem}")
            if content.partition("\n")[0] == SQL_BUNDLE_HEADER:
                sources.extend((f"{source_name} / {label}", purpose, sql)
                               for label, purpose, sql in sql_bundle_sections(content))
            else:
                sources.append((source_name, purposes.get(source_name, ""), content))
        bundled = bundle_delivery_sql(sources).encode("utf-8")
        if len(bundled) >= limit:
            raise RuntimeError("SQL 合并文件超出交付大小限制")
        target = self.request_dir(request_id) / name
        target.write_bytes(bundled)
        return self.record(request_id, kind, name, str(target))

    def delivery_manifest_html(self, detail: dict) -> str:
        kind_labels = {
            "package": "安装包",
            "package_note": "构建说明",
            "sql": "SQL 脚本",
            "config": "配置文件",
            "rollback_note": "旧数据回退说明",
            "business_logic_diagram": "业务逻辑图",
            "merge_screenshot": "PR 合并截图",
            "menu_link": "新增菜单链接",
            "license_request": "License 授权申请",
            "release_artifact": "自动发版产物",
            "analysis_report": "问题分析报告",
            "verification_report": "历史实现验证报告",
            "delivery_manifest": "交付校验清单",
        }
        lines: list[str] = []
        items = visible_delivery_artifacts(
                str(detail.get("delivery_mode") or ""),
                detail.get("artifacts", []),
                detail.get("delivery_options"),
        )
        for item in items:
            safe_name = html.escape(str(item.get("name") or "交付产物"))
            label = html.escape(kind_labels.get(str(item.get("kind") or ""), str(item.get("kind") or "交付产物")))
            if item.get("kind") == "menu_link":
                value = f"<code>{safe_name}</code>"
            else:
                url = html.escape(self.artifact_url(item), quote=True)
                value = f'<a href="{url}">{safe_name}</a>'
            lines.append(f"<li><strong>{label}：</strong>{value}</li>")
        if not lines:
            lines.append("<li>本次交付无独立下载产物，请查看 AutoDev 任务记录。</li>")
        console_url = html.escape(f"{self.public_base_url}/", quote=True)
        return (
            "<div><p><strong>AutoDev 自动研发交付</strong></p><ul>"
            + "".join(lines)
            + f'</ul><p><a href="{console_url}">打开 AutoDev 研发控制台</a></p></div>'
        )

    def collect_packages(
        self,
        request_id: str,
        worktree: Path,
        patterns: list[str],
        *,
        artifact_policy: dict[str, Any] | None = None,
    ) -> list[int]:
        ids: list[int] = []
        policy = artifact_policy or {}
        allowed_extensions = PACKAGE_EXTENSIONS.intersection(
            str(item).casefold() for item in policy.get("allowed_package_extensions") or PACKAGE_EXTENSIONS
        )
        forbidden_extensions = {str(item).casefold() for item in policy.get("forbidden_standalone_extensions") or []}
        for pattern in patterns:
            for source in worktree.glob(pattern):
                if not source.is_file():
                    continue
                if not source.resolve().is_relative_to(worktree.resolve()):
                    raise RuntimeError(f"交付包不能引用仓库外文件：{source.name}")
                suffix = source.suffix.casefold()
                if suffix in forbidden_extensions:
                    raise RuntimeError(f"项目禁止把 {suffix} 文件作为独立交付物：{source.name}")
                if suffix not in allowed_extensions:
                    raise RuntimeError(f"交付包 {source.name} 的扩展名不在项目白名单：{', '.join(sorted(allowed_extensions))}")
                if not source.stat().st_size:
                    raise RuntimeError(f"交付包为空，不能作为正式业务系统包：{source.name}")
                relative = source.relative_to(worktree)
                target = self.request_dir(request_id) / "package" / relative.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                ids.append(self.record(request_id, "package", relative.name, str(target)))
        if not ids:
            raise RuntimeError("构建成功，但项目要求的 package_patterns 未匹配到任何正式交付包")
        return ids

    def validate_artifact_policy(self, request_id: str, project: dict[str, Any]) -> list[str]:
        policy = enforce_artifact_policy(project)["artifact_policy"]
        detail = self.detail_loader(request_id) or {}
        visible = visible_delivery_artifacts(
            str(detail.get("delivery_mode") or ""),
            detail.get("artifacts", []),
            detail.get("delivery_options"),
        )
        blockers: list[str] = []
        allowed_kinds = set(policy.get("allowed_user_facing_kinds") or [])
        if allowed_kinds:
            unexpected = sorted({str(item.get("kind") or "") for item in visible if item.get("kind") not in allowed_kinds})
            if unexpected:
                blockers.append("存在项目交付物白名单之外的类型：" + "、".join(unexpected))
        forbidden_extensions = {str(item).casefold() for item in policy.get("forbidden_standalone_extensions") or []}
        forbidden = [
            str(item.get("name") or "")
            for item in visible
            if item.get("kind") == "package" and Path(str(item.get("name") or "")).suffix.casefold() in forbidden_extensions
        ]
        if forbidden:
            blockers.append("存在禁止独立交付的文件：" + "、".join(forbidden))
        if policy.get("require_packages") and not any(item.get("kind") in {"package", "release_artifact"} for item in visible):
            blockers.append("项目要求正式前后端交付包，但当前没有 package 产物")
        return blockers + self.delivery_file_blockers(visible)

    @staticmethod
    def delivery_file_blockers(artifacts: list[dict]) -> list[str]:
        blockers: list[str] = []
        for item in artifacts:
            kind = item.get("kind")
            if kind not in CHANGED_ASSET_KINDS:
                continue
            path = Path(item["local_path"]).resolve() if item.get("local_path") else None
            name = str(item.get("name") or "")
            try:
                data = None
                if path and path.is_relative_to(settings.delivery_dir.resolve()):
                    if not path.is_file() or not path.stat().st_size:
                        blockers.append(f"{name}：交付文件不存在或为空")
                        continue
                    if kind != "config":
                        data = path.read_bytes()
                elif kind != "config" and item.get("external_url"):
                    # An older task may have saved the OSS link before script validation existed.
                    limit = settings.max_artifact_mb * 1024 * 1024
                    data = read_oss_artifact(item["external_url"], limit)
                    if len(data) == limit:
                        blockers.append(f"{name}：交付文件超出核验大小限制")
                        continue
                if data is not None:
                    problem = delivery_script_problem(kind, decode_artifact_text(data))
                    if problem:
                        blockers.append(f"{name}：{problem}")
            except (OSError, ArtifactContentError) as exc:
                blockers.append(f"{name}：无法核验交付文件（{exc}）")
        return blockers

    def create_delivery_validation_manifest(self, request_id: str, detail: dict[str, Any]) -> int:
        existing = next(
            (item for item in detail.get("artifacts", []) if item.get("kind") == "delivery_manifest"),
            None,
        )
        if existing:
            return int(existing["id"])
        request_dir = self.request_dir(request_id)
        checksums = []
        for path in sorted(request_dir.rglob("*")):
            if not path.is_file() or path.name == "delivery-validation-manifest.json":
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            checksums.append(
                {
                    "path": path.relative_to(request_dir).as_posix(),
                    "size_bytes": path.stat().st_size,
                    "sha256": digest,
                }
            )
        manifest = {
            "request_id": request_id,
            "work_item_id": detail.get("work_item_id"),
            "project": detail.get("project_name") or (detail.get("policy_snapshot") or {}).get("name"),
            "generated_at": datetime.now(UTC).isoformat(),
            "repositories": [
                {
                    "name": state.get("name"),
                    "target_branch": state.get("base_branch"),
                    "merge_commit": state.get("merge_commit"),
                    "build_commit": state.get("build_commit") or state.get("commit_hash"),
                }
                for state in detail.get("repository_states") or []
            ],
            "artifact_policy": (detail.get("policy_snapshot") or {}).get("artifact_policy") or {},
            "quality_gate": detail.get("quality_gate_result") or {},
            "files": checksums,
        }
        target = request_dir / "delivery-validation-manifest.json"
        target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return self.record(request_id, "delivery_manifest", target.name, str(target))

    def create_merge_evidence(
        self,
        request_id: str,
        pr: dict,
        pr_url: str,
        *,
        repository_name: str = "",
    ) -> int:
        target_dir = self.request_dir(request_id)
        repository_label = repository_short_name(repository_name or str(pr.get("repository") or "repository"))
        pr_id = str(pr.get("id") or "unknown")
        artifact_name = f"{repository_label} · PR #{pr_id} · 合并截图.png"
        detail = self.detail_loader(request_id) or {}
        for artifact in detail.get("artifacts", []):
            if artifact.get("kind") == "merge_screenshot" and artifact.get("name") == artifact_name:
                return int(artifact["id"])
        slug = re.sub(r"[^a-zA-Z0-9_.-]+", "-", repository_label).strip("-") or "repository"
        image_path = target_dir / f"pr-{pr_id}-merged-{slug}.png"
        if "/demo/" in pr_url:
            self._capture_demo_merge_page(request_id, pr, pr_url, repository_label, image_path)
        else:
            self._capture_real_pr_page(pr, pr_url, image_path)
        if not image_path.is_file() or image_path.stat().st_size == 0:
            raise RuntimeError(f"PR #{pr_id} 浏览器截图未生成")
        return self.record(request_id, "merge_screenshot", artifact_name, str(image_path))

    @staticmethod
    def _capture_real_pr_page(pr: dict, pr_url: str, image_path: Path) -> None:
        if not settings.tfs_pat:
            raise RuntimeError("未配置 TFS_PAT，无法打开真实 PR 页面截图")
        parsed_url = urlsplit(pr_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise RuntimeError(f"PR 地址无效：{pr_url}")
        authorization = base64.b64encode(f":{settings.tfs_pat}".encode("ascii")).decode("ascii")
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="msedge", headless=True)
                context = browser.new_context(
                    viewport={"width": 1920, "height": 1080},
                    device_scale_factor=1,
                    ignore_https_errors=True,
                    locale="zh-CN",
                )
                origin = f"{parsed_url.scheme}://{parsed_url.netloc}"

                def authorize(route, request) -> None:
                    headers = dict(request.headers)
                    headers["authorization"] = f"Basic {authorization}"
                    route.continue_(headers=headers)

                context.route(f"{origin}/**", authorize)
                page = context.new_page()
                response = page.goto(pr_url, wait_until="domcontentloaded", timeout=60_000)
                if response and response.status >= 400:
                    raise RuntimeError(f"TFS PR 页面返回 HTTP {response.status}")
                pr_marker = str(pr.get("id") or "")
                page.wait_for_function(
                    """prId => {
                      const text = document.body?.innerText || '';
                      const merged = text.includes('已完成') || text.includes('完成此拉取请求') || text.includes('Completed');
                      return text.includes(prId) && merged;
                    }""",
                    arg=pr_marker,
                    timeout=45_000,
                )
                page.wait_for_timeout(1_500)
                visible_text = page.locator("body").inner_text(timeout=10_000)
                if pr_marker not in visible_text:
                    raise RuntimeError(f"TFS 页面未显示 PR #{pr_marker}")
                if not any(marker in visible_text for marker in ("已完成", "完成此拉取请求", "Completed")):
                    raise RuntimeError(f"TFS 页面未显示 PR #{pr_marker} 已合并")
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=str(image_path), full_page=False)
                context.close()
                browser.close()
        except Exception as exc:
            image_path.unlink(missing_ok=True)
            raise RuntimeError(f"无法截取真实 TFS PR #{pr.get('id', '')} 页面：{exc}") from exc

    @staticmethod
    def _capture_demo_merge_page(
        request_id: str,
        pr: dict,
        pr_url: str,
        repository_label: str,
        image_path: Path,
    ) -> None:
        completed = pr.get("closed_date") or datetime.now(UTC).isoformat()
        page = f"""<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><style>
        *{{box-sizing:border-box}}body{{margin:0;width:1440px;height:900px;background:#07110e;color:#eef9f2;font-family:'Microsoft YaHei',sans-serif;padding:72px}}
        .seal{{color:#76f7ae;font:700 18px Consolas;letter-spacing:.22em}}h1{{font-size:56px;margin:32px 0 12px}}.sub{{color:#9fb6aa;font-size:20px}}
        .card{{margin-top:56px;border:1px solid #28493b;background:#0b1b15;padding:38px 44px;box-shadow:16px 16px 0 #102e22}}
        .row{{display:grid;grid-template-columns:220px 1fr;padding:17px 0;border-bottom:1px solid #1d382d;font-size:20px}}.row:last-child{{border:0}}
        .key{{color:#87aa99}}.ok{{display:inline-block;color:#06150e;background:#76f7ae;padding:7px 14px;font-weight:700}}
        .foot{{position:absolute;bottom:64px;color:#6f8f80;font:16px Consolas}}
        </style></head><body><div class='seal'>AutoDev / MERGE SCREENSHOT</div><h1>代码合并完成</h1><div class='sub'>演示环境中的 Pull Request 已完成</div>
        <div class='card'><div class='row'><div class='key'>状态</div><div><span class='ok'>COMPLETED</span></div></div>
        <div class='row'><div class='key'>PR</div><div>#{html.escape(str(pr.get('id','')))} · {html.escape(pr.get('title',''))}</div></div>
        <div class='row'><div class='key'>代码仓库</div><div>{html.escape(repository_label)}</div></div>
        <div class='row'><div class='key'>合并方向</div><div>{html.escape(pr.get('source_branch',''))} → {html.escape(pr.get('target_branch',''))}</div></div>
        <div class='row'><div class='key'>Merge commit</div><div>{html.escape(pr.get('merge_commit') or '—')}</div></div>
        <div class='row'><div class='key'>完成时间</div><div>{html.escape(completed)}</div></div></div>
        <div class='foot'>{html.escape(pr_url)} · 任务 {html.escape(request_id)}</div></body></html>"""
        html_path = image_path.with_suffix(".html")
        html_path.write_text(page, encoding="utf-8")
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="msedge", headless=True)
                page_obj = browser.new_page(viewport={"width": 1440, "height": 900})
                page_obj.goto(html_path.as_uri())
                page_obj.screenshot(path=str(image_path), full_page=True)
                browser.close()
        except Exception as exc:
            image_path.unlink(missing_ok=True)
            raise RuntimeError(f"无法生成演示 PR #{pr.get('id', '')} 合并截图：{exc}") from exc


class Mailer:
    def configured(self) -> bool:
        return bool(settings.smtp_host and settings.smtp_from)

    def sender_address(self) -> Address:
        return Address(display_name=settings.smtp_from_name or "AutoDev · 自主研发交付", addr_spec=settings.smtp_from)

    @staticmethod
    def _deduplicate_emails(values: Iterable[str]) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for value in values:
            email = str(value or "").strip()
            key = email.casefold()
            if email and key not in seen:
                result.append(email)
                seen.add(key)
        return result

    def admin_copy_recipients(self, primary_recipients: Iterable[str]) -> list[str]:
        primary = {str(value).strip().casefold() for value in primary_recipients if str(value).strip()}
        configured = re.split(r"[,;]", settings.task_admin_email)
        return [email for email in self._deduplicate_emails(configured) if email.casefold() not in primary]

    def delivery_subject(
        self,
        detail: dict,
        *,
        action_required: bool = False,
        terminal_status: str | None = None,
    ) -> str:
        analysis_task = detail.get("task_type") == TaskType.ANALYSIS.value
        terminal_labels = {
            "failed": "分析失败" if analysis_task else "执行失败",
            "cancelled": "任务已取消",
            "rejected": "准入驳回",
        }
        waiting_input = action_required and detail.get("status") == RunStatus.WAITING_INPUT.value
        waiting_approval = action_required and detail.get("status") == RunStatus.WAITING_APPROVAL.value
        status = terminal_labels.get(terminal_status) or (
            "待补充" if waiting_input else (
                "待确认" if waiting_approval else (
                    "待审核" if action_required else ("分析完成" if analysis_task else "已交付")
                )
            )
        )
        title = str(detail.get("title") or "研发任务").strip()[:80]
        return f"【AutoDev · {status}】TFS #{detail['work_item_id']}｜{title}"

    def build_message(
        self, *, to: list[str], subject: str, html_body: str, attachments: list[Path] | None = None,
        include_admin_copy: bool = True, inline_images: dict[str, Path] | None = None, text_body: str = "",
    ) -> EmailMessage:
        recipients = self._deduplicate_emails(to)
        if not recipients:
            raise RuntimeError("邮件没有收件人")
        admin_copies = self.admin_copy_recipients(recipients) if include_admin_copy else []
        message = EmailMessage()
        message["From"] = self.sender_address()
        message["To"] = ", ".join(recipients)
        if admin_copies:
            message["Cc"] = ", ".join(admin_copies)
        message["Subject"] = subject
        message["Date"] = format_rfc_datetime(datetime.now(timezone(timedelta(hours=8))))
        message["Message-ID"] = make_msgid(domain=settings.smtp_from.rsplit("@", 1)[-1])
        message["Auto-Submitted"] = "auto-generated"
        message.set_content(text_body or
            "AutoDev 自主研发交付通知。请使用支持 HTML 的邮件客户端查看需求说明、代码信息和交付产物。"
        )
        message.add_alternative(html_body, subtype="html")
        html_part = message.get_payload()[-1]
        if f"cid:{BRAND_MARK_CID}" in html_body and BRAND_MARK_PATH.is_file():
            html_part.add_related(
                BRAND_MARK_PATH.read_bytes(),
                maintype="image",
                subtype="png",
                cid=f"<{BRAND_MARK_CID}>",
                filename=BRAND_MARK_PATH.name,
                disposition="inline",
            )
        for cid, path in (inline_images or {}).items():
            mime, _ = mimetypes.guess_type(path.name)
            if not mime or not mime.startswith("image/") or not path.is_file() or path.stat().st_size > 10 * 1024 * 1024:
                raise ValueError("邮件内嵌图片不可读取或超出容量限制")
            html_part.add_related(path.read_bytes(), maintype="image", subtype=mime.split("/", 1)[1],
                                  cid=f"<{cid}>", filename=path.name, disposition="inline")
        for path in attachments or []:
            if not path.exists() or path.stat().st_size > 10 * 1024 * 1024:
                continue
            mime, _ = mimetypes.guess_type(path.name)
            maintype, subtype = (mime or "application/octet-stream").split("/", 1)
            message.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name)
        return message

    def send(
        self, *, to: list[str], subject: str, html_body: str, attachments: list[Path] | None = None,
        include_admin_copy: bool = True, inline_images: dict[str, Path] | None = None, text_body: str = "",
    ) -> None:
        if not self.configured():
            raise RuntimeError("未配置 SMTP_HOST/SMTP_FROM")
        message = self.build_message(to=to, subject=subject, html_body=html_body, attachments=attachments,
                                     include_admin_copy=include_admin_copy, inline_images=inline_images, text_body=text_body)
        use_smtps = settings.smtp_protocol == "smtps" or settings.smtp_port == 465
        if use_smtps:
            smtp_client = smtplib.SMTP_SSL(
                settings.smtp_host,
                settings.smtp_port,
                timeout=30,
                context=ssl.create_default_context(),
            )
        else:
            smtp_client = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30)
        with smtp_client as smtp:
            if settings.smtp_starttls and not use_smtps:
                smtp.starttls(context=ssl.create_default_context())
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password)
            refused = smtp.send_message(message)
            if inline_images and refused:
                raise RuntimeError("邮件服务器只接受了部分收件人")

    def task_started_mail(self, detail: dict, *, target_kind: str) -> dict[str, str]:
        work_item_id = detail["work_item_id"]
        title = " ".join(str(detail.get("title") or "").split())
        subject = f"【AutoDev · 研发已发起】TFS #{work_item_id}｜{title[:80] or '研发任务'}"
        link = f"{settings.public_base_url}/?{urlencode({target_kind: detail['id']})}"
        fields = (
            ("发起人", detail["actor_name"]),
            ("所属项目", detail["project_name"]),
            ("发起时间", _format_mail_datetime(detail["created_at"])),
        )
        cells = "".join(
            f'''<td class="email-meta-cell" width="33.33%" style="padding:10px 12px;border-right:1px solid #c9d8d2">
              <div style="color:#607d85;font-size:10px">{label}</div>
              <div style="margin-top:3px;color:#082c30;font-size:13px;font-weight:700;overflow-wrap:anywhere">{html.escape(value)}</div>
            </td>'''
            for label, value in fields
        )
        content = f"""
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:16px;border:1px solid #c9d8d2;background:#edf3ee"><tr>{cells}</tr></table>
      <a href="{html.escape(link, quote=True)}" style="display:inline-block;padding:9px 13px;background:#ff582c;border-radius:6px;color:#ffffff;text-decoration:none;font-size:13px;font-weight:700">查看任务详情 →</a>
"""
        return {
            "subject": subject,
            "html_body": self._branded_html(
                work_item_id=work_item_id, title=title or "研发任务", status_label="研发任务已发起",
                status_color="#257e65", signal_label="DEVELOPMENT START", content=content,
            ),
            "text_body": "\n".join([subject, "", *(f"{label} {value}" for label, value in fields),
                                    "", "查看任务详情", link]),
        }

    def delivery_html(
        self,
        detail: dict,
        *,
        action_required: bool = False,
        terminal_status: str | None = None,
    ) -> str:
        analysis_task = detail.get("task_type") == TaskType.ANALYSIS.value
        mode = (
            "问题分析"
            if analysis_task
            else (
            f"多项目联合交付（{len(detail.get('joint_children') or [])} 个项目）"
            if detail.get("joint_children")
            else DELIVERY_MODE_LABELS[DeliveryMode(detail["delivery_mode"])]
            )
        )
        started_at = detail.get("started_at") or detail["created_at"]
        end_at = detail.get("completed_at") or datetime.now(UTC).isoformat()
        terminal_labels = {
            "failed": "问题分析失败" if analysis_task else "研发执行失败",
            "cancelled": "分析任务已取消" if analysis_task else "研发任务已取消",
            "rejected": "问题准入驳回" if analysis_task else "需求准入驳回",
        }
        terminal_colors = {"failed": "#bf3e34", "cancelled": "#607d85", "rejected": "#b37418"}
        waiting_input = action_required and detail.get("status") == RunStatus.WAITING_INPUT.value
        waiting_approval = action_required and detail.get("status") == RunStatus.WAITING_APPROVAL.value
        status_label = terminal_labels.get(terminal_status) or (
            ("等待补充分析信息" if analysis_task else "等待补充研发信息")
            if waiting_input
            else ("等待风险确认" if waiting_approval else (
                "等待代码合并" if action_required else ("问题分析完成" if analysis_task else "研发交付完成")
            ))
        )
        status_color = terminal_colors.get(terminal_status) or (
            "#b37418" if waiting_input or waiting_approval else ("#257e65" if action_required else "#ff582c")
        )
        terminal = terminal_status in terminal_labels

        def safe_text(value: object, fallback: str = "—", limit: int = 4000) -> str:
            text = str(value or fallback)[:limit]
            return html.escape(text).replace("\n", "<br>")

        try:
            duration_seconds = detail.get("duration_seconds")
            if duration_seconds is None:
                duration_seconds = max(0, int((_parse_mail_datetime(end_at) - _parse_mail_datetime(started_at)).total_seconds()))
            duration_parts = []
            days, remainder = divmod(duration_seconds, 86400)
            hours, remainder = divmod(remainder, 3600)
            minutes, seconds = divmod(remainder, 60)
            if days:
                duration_parts.append(f"{days} 天")
            if hours:
                duration_parts.append(f"{hours} 小时")
            if minutes:
                duration_parts.append(f"{minutes} 分")
            if seconds or not duration_parts:
                duration_parts.append(f"{seconds} 秒")
            duration_text = " ".join(duration_parts)
        except (ValueError, TypeError):
            duration_text = "—"

        kind_labels = {
            "package": "安装包",
            "package_note": "构建说明",
            "sql": "SQL 脚本",
            "config": "配置文件",
            "rollback_note": "旧数据回退说明",
            "business_logic_diagram": "业务逻辑图",
            "merge_screenshot": "合并截图",
            "menu_link": "新增菜单链接",
            "license_request": "License 授权申请",
            "release_artifact": "自动发版产物",
            "analysis_report": "问题分析报告",
        }
        artifact_lines = []
        deliverable_items = visible_delivery_artifacts(
                str(detail.get("delivery_mode") or ""),
                detail.get("artifacts", []),
                detail.get("delivery_options"),
        )
        for item in deliverable_items:
            artifact_url = item.get("external_url") or f"{settings.public_base_url}/api/artifacts/{item['id']}"
            kind = kind_labels.get(item.get("kind"), item.get("kind") or "交付文件")
            action_label = (
                "下载截图"
                if item.get("kind") == "merge_screenshot"
                else (
                    "打开申请"
                    if item.get("kind") == "license_request"
                    else (
                        "查看发版产物"
                        if item.get("kind") == "release_artifact"
                        else ("下载报告" if item.get("kind") == "analysis_report" else "下载产物")
                    )
                )
            )
            if item.get("kind") == "menu_link":
                artifact_lines.append(
                    f"""<tr><td style="padding:0 0 7px 0"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #c9d8d2;background:#f5f8f1"><tr><td width="42" align="center" style="padding:10px 6px;color:#b37418;font:700 16px Consolas,'Courier New',monospace">↗</td><td style="padding:9px 12px"><div style="font-size:13px;font-weight:700;color:#082c30;word-break:break-all">{safe_text(item.get('name'))}</div><div style="margin-top:2px;color:#607d85;font-size:11px;letter-spacing:.04em">{safe_text(kind)}</div></td></tr></table></td></tr>"""
                )
                continue
            artifact_lines.append(
                f"""<tr><td style="padding:0 0 7px 0">
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #c9d8d2;background:#f5f8f1">
                  <tr>
                    <td width="42" align="center" style="padding:10px 6px;color:#257e65;font:700 16px Consolas,'Courier New',monospace">↘</td>
                    <td style="padding:9px 7px">
                      <div style="font-size:13px;font-weight:700;color:#082c30;word-break:break-all">{safe_text(item.get('name'))}</div>
                      <div style="margin-top:2px;color:#607d85;font-size:11px;letter-spacing:.04em">{safe_text(kind)}</div>
                    </td>
                    <td class="email-file-action" width="94" align="right" style="padding:9px 12px 9px 7px">
                      <a href="{html.escape(artifact_url, quote=True)}" style="display:inline-block;padding:8px 11px;border-radius:6px;background:#257e65;color:#ffffff;text-decoration:none;font-size:12px;font-weight:700;white-space:nowrap">{action_label}</a>
                    </td>
                  </tr>
                </table></td></tr>"""
            )
        artifacts = "".join(artifact_lines) or """<tr><td style="padding:11px;border:1px dashed #c9d8d2;color:#607d85;text-align:center;font-size:13px">当前阶段暂无可下载产物</td></tr>"""
        expiry_note = (
            f"<span style=\"color:#d74419;font-size:11px;font-weight:400;letter-spacing:0\">OSS 下载链接 {settings.oss_retention_days} 天内有效</span>"
            if any(item.get("external_url") and "aliyuncs.com" in item["external_url"] for item in deliverable_items)
            else ""
        )
        pr_url = str(detail.get("pr_url") or "")
        pr_value = (
            f"<a href=\"{html.escape(pr_url, quote=True)}\" style=\"color:#257e65;text-decoration:underline;word-break:break-all\">{html.escape(pr_url)}</a>"
            if pr_url else ("尚未提交 PR" if waiting_approval or waiting_input else "无需 PR")
        )
        console_url = html.escape(settings.public_base_url, quote=True)
        action = ""
        if waiting_input:
            request_rows = []
            for index, item in enumerate(detail.get("supplement_requests") or [], 1):
                if not isinstance(item, dict):
                    continue
                required = "必填" if item.get("required", True) else "可选"
                reason = safe_text(item.get("reason"), "继续可靠研发所需")
                suggestion = safe_text(item.get("suggested_answer"), "请按实际业务口径说明")
                request_rows.append(
                    f"""<tr><td style="padding:10px 12px;border-bottom:1px solid #d3dec7">
                    <div style="color:#082c30;font-size:13px;font-weight:700">{index}. {safe_text(item.get('question'))}</div>
                    <div style="margin-top:4px;color:#607d85;font-size:12px;line-height:1.55">原因：{reason}</div>
                    <div style="margin-top:2px;color:#906516;font-size:12px;line-height:1.55">填写提示：{suggestion} · {required}</div>
                    </td></tr>"""
                )
            questions = "".join(request_rows) or """<tr><td style="padding:10px 12px;color:#607d85;font-size:13px">请登录平台查看待补充事项。</td></tr>"""
            action = f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 14px;background:#fff5df;border-left:4px solid #b37418">
              <tr><td style="padding:12px 13px 7px;color:#607d85;font-size:13px;line-height:1.55"><b style="display:block;color:#082c30;font-size:14px">需要补充关键信息后继续研发</b>DevCore 已完成当前分析，任务已安全暂停，不计入本机并发占用。</td></tr>
              <tr><td style="padding:0 13px 11px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #d3dec7;background:#fffefb">{questions}</table></td></tr>
              <tr><td style="padding:0 13px 13px"><a href="{console_url}" style="display:inline-block;padding:8px 12px;background:#ff582c;border-radius:6px;color:#ffffff;text-decoration:none;font-size:13px;font-weight:700">登录 AutoDev 补充并继续 →</a></td></tr>
            </table>"""
        elif waiting_approval:
            blocker = summarize_blocker(detail)
            reason = safe_text(blocker["reason"], limit=3000)
            decision_required = safe_text(blocker["decision_required"], limit=3000)
            decision_row = (f'<tr><td style="padding:12px 14px">需要你判断</td><td style="padding:12px 14px;line-height:1.7">{decision_required}</td></tr>' if blocker["decision_required"] else '')
            blocked_title = "任务已暂停，等待你的判断" if blocker["decision_required"] else "普通技术问题无需人工审批"
            action = f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 14px;border:1px solid #082c30;background:#fffefb">
              <tr><td colspan="2" style="padding:12px 14px;background:#e3f1e7;color:#082c30"><span style="display:block;color:#ff582c;font:700 9px Consolas,'Courier New',monospace;letter-spacing:.16em">RECOVERY / RISK SUMMARY</span><b style="display:block;margin-top:4px;font-size:15px">{blocked_title}</b></td></tr>
              <tr><td width="118" valign="top" style="padding:12px 10px 12px 14px;border-bottom:1px solid #d3dec7;color:#d74419;font-size:12px;font-weight:700">为什么阻塞</td><td valign="top" style="padding:12px 14px 12px 10px;border-bottom:1px solid #d3dec7;color:#35565a;font-size:13px;line-height:1.7">{reason}</td></tr>
              {decision_row}
              <tr><td colspan="2" style="padding:0 14px 14px"><a href="{console_url}" style="display:inline-block;padding:8px 12px;background:#ff582c;border-radius:6px;color:#ffffff;text-decoration:none;font-size:13px;font-weight:700">打开 AutoDev 继续执行 →</a></td></tr>
            </table>"""
        elif action_required:
            permission_notice = detail.get("review_permission_only")
            review_items = [
                {
                    "repository": state.get("repository_short_name") or repository_short_name(state.get("name", "")),
                    "pr_id": state.get("pr_id"),
                    "pr_url": state.get("pr_url"),
                    "reason": (state.get("pr_validation") or {}).get("review_permission_error") if permission_notice else "",
                }
                for state in detail.get("repository_states", [])
                if state.get("pr_url") and state.get("status") != "completed"
            ]
            if not review_items and pr_url:
                review_items = [{"repository": "主仓库", "pr_id": detail.get("pr_id"), "pr_url": pr_url}]
            review_links = "".join(
                f"<a href=\"{html.escape(str(item['pr_url']), quote=True)}\" style=\"display:inline-block;margin:7px 7px 0 0;padding:7px 10px;background:#257e65;color:#ffffff;text-decoration:none;font-weight:700;font-size:12px;white-space:nowrap\">{safe_text(item['repository'])} · PR #{safe_text(item['pr_id'])} →</a>"
                + (f"<div style=\"margin-top:4px;font-size:12px\">{safe_text(item['reason'], limit=300)}</div>"
                   if item.get("reason") else "")
                for item in review_items
            )
            guidance = ("请联系有权限的同事审核并合并以下 PR。合并后 AutoDev 将继续发版和交付。"
                        if permission_notice else "请逐个联系有权限的同事审核并合并以下 PR；AutoDev 将持续检测。")
            action = f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 14px;background:#e3f1e7;border-left:4px solid #257e65">
              <tr><td style="padding:11px 13px;color:#355e56;font-size:13px;line-height:1.55"><b style="display:block;color:#082c30;font-size:13px">需要项目经理协同处理：</b> {guidance}<div>{review_links}</div></td></tr>
            </table>"""
        elif terminal:
            reason = safe_text(detail.get("error_message"), "任务已终止，暂无更多错误说明。", limit=3000)
            action = f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 14px;background:#fff0eb;border-left:4px solid {status_color}">
              <tr><td style="padding:11px 13px;color:#763f3c;font-size:13px;line-height:1.65"><b style="display:block;margin-bottom:3px;color:#082c30;font-size:13px">终止原因 / TERMINATION REASON</b>{reason}</td></tr>
            </table>"""

        if not action_required and not terminal:
            acceptance_url = html.escape(
                f"{settings.public_base_url.rstrip('/')}/?request={detail.get('id', '')}&acceptance=1", quote=True
            )
            action += f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 14px;background:#fff5df;border-left:4px solid #b37418">
              <tr><td style="padding:13px 14px;color:#35565a;font-size:13px;line-height:1.7"><b style="display:block;color:#082c30;font-size:14px">交付完成后，请提出人确认验证结果</b>
              只需选择验证通过或不通过；不通过时可选填具体需求项或说明。系统自动关联本次交付，无需填写版本、环境，也无需提供真实截图。反馈会保留在项目经验中；需要时可继续发起关联返修。
              <div style="margin-top:10px"><a href="{acceptance_url}" style="display:inline-block;padding:9px 13px;background:#ff582c;border-radius:6px;color:#ffffff;text-decoration:none;font-weight:700">确认验收结果 →</a></div>
              </td></tr></table>"""

        completed_text = _format_mail_datetime(detail.get("completed_at"), "进行中")
        signal_label = "TERMINAL SIGNAL" if terminal else (
            "INPUT SIGNAL" if waiting_input else ("DECISION SIGNAL" if waiting_approval else "DELIVERY SIGNAL")
        )
        duration_label = "任务耗时" if terminal else (
            "当前耗时" if action_required else ("分析耗时" if analysis_task else "开发耗时")
        )
        notes_label = "执行摘要 / EXECUTION NOTES" if terminal else (
            ("当前分析结论 / CURRENT CONCLUSION" if analysis_task else "当前研发结论 / CURRENT CONCLUSION")
            if waiting_input else ("分析结论 / ANALYSIS CONCLUSION" if analysis_task else "开发说明 / DEVELOPMENT NOTES")
        )
        notes_value = detail.get("result_summary") or ("任务在完成前终止，请查看上方终止原因及研发控制台中的执行记录。" if terminal else "—")
        artifact_heading = "已有产物 / AVAILABLE FILES" if terminal else (
            "当前产物 / CURRENT FILES" if waiting_input else (
                "分析报告 / ANALYSIS REPORT" if analysis_task else "交付产物 / DELIVERABLES"
            )
        )
        code_section = ""
        if not action_required and not analysis_task:
            if detail.get("joint_children"):
                child_rows = "".join(
                    f"""<tr><td style="padding:8px 10px;border-bottom:1px solid #c9d8d2;color:#082c30;font-size:12px;font-weight:700">{safe_text(child.get('project_name'))}</td><td style="padding:8px 10px;border-bottom:1px solid #c9d8d2;color:#607d85;font-size:12px">{safe_text(STATUS_LABELS.get(RunStatus(child.get('status')), child.get('status')))}</td><td style="padding:8px 10px;border-bottom:1px solid #c9d8d2;color:#607d85;font-size:12px">{len([state for state in child.get('repository_states', []) if state.get('pr_id')])} 个 PR</td></tr>"""
                    for child in detail["joint_children"]
                )
                code_section = f"""<div style="margin-bottom:5px;color:#607d85;font:700 9px Consolas,'Courier New',monospace;letter-spacing:.1em">联合项目 / JOINT DELIVERY</div>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px;border:1px solid #c9d8d2;background:#f5f8f1">{child_rows}</table>"""
            else:
                code_section = f"""<div style="margin-bottom:5px;color:#607d85;font:700 9px Consolas,'Courier New',monospace;letter-spacing:.1em">代码信息 / CODE DELIVERY</div>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px;border:1px solid #c9d8d2;background:#f5f8f1">
        <tr>
          <td width="38%" valign="top" style="padding:9px 11px;border-right:1px solid #c9d8d2"><div style="color:#607d85;font-size:10px">分支</div><div style="margin-top:3px;color:#082c30;font:11px Consolas,'Courier New',monospace;word-break:break-all">{safe_text(detail.get('branch_name'))}</div></td>
          <td width="38%" valign="top" style="padding:9px 11px;border-right:1px solid #c9d8d2"><div style="color:#607d85;font-size:10px">提交</div><div style="margin-top:3px;color:#082c30;font:11px Consolas,'Courier New',monospace;word-break:break-all">{safe_text(detail.get('commit_hash'))}</div></td>
          <td width="24%" valign="top" style="padding:9px 11px"><div style="color:#607d85;font-size:10px">PR</div><div style="margin-top:3px;color:#082c30;font-size:12px;word-break:break-all">{pr_value}</div></td>
        </tr>
      </table>"""
        from .deployment_links import services_for_request,safe_url
        services=services_for_request(detail) if detail.get('joint_children') or 'deployment_services' not in detail else detail['deployment_services']
        service_rows=[]
        for service in services:
            url=safe_url(service.get('url'))
            if not url:continue
            warning=f'<div style="margin-top:7px;color:#a36412;font-size:12px">{safe_text(service["warning"])}</div>' if service.get('warning') else ''
            release_url=safe_url(service.get('release_url'))
            release_link=f'<a href="{html.escape(release_url,quote=True)}" style="color:#607d85">查看发布记录 ↗</a>' if release_url else ''
            auth_url=safe_url(service.get('auth_url'))
            auth_link=f'<a href="{html.escape(auth_url,quote=True)}" style="color:#607d85">认证入口 ↗</a>' if auth_url else ''
            environment=f" · {safe_text(service['environment'])}" if service.get('environment') else ''
            notice=service.get('notice') or '本次部署进度和服务就绪未验证，请在可访问该内网地址的网络中打开。'
            service_rows.append(f'''<tr><td style="padding:13px 15px;border:1px solid #c9d8d2;border-radius:8px;background:#f5f8f1"><b style="color:#082c30;font-size:14px">{safe_text(service.get('project_name'))}{environment}</b><a href="{html.escape(url,quote=True)}" style="display:block;margin-top:8px;color:#257e65;font-size:14px;font-weight:700;word-break:break-all">{html.escape(url)} ↗</a><div style="margin-top:9px;font-size:11px;color:#607d85">Build #{safe_text(service.get('build_id'))} · {auth_link} {release_link}</div>{warning}<p style="margin:9px 0 0;color:#607d85;font-size:12px;line-height:1.7">{safe_text(notice)}</p></td></tr>''')
        deployment_section=('''<div style="margin-top:18px;margin-bottom:9px;color:#082c30;font-size:15px;font-weight:700">自动部署服务入口</div><table role="presentation" width="100%" cellpadding="0" cellspacing="0">'''+''.join(service_rows)+'''</table>''') if service_rows else ''
        content = f"""
      {action}
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px;border:1px solid #c9d8d2;background:#edf3ee">
        <tr>
          <td class="email-meta-cell" width="25%" style="padding:10px 12px;border-right:1px solid #c9d8d2"><div style="color:#607d85;font-size:10px">项目</div><div style="margin-top:3px;color:#082c30;font-size:13px;font-weight:700">{safe_text(detail.get('project_name'))}</div></td>
          <td class="email-meta-cell" width="25%" style="padding:10px 12px;border-right:1px solid #c9d8d2"><div style="color:#607d85;font-size:10px">交付方式</div><div style="margin-top:3px;color:#082c30;font-size:13px;font-weight:700">{safe_text(mode)}</div></td>
          <td class="email-meta-cell" width="25%" style="padding:10px 12px;border-right:1px solid #c9d8d2"><div style="color:#607d85;font-size:10px">提交人</div><div style="margin-top:3px;color:#082c30;font-size:13px;font-weight:700">{safe_text(detail.get('requester_name'))}</div></td>
          <td class="email-meta-cell" width="25%" style="padding:10px 12px"><div style="color:#607d85;font-size:10px">{duration_label}</div><div style="margin-top:3px;color:#257e65;font-size:13px;font-weight:700">{safe_text(duration_text)}</div></td>
        </tr>
      </table>

      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px"><tr>
        <td class="email-copy-cell" width="50%" valign="top" style="padding-right:6px"><div style="margin-bottom:5px;color:#607d85;font:700 9px Consolas,'Courier New',monospace;letter-spacing:.1em">需求说明 / BRIEF</div><div style="padding:10px 12px;background:#edf3ee;border-left:3px solid #257e65;color:#35565a;font-size:13px;line-height:1.6">{safe_text(detail.get('requirement_summary'), limit=2000)}</div></td>
        <td class="email-copy-cell" width="50%" valign="top" style="padding-left:6px"><div style="margin-bottom:5px;color:#607d85;font:700 9px Consolas,'Courier New',monospace;letter-spacing:.1em">{notes_label}</div><div style="padding:10px 12px;background:#edf3ee;border-left:3px solid {status_color};color:#35565a;font-size:13px;line-height:1.6">{safe_text(notes_value)}</div></td>
      </tr></table>

      {code_section}

      <div style="margin-bottom:5px;color:#607d85;font:700 9px Consolas,'Courier New',monospace;letter-spacing:.1em">时间记录 / TIMELINE</div>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:18px;border:1px solid #c9d8d2;border-radius:8px;background:#edf3ee;color:#082c30">
        <tr>
          <td class="email-time-cell" width="33.33%" style="padding:10px 12px;border-right:1px solid #c9d8d2"><div style="color:#607d85;font-size:10px">提交时间</div><b style="display:block;margin-top:3px;font-size:12px;overflow-wrap:anywhere">{_format_mail_datetime(detail.get('created_at'))}</b></td>
          <td class="email-time-cell" width="33.33%" style="padding:10px 12px;border-right:1px solid #c9d8d2"><div style="color:#607d85;font-size:10px">开始时间</div><b style="display:block;margin-top:3px;font-size:12px;overflow-wrap:anywhere">{_format_mail_datetime(started_at)}</b></td>
          <td class="email-time-cell" width="33.33%" style="padding:10px 12px"><div style="color:#607d85;font-size:10px">完成时间</div><b style="display:block;margin-top:3px;font-size:12px;color:{status_color};overflow-wrap:anywhere">{completed_text}</b></td>
        </tr>
      </table>

      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:5px"><tr><td style="color:#607d85;font:700 9px Consolas,'Courier New',monospace;letter-spacing:.1em">{artifact_heading}</td><td align="right">{expiry_note}</td></tr></table>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0">{artifacts}</table>
      {deployment_section}
"""
        return self._branded_html(
            work_item_id=detail["work_item_id"], title=detail.get("title"), status_label=status_label,
            status_color=status_color, signal_label=signal_label, content=content,
        )

    def system_release_mail(self, detail: dict) -> dict[str, str]:
        from .deployment_links import safe_url

        targets = detail.get("targets") or [detail]
        multiple = len(targets) > 1
        label, color = {
            "succeeded": ("发版成功", "#257e65"),
            "failed": ("发版失败", "#bf3e34"),
            "interrupted": ("发版待核对", "#94611d"),
        }[detail["status"]]
        if multiple:
            delivered = sum(target["status"] == "succeeded" for target in targets)
            label = "发版完成" if delivered == len(targets) else "发版结果"
            color = "#257e65" if delivered == len(targets) else "#94611d"
        title = f"{len(targets)} 项系统发版" if multiple else " · ".join(
            part for part in (" ".join(detail["project_name"].split()), targets[0].get("component")) if part
        )
        subject = f"【AutoDev · {label}】{title}"
        link = f"{settings.public_base_url}/?{urlencode({'release': detail['id']})}"
        fields = [
            ("发起人", detail["actor_name"]),
            ("来源分支", "、".join(detail["branches"]) or "—"),
            ("结束时间", _format_mail_datetime(max(target["completed_at"] or "" for target in targets))),
        ]
        if multiple:
            fields[1] = ("已交付", f"{delivered}/{len(targets)}")
        elif detail["error_message"]:
            fields.append(("结果", detail["error_message"]))
        rows = "".join(
            f'<tr><th align="left" valign="top" style="padding:6px 12px 6px 0;white-space:nowrap">'
            f'{html.escape(key)}</th><td style="padding:6px 0;overflow-wrap:anywhere">{html.escape(value)}</td></tr>'
            for key, value in fields
        )
        links_html = []
        links_text = []
        for target in targets:
            name = " · ".join(part for part in (target["project_name"], target.get("component")) if part)
            status = {"succeeded": "已发包", "failed": "发版失败", "interrupted": "待核对"}[target["status"]]
            deployment = target.get("deployment") or {}
            messages = [target["error_message"]] if multiple and target["error_message"] else []
            if deployment.get("status") == "failed":
                messages.append("部署失败 · " + deployment.get("message", ""))
            elif deployment.get("message"):
                messages.append(deployment["message"])
            hrefs = []
            for asset in target.get("packages") or []:
                hrefs.append((f"OSS 下载（7 天） · {asset['name']}", asset["url"]))
            for build in target.get("builds") or []:
                if build.get("artifacts_url"):
                    hrefs.append((f"TFS 管道产物 · Build #{build['id']}", build["artifacts_url"]))
            if multiple or hrefs or messages:
                headline = f"{name} · {status}"
                links_text.extend(["", headline, *messages])
                links_html.append(f'<p style="margin:10px 0 4px"><strong>{html.escape(headline)}</strong></p>')
                links_html.extend(f'<div>{html.escape(message)}</div>' for message in messages)
                for caption, url in hrefs:
                    safe = safe_url(url)
                    if safe:
                        links_html.append(f'<div><a href="{html.escape(safe, quote=True)}">{html.escape(caption)}</a></div>')
                        links_text.append(f"{caption} {safe}")
        content = (
            f'<table role="presentation" width="100%" style="margin-bottom:16px">{rows}</table>'
            + "".join(links_html) +
            f'<a href="{html.escape(link, quote=True)}" '
            'style="display:inline-block;margin-top:10px;padding:9px 13px;background:#d83e1c;border-radius:6px;color:#fff;'
            'text-decoration:none;font-weight:700">查看发版详情 →</a>'
        )
        return {
            "subject": subject,
            "html_body": self._branded_html(
                work_item_id=None, title=title, status_label=label,
                status_color=color, signal_label="系统发版", content=content,
            ),
            "text_body": "\n".join([subject, "", *(f"{key} {value}" for key, value in fields), *links_text, "", link]),
        }

    @staticmethod
    def _branded_html(*, work_item_id: int | None, title: str | None, status_label: str,
                      status_color: str, signal_label: str, content: str, heading: str = "",
                      mobile_styles: str = "") -> str:
        safe_title = html.escape(str(title or "—")[:4000]).replace("\n", "<br>")
        ticket = f"TFS #{html.escape(str(work_item_id))}" if work_item_id is not None else ""
        ticket_cell = (
            '<td class="email-ticket" width="110" align="right" valign="top"><span style="display:inline-block;padding:7px 10px;'
            'border:1px solid #bdd3c6;background:#fffefb;border-radius:20px;color:#355e56;'
            f'font:700 10px Consolas,\'Courier New\',monospace">{ticket}</span></td>'
        ) if ticket else ""
        heading_size = 12 if heading else 9
        heading = html.escape(heading) or ("需求 / REQUIREMENT" if ticket else "发布系统")
        preview = " · ".join(part for part in (ticket, safe_title, html.escape(status_label)) if part)
        status = html.escape(status_label)
        console_url = html.escape(settings.public_base_url, quote=True)
        return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{status}</title>
<style>
@media only screen and (max-width:600px) {{
  .email-shell {{width:100%!important;}}
  .email-body {{padding:20px 16px!important;}}
  .email-header {{padding:18px 16px!important;}}
  .email-mark {{display:none!important;}}
  .email-meta-cell,.email-time-cell {{display:block!important;width:auto!important;border-right:0!important;}}
  .email-copy-cell {{display:block!important;width:100%!important;padding:0 0 14px!important;}}
  .email-file-name {{overflow-wrap:anywhere;word-break:break-all;}}
  .email-file-action {{padding-left:6px!important;padding-right:6px!important;}}
  {mobile_styles}
}}
</style></head>
<body data-mail-theme="mint-editorial" style="margin:0;padding:0;background:#e6eee5;color:#082c30;font-family:'Microsoft YaHei UI','Microsoft YaHei',sans-serif">
<div style="display:none;max-height:0;overflow:hidden;opacity:0">{preview}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#e6eee5"><tr><td align="center" style="padding:16px 10px">
  <table role="presentation" class="email-shell" width="720" cellpadding="0" cellspacing="0" style="width:100%;max-width:720px;background:#fffefb;border:1px solid #c9d8d2;border-radius:16px;overflow:hidden;box-shadow:0 12px 32px rgba(24,61,48,.08)">
    <tr><td class="email-header" style="padding:22px 24px;background:#d6e9dc;border-radius:16px 16px 0 0;border-top:4px solid {status_color};border-bottom:1px solid #c9d8d2">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
        <td class="email-mark" width="136" valign="middle"><img src="cid:{BRAND_MARK_CID}" width="116" height="47" alt="AutoDev" style="display:block;width:116px;height:47px;border:0;object-fit:contain"></td>
        <td valign="middle"><div style="color:#607d85;font:700 9px Consolas,'Courier New',monospace;letter-spacing:.16em">AutoDev · {signal_label}</div><div style="margin-top:6px;color:#082c30;font-size:22px;font-weight:700">{status}</div></td>
        {ticket_cell}
      </tr></table>
    </td></tr>
    <tr><td class="email-body" style="padding:24px 26px 22px">
      <div style="color:#607d85;font:700 {heading_size}px Consolas,'Courier New',monospace;letter-spacing:.13em">{heading}</div>
      <h1 style="margin:7px 0 20px;color:#082c30;font-size:23px;line-height:1.5;overflow-wrap:anywhere">{safe_title}</h1>{content}
    </td></tr>
    <tr><td style="padding:16px 26px;border-radius:0 0 16px 16px;background:#edf3ee;border-top:1px solid #c9d8d2;color:#607d85;font-size:11px;line-height:1.5">
      此邮件由 <b style="color:#ff582c">AutoDev · 自主研发交付</b> 自动发送，研发与交付操作均保留审计记录。
      <a href="{console_url}" style="margin-left:10px;color:#257e65;text-decoration:none;white-space:nowrap">打开研发控制台 →</a>
    </td></tr>
  </table>
</td></tr></table></body></html>"""
