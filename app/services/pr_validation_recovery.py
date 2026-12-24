"""Repair a failed required PR validation using its original, scoped checkout."""
from __future__ import annotations

import re
import time
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from ..config import settings
from ..db import json_value
from .codex_runner import CodexRunner
from .command_logs import CommandFailure, bounded_log, clean_log, progress_text
from .commit_policy import committable_changes
from .delivery import git, protected_changes, run_command
from .process_env import git_authenticated_env
from .task_cancellation import TaskCancelled
from .tfs import TIANFU_REVIEW_PROJECT, TfsClient, TfsReviewPermissionError
from . import java_code_checks, sonar_learning, tfs_merge_checks


MAX_BUILD_REPAIRS = 2
MAX_REJECTED_SONAR_PLANS = 3
REPAIR_TIMEOUT = 12 * 60
TIANFU_REVIEW_RECHECK_SECONDS = 90
DIAGNOSIS_VERSION = 2
SHA = re.compile(r"[0-9a-f]{40}")
ERROR_LINE = re.compile(r"\[ERROR\]|##\[error\]|\berror(?:\s+[A-Z]+\d+)?:|\bcompilation (?:error|failure)\b", re.I)
SOURCE_FAILURE = re.compile(
    r"quality gate status:\s*(?:failed|error)|compilation (?:error|failure)|cannot find symbol|"
    r"\berror\s+[A-Z]+\d+:|\.(?:java|cs|ts|tsx|js|cc|cpp|go|rs)\b.*\berror\b|"
    r"there are test failures|tests run:.*failures:\s*[1-9]",
    re.I,
)
TRANSIENT_FAILURE = re.compile(
    r"connection (?:reset|timed out|refused)|read timed out|temporarily unavailable|"
    r"status(?: code)?[: =]+(?:502|503|504)\b|could not resolve host|temporary failure in name resolution",
    re.I,
)
SONAR_CE_FAILURE = re.compile(r"\bCE Task finished abnormally with status:\s*FAILED\b", re.I)
CHECK_SUPPRESSION = re.compile(r"(?im)^\+(?!\+\+).*\b(?:NOSONAR|sonar[._-](?:skip|exclusions))\b")
SECRET = re.compile(
    r"(?i)(authorization\s*[:=]\s*(?:basic\s+|bearer\s+)?|"
    r"(?:password|passwd|access_token|sonar\.token|sonar\.login|client_secret|api[_-]?key)\s*[:=]\s*)\S+"
)


@dataclass(frozen=True, slots=True)
class FailedCheck:
    name: str
    evaluation_id: str
    build_id: int
    definition_id: int


@dataclass(frozen=True, slots=True)
class RepairSource:
    path: Path
    original: bytes
    text: str
    encoding: str
    newline: str


class InvalidRepairPlan(RuntimeError):
    """The proposed change cannot be applied to the verified checkout."""


@dataclass(frozen=True, slots=True)
class SourceLine:
    start: int
    end: int
    section: int


LineRefs = dict[str, dict[str, SourceLine]]


def failed_checks(tfs: TfsClient, pr: dict) -> list[FailedCheck]:
    return _rejected_checks(tfs_merge_checks.current_build_policies(tfs, pr))


def _rejected_checks(policies: list[dict]) -> list[FailedCheck]:
    return [
        FailedCheck(item["name"], item["evaluation_id"], item["build_id"], item["definition_id"])
        for item in policies
        if item["status"] == "rejected"
    ]


def _safe_text(value: str, limit: int) -> str:
    value = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1[redacted]@", clean_log(value))
    return bounded_log(SECRET.sub(r"\1[redacted]", value), limit)


def _sonar_details(pr_id: int, errors: str, rules: list[str] | None = None) -> str:
    try:
        service = urlsplit(settings.tfs_sonar_url)
        if service.scheme not in {"http", "https"} or not service.hostname or service.username is not None:
            return ""
        for match in re.finditer(r"https?://[^\s]+", errors):
            dashboard = urlsplit(match.group().rstrip(".,);]"))
            if (dashboard.scheme, dashboard.netloc) != (service.scheme, service.netloc):
                continue
            query = parse_qs(dashboard.query)
            if dashboard.path.endswith("/dashboard") and query.get("pullRequest") == [str(pr_id)] and query.get("id"):
                key = query["id"][0]
                break
        else:
            return ""
        with httpx.Client(base_url=settings.tfs_sonar_url, timeout=8, trust_env=False, follow_redirects=False) as client:
            response = client.get("api/qualitygates/project_status", params={"projectKey": key, "pullRequest": pr_id})
            response.raise_for_status()
            gate = response.json()["projectStatus"]
            if gate.get("status") != "ERROR":
                return ""
            issues = []
            for page in range(1, 6):
                response = client.get("api/issues/search", params={
                    "componentKeys": key, "pullRequest": pr_id, "resolved": "false", "ps": 500, "p": page,
                })
                response.raise_for_status()
                result = response.json()
                batch = result.get("issues") or []
                issues.extend(i for i in batch if str(i.get("pullRequest", pr_id)) == str(pr_id)
                              and not i.get("resolution") and i.get("type") != "SECURITY_HOTSPOT")
                if not batch or page * 500 >= int(result.get("total") or 0):
                    break
            if rules is not None:
                rules.extend(sonar_learning.rule_ids([i.get("rule") for i in issues]))
        conditions = [
            f"{c.get('metricKey')}={c.get('actualValue')}，阈值 {c.get('errorThreshold')}"
            for c in gate.get("conditions") or [] if c.get("status") == "ERROR"
        ]
        findings = [
            f"{str(i.get('component') or '').removeprefix(key + ':')}:{i.get('line') or '?'} "
            f"{i.get('rule') or ''} {i.get('message') or ''}" for i in issues
        ]
        return _safe_text("\n".join(conditions + findings), 6800)
    except (httpx.HTTPError, ValueError, KeyError):
        return ""


def _diagnose(pr: dict, log: list[str], rules: list[str] | None = None) -> tuple[str, str]:
    selected = [line for line in map(clean_log, log) if ERROR_LINE.search(line)]
    errors = _safe_text("\n".join(dict.fromkeys(selected[-80:])), 8500)
    if re.search(r"quality gate status:\s*(?:failed|error)", errors, re.I):
        details = _sonar_details(pr["id"], errors, rules)
        return ("sonar", details + "\n" + errors) if details else ("sonar_pending", errors)
    if SONAR_CE_FAILURE.search(errors):
        return "sonar_ce", errors
    if SOURCE_FAILURE.search(errors):
        return "source", errors
    if TRANSIENT_FAILURE.search(errors):
        return "transient", errors
    return "unknown", errors


def _previous_sonar_ce_failure(detail: dict, pr: dict, check: FailedCheck, tfs: TfsClient) -> bool:
    """A manual rerun on the same merge preview counts as a retry."""
    candidates = set()
    for event in detail.get("events") or []:
        if event.get("event_type") != "pr.validation_failed":
            continue
        raw = event.get("metadata")
        metadata = json_value(raw, {}) if isinstance(raw, str) else raw
        if not isinstance(metadata, dict):
            continue
        build_id = metadata.get("build_id")
        if (metadata.get("pr_id") == pr["id"] and type(build_id) is int and 0 < build_id < check.build_id
                and SONAR_CE_FAILURE.search(str(metadata.get("diagnostics") or ""))):
            candidates.add(build_id)
    for build_id in sorted(candidates, reverse=True)[:4]:
        logs = tfs.failed_pull_request_build_log(pr, build_id, check.definition_id)
        if logs and any(SONAR_CE_FAILURE.search(line) for line in logs):
            return True
    return False


def reconcile_pushed_repair(worker, detail: dict, states: list[dict], state: dict, source: str | None) -> bool:
    repair = state.get("pr_validation") or {}
    candidate = repair.get("pending_commit")
    if not candidate or source != candidate:
        return False
    previous = state["commit_hash"]
    state["commit_hash"] = candidate
    if changed_files := repair.pop("verified_files", None):
        state["changed_files"] = changed_files
    repair.pop("verified_tree", None)
    repair.update(phase="pushed", pending_commit="", previous_source=previous,
                  retry_at="", failure_streak=0, check_status="checking",
                  message=f"PR #{state['pr_id']} 已推送修复提交 {candidate[:12]}，等待 TFS 重新验证")
    context = detail.get("recovery_context") or {}
    context.setdefault("verified_commits", {})[state["name"]] = candidate
    fields = {"repository_states": states, "recovery_context": context}
    if detail.get("commit_hash") == previous:
        fields["commit_hash"] = candidate
    worker.store.update_request(detail["id"], **fields)
    worker.store.add_event(
        detail["id"], "pr.validation_repair_pushed", repair["message"],
        metadata={"pr_id": state["pr_id"], "build_id": repair.get("build_id"), "commit": candidate},
    )
    _sonar_event(worker, detail, state, repair, "submitted", repair["message"], commit=candidate)
    return True


def _task_worktree(detail: dict, state: dict, pr: dict, tfs: TfsClient) -> Path:
    root = Path(state["worktree_path"]).resolve()
    workspace = settings.worktree_dir.resolve()
    task_root = (workspace / detail["id"]).resolve()
    if task_root.parent != workspace or root.parent != task_root or not root.is_dir():
        raise RuntimeError("找不到本任务的隔离仓库")
    if git(root, "branch", "--show-current") != state["branch"]:
        raise RuntimeError("隔离工作区分支已变化")
    origin = urlsplit(git(root, "remote", "get-url", "origin"))
    collection = urlsplit(tfs.base_url)
    repository_path = f"{unquote(collection.path).rstrip('/')}/{pr['project']}/_git/{pr['repository']}"
    if ((origin.scheme, origin.netloc) != (collection.scheme, collection.netloc)
            or unquote(origin.path).rstrip("/").removesuffix(".git").casefold() != repository_path.casefold()):
        raise RuntimeError("隔离仓库的 origin 与 PR 不一致")
    return root


def _checked_worktree(detail: dict, state: dict, pr: dict, tfs: TfsClient, expected: str) -> Path:
    root = _task_worktree(detail, state, pr, tfs)
    if git(root, "rev-parse", "HEAD") != expected:
        raise RuntimeError("隔离工作区提交已变化")
    if git(root, "diff", "HEAD", "--name-only") or committable_changes(root, expected):
        raise RuntimeError("隔离工作区已有未提交改动")
    return root


def _assert_current_pr(tfs: TfsClient, state: dict, pr: dict) -> None:
    current = tfs.get_pull_request(state["repository_path"], pr["id"])
    if (current["status"] != "active" or current["source_commit"] != state["commit_hash"]
            or current["source_branch"] != state["branch"] or current["target_branch"] != state["base_branch"]
            or current["merge_commit"] != pr["merge_commit"]):
        raise RuntimeError("TFS 上的 PR 或合并预检提交已变化")


def _read_repair_sources(root: Path, allowed: set[str]) -> dict[str, RepairSource]:
    sources = {}
    for name in sorted(allowed):
        path = root / name
        if (path.resolve() != path or not path.is_relative_to(root) or not path.is_file()
                or path.stat().st_size > 2_000_000):
            continue
        raw = path.read_bytes()
        encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" not in text:
            newline = "\r\n" if "\r\n" in text else "\n"
            sources[name] = RepairSource(path, raw, text, encoding, newline)
    if not sources:
        raise RuntimeError("授权范围内没有可修复的文本源码")
    return sources


def _source_context(sources: dict[str, RepairSource], diagnostics: str, *, refs: LineRefs | None = None) -> dict[str, str]:
    result = {}
    remaining = 110_000
    ordered = sorted(sources.items(), key=lambda entry: entry[1].path.name not in diagnostics)
    for name, source in ordered:
        if remaining < 1000:
            break
        limit = min(36_000, remaining)
        lines = source.text.splitlines(keepends=True)
        # Reserve room for the line references when deciding whether to excerpt a large file.
        indices = None
        if len(source.text) + (len(lines) * 16 if refs is not None else 0) > limit:
            pattern = re.escape(source.path.name) + r"\s*[:(]\[?(\d+)"
            line_numbers = {int(value) for value in re.findall(pattern, diagnostics, re.I)}
            indices = set(range(min(60, len(lines))))
            for line in sorted(line_numbers)[:8]:
                indices.update(range(max(0, line - 85), min(len(lines), line + 150)))
        snippets = []
        offset = section = size = 0
        previous = -1
        for index, line in enumerate(lines):
            start = offset
            offset += len(line)
            if indices is not None and index not in indices:
                continue
            gap = index != previous + 1
            marker = f"\n…（跳至第 {index + 1} 行）…\n" if gap else ""
            text = line.replace("\r\n", "\n")
            if refs is not None:
                key = f"L{index + 1}-{zlib.crc32(text.encode()):08x}"
                text = f"{key} {text}"
            if size + len(marker) + len(text) > limit:
                continue
            if gap:
                section += 1
            if refs is not None:
                refs.setdefault(name, {})[key] = SourceLine(start, offset, section)
            snippets.append(marker + text)
            size += len(marker) + len(text)
            previous = index
        if snippets:
            result[name] = "".join(snippets)
            remaining -= size
    return result


def _replacement_content(sources: dict[str, RepairSource], replacements: list[dict],
                         *, refs: LineRefs | None = None) -> dict[str, bytes]:
    if not 0 < len(replacements) <= 20:
        raise InvalidRepairPlan("每轮需提供 1 到 20 处源码替换")
    edits: dict[str, list[tuple[int, int, str]]] = {}
    for replacement in replacements:
        name = replacement.get("path")
        if name not in sources or not isinstance(replacement.get("new"), str):
            raise InvalidRepairPlan("自动修复包含超出范围或缺少替换内容的修改")
        source = sources[name]
        new = replacement["new"].replace("\r\n", "\n")
        if refs is not None:
            # Only accept complete, contiguous lines that this round actually sent.
            anchors = refs.get(name, {})
            first = anchors.get(replacement.get("start"))
            last = anchors.get(replacement.get("end"))
            if not first or not last or first.start > last.start or first.section != last.section:
                raise InvalidRepairPlan(f"{name} 的起止行标识无效、逆序或跨越省略区，请复制同一片段的行标识")
            start, end = first.start, last.end
            if new:
                new = new.removesuffix("\n")
                if source.text[end - 1] == "\n":
                    new += "\n"
        else:
            if not replacement.get("old"):
                raise InvalidRepairPlan("自动修复缺少替换原文")
            old = replacement["old"].replace("\r\n", "\n").replace("\n", source.newline)
            start = source.text.find(old)
            if start == -1 or source.text.find(old, start + 1) != -1:
                raise InvalidRepairPlan(f"{name} 的修复原文缺失或不唯一")
            end = start + len(old)
        edits.setdefault(name, []).append((start, end, new.replace("\n", source.newline)))

    updated = {}
    for name, spans in edits.items():
        source = sources[name]
        text = source.text
        boundary = len(text)
        for start, end, new in sorted(spans, reverse=True):
            if end > boundary:
                raise InvalidRepairPlan(f"{name} 的替换区间重叠，请合并为一处修改")
            text = text[:start] + new + text[end:]
            boundary = start
        updated[name] = text.encode(source.encoding)
    if any(sources[name].path.read_bytes() != sources[name].original for name in updated):
        raise RuntimeError("应用修复前工作区源码已变化")
    return updated


def _planned_patch(root: Path, sources: dict[str, RepairSource], result: dict,
                   *, refs: LineRefs | None = None) -> dict[str, tuple[bytes | None, bytes | None]]:
    replacements = _replacement_content(sources, result.get("replacements") or [], refs=refs)
    patch = {name: (sources[name].original, content) for name, content in replacements.items()}
    for entry in result.get("renames") or []:
        old, new = entry.get("from"), entry.get("to")
        if old not in replacements or old not in patch or patch[old][1] is None or not isinstance(new, str):
            raise InvalidRepairPlan("Java 包迁移必须包含原文件的包声明修改")
        old_path, new_path = PurePosixPath(old), PurePosixPath(new)
        parts = old_path.parts
        roots = [i + 3 for i in range(len(parts) - 3)
                 if parts[i:i + 3] in {("src", "main", "java"), ("src", "test", "java")}]
        if (not roots or new_path.as_posix() != new or new_path.is_absolute() or ".." in new_path.parts
                or old_path.name != new_path.name or old_path.suffix != ".java"):
            raise InvalidRepairPlan("Java 包迁移须保留源码根目录和类文件名")
        java_root = roots[0]
        package = ".".join(new_path.parts[java_root:-1])
        if (new_path.parts[:java_root] != parts[:java_root]
                or not re.fullmatch(r"[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*", package)
                or not re.search(rf"(?m)^\s*package\s+{re.escape(package)}\s*;",
                                 replacements[old].decode(sources[old].encoding))):
            raise InvalidRepairPlan("目标路径与小写 Java 包声明不一致")
        target = root / new
        if target.resolve() != target or target.exists() or new.lower() in {item.lower() for item in patch}:
            raise InvalidRepairPlan("Java 包迁移的目标已存在或超出工作区")
        patch[old] = (sources[old].original, None)
        patch[new] = (None, replacements[old])
    return patch


def _write_patch(root: Path, patch, *, restore=False) -> None:
    for name, (before, after) in patch.items():
        path = root / name
        expected, content = (after, before) if restore else (before, after)
        current = path.read_bytes() if path.is_file() else None
        if current != expected:
            if restore:
                continue
            raise RuntimeError(f"应用修复前文件发生变化：{name}")
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)


def check_repair_whitespace(root: Path, patch: dict[str, tuple[bytes | None, bytes | None]]) -> None:
    # Check CRLF files separately so a repository's existing line endings don't
    # look like newly added whitespace. Keep its other whitespace rules.
    crlf = [name for name, (_, content) in patch.items()
            if content and b"\r\n" in content and content.count(b"\r\n") == content.count(b"\n")]
    if not crlf:
        git(root, "diff", "--cached", "--check")
        return
    if ordinary := sorted(set(patch) - set(crlf)):
        git(root, "--literal-pathspecs", "diff", "--cached", "--check", "--", *ordinary)
    configured = git(root, "config", "--default", "", "--get", "core.whitespace")
    whitespace = f"{configured},cr-at-eol" if configured else "cr-at-eol"
    git(root, "-c", f"core.whitespace={whitespace}", "--literal-pathspecs",
        "diff", "--cached", "--check", "--", *crlf)


def _sonar_event(worker, detail, state, repair, status, message, **extra) -> None:
    if repair.get("kind") != "sonar" or not repair.get("sonar_attempts"):
        return
    worker.store.add_event(
        detail["id"], "pr.sonar_repair", message, level="warning" if status in {"retry", "needs_review"} else "info",
        metadata={"pr_id": state["pr_id"], "repository": state["name"], "build_id": repair.get("build_id"),
                  "attempt": repair["sonar_attempts"], "status": status,
                  "source": repair.get("source"), "preview": repair.get("preview"), **extra},
    )


def _ready_to_retry(repair: dict) -> bool:
    try:
        return datetime.fromisoformat(repair["retry_at"]) <= datetime.now(UTC)
    except (KeyError, TypeError, ValueError):
        return True


def _set_sonar_retry(worker, detail, state, repair, message, *, pending=False) -> None:
    delay = min(600, 30 * 2 ** min(max(int(repair.get("failure_streak") or 0), 0), 5))
    next_retry = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
    repair.update(phase="pending_push" if pending else "retry", retry_at=next_retry,
                  failure_streak=int(repair.get("failure_streak") or 0) + 1,
                  message=f"{message}，约 {delay} 秒后继续重试")
    _sonar_event(worker, detail, state, repair, "retry", repair["message"], retry_at=next_retry)


def record_merged_repair(worker, detail: dict, state: dict, pr: dict) -> None:
    repair = state.get("pr_validation") or {}
    if (repair.get("kind") == "sonar" and repair.get("phase") == "pushed"
            and pr.get("source_commit") == state.get("commit_hash")):
        repair.update(phase="merged", message=f"PR #{pr['id']} 的修复已合入目标分支")
        _sonar_event(worker, detail, state, repair, "merged", repair["message"], commit=state["commit_hash"])


def _push_repair(worker, tfs: TfsClient, detail: dict, states: list[dict], state: dict, pr: dict,
                 repair: dict) -> None:
    old = state["commit_hash"]
    candidate = repair["pending_commit"]
    branch = state["branch"]
    request_id = detail["id"]
    if tfs.branch_head(state["repository_path"], branch) == candidate:
        reconcile_pushed_repair(worker, detail, states, state, candidate)
        return
    if repair.get("kind") != "sonar" and repair.get("push_attempts", 0) >= 2:
        raise RuntimeError("修复提交未获远端确认，已保留本地提交")
    worker._check_cancelled(request_id)
    _assert_current_pr(tfs, state, pr)
    ref = f"refs/heads/{branch}"
    if tree := repair.get("verified_tree"):
        root = _task_worktree(detail, state, pr, tfs)
        if git(root, "rev-parse", "HEAD") == old:
            if (git(root, "write-tree") != tree or git(root, "rev-parse", f"{candidate}^{{tree}}") != tree
                    or git(root, "rev-parse", f"{candidate}^") != old or git(root, "diff", "--name-only")):
                raise RuntimeError("本地修复已变化，须重新验证")
            git(root, "update-ref", ref, candidate, old)
    root = _checked_worktree(detail, state, pr, tfs, candidate)
    if git(root, "rev-parse", "HEAD^") != old:
        raise RuntimeError("修复提交无法从已校验的原提交快进")
    repair["push_attempts"] = repair.get("push_attempts", 0) + 1
    worker.store.update_request(request_id, repository_states=states)
    # The repair is a single child of old. The lease also rejects a deleted PR branch.
    git(root, "push", f"--force-with-lease={ref}:{old}", "origin", f"{candidate}:{ref}",
        env=git_authenticated_env(settings.tfs_pat))
    reconcile_pushed_repair(worker, detail, states, state, candidate)


def maintain(worker, detail: dict, states: list[dict], state: dict, pr: dict, tfs: TfsClient,
             *, automatic_review=True) -> str:
    request_id = detail["id"]
    pr_id = pr["id"]
    current = str(pr.get("source_commit") or "")
    expected = str(state.get("commit_hash") or "")
    if (pr["status"] != "active" or not SHA.fullmatch(expected) or not state.get("branch") or not pr.get("project_id")
            or pr.get("source_branch") != state["branch"] or pr.get("target_branch") != state.get("base_branch")):
        return ""
    if current != expected:
        review = state.get("pr_validation")
        if review:
            review.pop("review_permission_error", None)
            review.pop("review_permission_source", None)
        return f"PR #{pr_id} 正在核对 TFS 的源提交，继续监控合并"

    verified = (detail.get("recovery_context") or {}).get("verified_commits") or {}
    if automatic_review and verified.get(state["name"]) != expected:
        return f"PR #{pr_id} 当前源提交缺少已校验的任务记录，继续监控合并"
    worker._check_cancelled(request_id)
    repair = state.setdefault("pr_validation", {})

    if repair.get("pending_commit"):
        if _ready_to_retry(repair) and (repair.get("kind") == "sonar" or repair.get("push_attempts", 0) < 2):
            try:
                _push_repair(worker, tfs, detail, states, state, pr, repair)
            except TaskCancelled:
                raise
            except Exception as exc:
                message = f"PR #{pr_id} 的修复提交待远端确认：{_safe_text(str(exc), 500)}"
                if repair.get("kind") == "sonar":
                    _set_sonar_retry(worker, detail, state, repair, message, pending=True)
                else:
                    repair["message"] = message
                worker.store.update_request(request_id, repository_states=states)
        return repair["message"]

    project = detail.get("policy_snapshot") or {}
    tianfu_review = automatic_review and project.get("project_key") == TIANFU_REVIEW_PROJECT
    definitions = tfs_merge_checks.required_build_definitions(project, state)
    gate = record_java_merge_checks(worker, detail, state, pr, tfs, definitions)
    if definitions and gate["status"] == "pending":
        message = tfs_merge_checks.waiting_message(gate)
        repair.update(check_status="checking", message=message)
        return message

    ready = not definitions or gate["status"] == "passed"
    if not automatic_review and definitions and ready and not pr.get("auto_complete_enabled"):
        tfs.enable_checked_pull_request(state["repository_path"], pr_id, expected_source=current,
                                        expected_merge=pr["merge_commit"])
        repair["check_status"] = "passed"
        return f"PR #{pr_id} 已通过正式扫描，正在等待审核与自动完成"
    review_pending = pr.get("reviewer_approved") is False or not pr.get("auto_complete_enabled")
    if tianfu_review and (pr.get("has_pending_required_review") or repair.get("review_permission_error")):
        review_pending = True
    if automatic_review and ready and review_pending:
        repair["check_status"] = "passed"
        approval_source = current + ":" + pr["merge_commit"] if definitions else current
        if repair.get("approval_source") != approval_source:
            repair.update(approval_source=approval_source, approval_attempts=0, approval_error="")
            for key in ("approval_retry_at", "review_permission_error", "review_permission_source"):
                repair.pop(key, None)
        attempts = int(repair.get("approval_attempts") or 0)
        should_check = (
            (repair.get("approval_retry_at") or "") <= datetime.now(UTC).isoformat()
            if tianfu_review else attempts < 2 and (not attempts or repair.get("approval_error"))
        )
        if should_check:
            repair["approval_attempts"] = attempts + 1
            if tianfu_review:
                repair["approval_retry_at"] = (
                    datetime.now(UTC) + timedelta(seconds=TIANFU_REVIEW_RECHECK_SECONDS)
                ).isoformat()
            worker.store.update_request(request_id, repository_states=states)
            try:
                expected = {"expected_source": current}
                if definitions:
                    expected["expected_merge"] = pr["merge_commit"]
                approved = tfs.approve_pull_request(state["repository_path"], pr_id, **expected)
                repair["approval_error"] = ""
                repair.pop("review_permission_error", None)
                repair.pop("review_permission_source", None)
                worker.store.update_request(request_id, repository_states=states)
                if approved and (not tianfu_review or pr.get("reviewer_approved") is False or not pr.get("auto_complete_enabled")):
                    worker.store.add_event(request_id, "pr.approved", f"PR #{pr_id} 已由审核账号确认，继续自动完成")
            except TfsReviewPermissionError as exc:
                reason = _safe_text(str(exc), 500)
                if tianfu_review:
                    if repair.get("review_permission_error") != reason:
                        worker.store.add_event(request_id, "pr.review_permission_required", reason, level="warning",
                                               metadata={"pr_id": pr_id, "repository": state["name"]})
                    repair.update(review_permission_error=reason, review_permission_source=current)
                repair["approval_error"] = reason
                worker.store.update_request(request_id, repository_states=states)
            except Exception as exc:
                repair["approval_error"] = _safe_text(str(exc), 500)
                worker.store.update_request(request_id, repository_states=states)
                worker.store.add_event(request_id, "pr.auto_approval_blocked", repair["approval_error"], level="warning")
        return (repair.get("review_permission_error") or repair.get("approval_error")
                or f"PR #{pr_id} 正在核对自动审核和自动完成")

    if not SHA.fullmatch(str(pr.get("merge_commit") or "")):
        repair["check_status"] = "checking"
        return f"PR #{pr_id} 正在等待 TFS 生成合并预检提交"
    evaluations = tfs.pull_request_policies(pr)
    policies = tfs_merge_checks.current_build_policies(tfs, pr, evaluations=evaluations)
    checks = _rejected_checks(policies)
    if not checks:
        unfinished = [build for build in policies if build["status"] not in {"approved", "notApplicable"}]
        if unfinished:
            message = "、".join(f"PR #{pr_id} 的检查 {build['name']}（Build #{build['build_id']}）正在 TFS 执行"
                              for build in unfinished)
            repair.update(check_status="checking", message=message)
            return message
        if not ready:
            repair["check_status"] = "failed"
            return tfs_merge_checks.waiting_message(gate)
        if tfs_merge_checks.unresolved_comments(evaluations):
            message = f"PR #{pr_id} 仍有未解决的讨论，请在 TFS 核对讨论内容并处理"
            repair.update(check_status="comments", message=message)
            return message
        repair.update(check_status="passed", message="")
        return ""
    check = next((item for item in checks if "sonar" in item.name.casefold()), checks[0])
    label = f"PR #{pr_id} 的必需检查 {check.name}（构建 #{check.build_id}）失败"
    repair["check_status"] = "failed"
    same_build = (repair.get("build_id") == check.build_id and repair.get("source", current) == current
                  and repair.get("preview", pr["merge_commit"]) == pr["merge_commit"])
    if same_build and repair.get("phase") == "needs_review":
        return repair["message"]
    old_classification = repair.get("diagnosis_version") != DIAGNOSIS_VERSION and (
        repair.get("kind") == "unknown"
        or (repair.get("kind") == "source" and not automatic_review and not repair.get("build_attempts"))
    )
    if same_build and not old_classification and (
        repair.get("kind") not in {"sonar", "sonar_pending", None} or not _ready_to_retry(repair)
    ):
        return repair.get("message") or label
    logs = tfs.failed_pull_request_build_log(pr, check.build_id, check.definition_id)
    if logs is None:
        repair["check_status"] = "checking"
        return label + "，正在核对当前提交的构建记录"
    rules = []
    kind, diagnostics = _diagnose(pr, logs, rules)
    first_observation = not same_build or not repair.get("kind")
    repair.update(build_id=check.build_id, kind=kind, phase="blocked", message=label, diagnosis_version=DIAGNOSIS_VERSION,
                  source=current, preview=pr["merge_commit"], sonar_rules=rules)
    if not same_build:
        repair.update(failure_streak=0, retry_at="", rejected_plans=0, last_repair_error="")
    worker.store.update_request(request_id, repository_states=states)
    if first_observation:
        worker.store.add_event(
            request_id, "pr.validation_failed", label, level="warning",
            metadata={"pr_id": pr_id, "build_id": check.build_id, "kind": kind, "rules": rules,
                      "repository": state["name"],
                      "diagnostics": _safe_text(diagnostics, 1500)},
        )
    try:
        repeated_ce = kind == "sonar_ce" and (
            repair.get("requeued_source") == current or _previous_sonar_ce_failure(detail, pr, check, tfs)
        )
        if repeated_ce:
            repair["message"] = label + "，同一合并预检的 Sonar 后台计算已重复失败，请查看 Sonar 任务明细"
        elif kind in {"transient", "sonar_ce"} and check.evaluation_id and repair.get("requeued_source") != current:
            _assert_current_pr(tfs, state, pr)
            if check not in failed_checks(tfs, pr):
                repair["check_status"] = "checking"
                return label + "，TFS 已更新检查结果"
            retry_message = "，Sonar 后台计算异常，已重新排队验证" if kind == "sonar_ce" else "，已重新排队"
            repair.update(requeued_source=current, phase="requeued", check_status="checking", message=label + retry_message)
            worker.store.update_request(request_id, repository_states=states)
            tfs.requeue_pull_request_policy(pr, check.evaluation_id)
            worker.store.add_event(request_id, "pr.validation_requeued", repair["message"])
        elif kind == "sonar" or (kind == "source" and int(repair.get("build_attempts") or 0) < MAX_BUILD_REPAIRS):
            _repair_source(worker, detail, states, state, pr, tfs, repair, diagnostics)
        elif kind == "sonar_pending":
            repair["message"] = label + "，正在等待对应 PR 的 Sonar 诊断明细"
        elif kind == "sonar_ce":
            repair["message"] = label + "，Sonar 后台计算异常，请查看 Sonar 任务明细"
        else:
            repair["message"] = label + (
                "，已达到普通构建修复次数上限" if kind == "source" else "，已记录失败原因并继续监控"
            )
    except TaskCancelled:
        raise
    except Exception as exc:
        if kind == "sonar":
            _sonar_failure(worker, detail, state, repair, exc)
        else:
            reason = _safe_text(str(exc), 600)
            repair.update(phase="blocked", check_status="failed", message=f"{label}，检查恢复暂停：{reason}")
            worker.store.add_event(request_id, "pr.validation_repair_blocked", repair["message"], level="warning")
    worker.store.update_request(request_id, repository_states=states)
    return repair["message"]


def _sonar_failure(worker, detail: dict, state: dict, repair: dict, exc: Exception) -> None:
    reason = progress_text(_safe_text(str(exc), 600), 600)
    pending = bool(repair.get("pending_commit"))
    if not pending and (isinstance(exc, InvalidRepairPlan)
                        or isinstance(exc, CommandFailure) and not TRANSIENT_FAILURE.search(exc.output)):
        repair["last_repair_error"] = reason
        repair["rejected_plans"] = int(repair.get("rejected_plans") or 0) + 1
        if repair["rejected_plans"] >= MAX_REJECTED_SONAR_PLANS:
            message = (f"PR #{state['pr_id']} 构建 #{repair['build_id']} 已有 {repair['rejected_plans']} 次修复未通过本地校验。"
                       f"{reason}。已暂停生成补丁，请核对源码和构建配置，重新排队验证后自动接续")
            repair.update(phase="needs_review", retry_at="", message=message)
            _sonar_event(worker, detail, state, repair, "needs_review", message)
            return
    _set_sonar_retry(worker, detail, state, repair,
                     f"Sonar 第 {repair.get('sonar_attempts') or 1} 次修复未完成。{reason}", pending=pending)


def record_java_merge_checks(worker, detail: dict, state: dict, pr: dict, tfs: TfsClient,
                             definitions: tuple[int, ...] = ()) -> dict:
    if not definitions and not state.get("java_code_check"):
        return {}
    try:
        receipt = tfs_merge_checks.evaluate(tfs, pr, definitions)
    except Exception as exc:
        if definitions:
            raise
        receipt = {"pr_id": pr["id"], "source_commit": pr.get("source_commit"), "merge_commit": pr.get("merge_commit"),
                   "status": "unavailable", "error": _safe_text(str(exc), 500)}
    if receipt != state.get("java_merge_check"):
        state["java_merge_check"] = receipt
        if receipt.get("builds") or receipt["status"] == "passed":
            worker.store.add_event(detail["id"], "pr.java_merge_check",
                                   f"已核对 PR #{pr['id']} 当前合并预览的 TFS 构建检查", metadata=receipt)
    return receipt


def _repair_source(worker, detail: dict, states: list[dict], state: dict, pr: dict,
                   tfs: TfsClient, repair: dict, diagnostics: str) -> None:
    request_id = detail["id"]
    project = detail["policy_snapshot"]
    original = state["commit_hash"]
    allowed = set(state.get("changed_files") or [])
    attempt_key = "sonar_attempts" if repair.get("kind") == "sonar" else "build_attempts"
    repair[attempt_key] = int(repair.get(attempt_key) or 0) + 1
    attempt = repair[attempt_key]
    repair.update(phase="repairing", attempts=int(repair.get("attempts") or 0) + 1,
                  message=f"正在执行 PR #{pr['id']} 的第 {attempt} 次{' Sonar' if attempt_key == 'sonar_attempts' else '构建检查'}修复")
    worker.store.update_request(
        request_id, repository_states=states,
        next_poll_at=(datetime.now(UTC) + timedelta(seconds=2 * REPAIR_TIMEOUT + 120)).isoformat(),
    )
    worker.store.update_step(request_id, "deliver", "running", repair["message"])
    _sonar_event(worker, detail, state, repair, "started", repair["message"],
                 rules=repair.get("sonar_rules") or sonar_learning.diagnostic_rules(diagnostics),
                 diagnostics=_safe_text(diagnostics, 1500))
    root = _checked_worktree(detail, state, pr, tfs, original)
    command = str(project.get("verification_command") or project.get("build_command") or "").strip()
    use_module_maven = not command and (root / "pom.xml").is_file()
    if use_module_maven:
        command = "mvn --batch-mode test"
    if not allowed or not command:
        raise RuntimeError("缺少该 PR 的源码范围或可执行的构建校验")
    sources = _read_repair_sources(root, allowed)
    deadline = time.monotonic() + REPAIR_TIMEOUT

    def is_cancelled():
        return (worker.stop_event.is_set() or time.monotonic() >= deadline
                or worker.store.get_status(request_id) != "waiting_merge")

    load_model = getattr(worker.store, "model_config", None)
    refs = {} if repair.get("kind") == "sonar" else None
    context = _source_context(sources, diagnostics, refs=refs)
    if not context:
        raise InvalidRepairPlan("授权范围内没有可展示的完整源码行")
    if refs is not None and repair.get("last_repair_error"):
        diagnostics += "\n上一轮本地校验失败，请调整修复方案。\n" + repair["last_repair_error"]
    result = CodexRunner().repair_pr_validation(
        cwd=root, detail=detail, sources=context, diagnostics=diagnostics, line_edits=refs is not None,
        model_config=load_model(request_id) if callable(load_model) else None,
        on_event=lambda kind, text: worker.store.add_event(request_id, kind, text), is_cancelled=is_cancelled,
    )
    worker._check_cancelled(request_id)
    if is_cancelled():
        raise RuntimeError("PR 修复已超时或执行器已停止")
    if not result.get("fixed"):
        raise InvalidRepairPlan(_safe_text(str(result.get("summary") or "DevCore 未解决检查异常"), 350))
    if git(root, "rev-parse", "HEAD") != original or git(root, "branch", "--show-current") != state["branch"]:
        raise RuntimeError("修复时工作区 Git 状态发生变化")
    patch = {name: content for name, content in _planned_patch(root, sources, result, refs=refs).items()
             if content[0] != content[1]}
    if not patch or protected_changes([f"{state['name']}/{path}" for path in patch], project.get("protected_patterns") or []):
        raise InvalidRepairPlan("修复未产生授权范围内的源码变更")
    staged = False
    try:
        _write_patch(root, patch)
        if set(committable_changes(root, original)) != set(patch):
            raise RuntimeError("修复范围与工作区差异不一致")
        git(root, "--literal-pathspecs", "add", "--", *sorted(patch))
        staged = True
        check_repair_whitespace(root, patch)
        if set(git(root, "-c", "core.quotepath=false", "diff", "--no-renames", "--cached", "--name-only").splitlines()) != set(patch):
            raise RuntimeError("暂存区存在修复范围之外的改动")
        if CHECK_SUPPRESSION.search(git(root, "diff", "--cached", "--unified=0")):
            raise InvalidRepairPlan("修复改动压制了 Sonar 检查规则")
        scan_state = {**state, "changed_files": committable_changes(root, state["base_commit"])} if state.get("base_commit") else {}
        if scan_state and (report := java_code_checks.scan(project, scan_state)):
            repair["java_code_check"] = report
            worker.store.add_event(request_id, "pr.java_repair_check", java_code_checks.report_message(report),
                                   metadata=report, level="info" if report["status"] == "passed" else "warning")
            try:
                java_code_checks.verify_staged(report, scan_state)
            except RuntimeError as exc:
                if report["status"] == "blocked":
                    raise InvalidRepairPlan(str(exc)) from exc
                raise
        tree = git(root, "write-tree")

        def check_build():
            worker._check_cancelled(request_id)
            if worker.stop_event.is_set():
                raise RuntimeError("执行器已停止")

        # Merge polling only retains repositories with a PR. The verification script
        # still runs in the original workspace, even when a single repo changed.
        multi_repo = len(project.get("repository_paths") or []) > 1 or len(states) > 1
        workspace = root.parent if multi_repo and not use_module_maven else root
        worker.store.update_step(request_id, "deliver", "running", f"PR #{pr['id']} 正在执行第 {attempt} 次修复的本地构建")
        run_command(command, workspace, timeout_minutes=REPAIR_TIMEOUT // 60,
                    env_overrides=worker._build_environment(detail, [state]), cancel_check=check_build,
                    on_output=worker.progress_output(request_id, "build.output"))
        if git(root, "write-tree") != tree or git(root, "diff", "--name-only"):
            raise RuntimeError("源码在修复构建中发生变化，须重新验证")
        candidate = git(root, "commit-tree", tree, "-p", original, "-m",
                        f"fix(#{detail['work_item_id']}): 修复 PR 必需构建检查")
        verified_files = scan_state.get("changed_files") or list(allowed)
        repair.update(phase="pending_push", pending_commit=candidate, push_attempts=0, verified_tree=tree,
                      verified_files=verified_files,
                      message=f"PR #{pr['id']} 的第 {attempt} 次修复已通过本地校验，等待推送")
        worker.store.update_request(request_id, repository_states=states)
        _sonar_event(worker, detail, state, repair, "validated", repair["message"], commit=candidate,
                     paths=sorted(patch), summary=_safe_text(result.get("summary") or "", 380))
    except Exception:
        if not repair.get("pending_commit") and git(root, "rev-parse", "HEAD") == original:
            if staged:
                git(root, "--literal-pathspecs", "restore", "--staged", "--", *sorted(patch))
            _write_patch(root, patch, restore=True)
        raise
    _push_repair(worker, tfs, detail, states, state, pr, repair)
