"""Verify the local commits and repair scoped Java compilation failures before pushing."""
from __future__ import annotations

import re
import time
from pathlib import Path

from . import java_code_checks, pr_validation_recovery as source_repair
from .codex_runner import CodexRunner
from .command_logs import CommandFailure, progress_text
from .commit_policy import committable_changes
from .delivery import git, protected_changes, run_command


JAVA_DIAGNOSTIC = re.compile(
    r"^\s*\[ERROR\]\s+(?P<path>.+?\.java):(?:\[\d+,\s*\d+\]|\d+:)\s*\S", re.I
)


def _compiler_targets(output: str, workspace: Path, states: list[dict]) -> dict[str, set[str]]:
    allowed = {}
    for state in states:
        root = Path(state["worktree_path"]).resolve()
        for name in state.get("changed_files") or []:
            path = root / name
            if path.suffix.lower() == ".java" and path.is_relative_to(root) and path.resolve() == path:
                allowed[path] = (state["name"], name)
    matches: dict[str, set[str]] = {}
    for line in output.splitlines():
        if match := JAVA_DIAGNOSTIC.match(line):
            name = match["path"].replace("\\", "/")
            if re.match(r"^/[a-z]:/", name, re.I):
                name = name[1:]
            try:
                target = allowed.get((workspace / name).resolve())
            except (OSError, ValueError):
                continue
            if target:
                repository, path = target
                matches.setdefault(repository, set()).add(path)
    return matches


def _verify_workspace(state: dict, paths: set[str]) -> str:
    root = Path(state["worktree_path"])
    commit = state["commit_hash"]
    message = f"{state['name']} 工作区与本次构建快照不一致，已保留现场"
    if git(root, "rev-parse", "HEAD") != commit:
        raise RuntimeError(f"{message}（HEAD 已变化）")
    if git(root, "branch", "--show-current") != state["branch"]:
        raise RuntimeError(f"{message}（当前分支已变化）")
    for staged, label in ((False, "工作区"), (True, "暂存区")):
        difference = set(committable_changes(root, commit, staged=staged)) ^ paths
        if difference:
            sample = "、".join(sorted(difference)[:5])
            raise RuntimeError(f"{message}（{label}差异 {len(difference)} 项：{sample}）")
    if paths and git(root, "--literal-pathspecs", "diff", "--name-only", "--", *sorted(paths)):
        raise RuntimeError(f"{message}（修复文件与暂存内容不一致）")
    return git(root, "write-tree")


def _repair(worker, detail: dict, project: dict, state: dict, paths: set[str], diagnostics: str, patch: dict) -> None:
    root = Path(state["worktree_path"]).resolve()
    _verify_workspace(state, set(patch))
    sources = source_repair._read_repair_sources(root, paths)
    deadline = time.monotonic() + source_repair.REPAIR_TIMEOUT
    request_id = detail["id"]

    def interrupted():
        return (worker.stop_event.is_set() or time.monotonic() >= deadline
                or worker.store.get_status(request_id) != "submitting")

    model_config = getattr(worker.store, "model_config", None)
    result = CodexRunner().repair_pr_validation(
        cwd=root, detail=detail, sources=source_repair._source_context(sources, diagnostics),
        diagnostics=diagnostics, model_config=model_config(request_id) if callable(model_config) else None,
        on_event=lambda kind, message: worker.store.add_event(request_id, kind, message),
        is_cancelled=interrupted, before_submission=True,
    )
    worker._check_cancelled(request_id)
    if interrupted():
        raise RuntimeError("提交前编译修复已中断或超时")
    if not result.get("fixed") or result.get("renames"):
        reason = progress_text(result.get("summary") or "未找到可核对的源码修复", 450)
        raise RuntimeError(f"{state['name']} 提交前编译修复未完成：{reason}")
    edits = {name: pair for name, pair in source_repair._planned_patch(root, sources, result).items()
             if pair[0] != pair[1]}
    if not edits or protected_changes([f"{state['name']}/{path}" for path in edits], project.get("protected_patterns") or []):
        raise RuntimeError("提交前编译修复没有产生允许的源码变更")
    _verify_workspace(state, set(patch))
    try:
        source_repair._write_patch(root, edits)
    except Exception:
        source_repair._write_patch(root, edits, restore=True)
        raise
    for name, (before, after) in edits.items():
        patch[name] = (patch[name][0] if name in patch else before, after)
    git(root, "--literal-pathspecs", "add", "--", *sorted(edits))
    source_repair.check_repair_whitespace(root, patch)
    if source_repair.CHECK_SUPPRESSION.search(git(root, "diff", "--cached", "--unified=0")):
        raise RuntimeError("提交前编译修复压制了代码检查规则")
    if set(committable_changes(root, state["base_commit"], staged=True)) != set(state["changed_files"]):
        raise RuntimeError("提交前编译修复改变了本次交付的文件范围")


def verify(worker, detail: dict, project: dict, workspace: Path, states: list[dict], command: str) -> str:
    request_id = detail["id"]
    patches: dict[str, dict] = {state["name"]: {} for state in states}
    original_heads = {state["name"]: state["commit_hash"] for state in states}

    def check():
        worker._check_cancelled(request_id)

    try:
        for attempt in range(source_repair.MAX_BUILD_REPAIRS + 1):
            trees = {state["name"]: _verify_workspace(state, set(patches[state["name"]])) for state in states}
            try:
                output = run_command(command, workspace, env_overrides=worker._build_environment(detail, states),
                                     cancel_check=check, on_output=worker.progress_output(request_id, "build.output"))
                break
            except CommandFailure as exc:
                targets = _compiler_targets(exc.output, workspace, states)
                if not targets or attempt == source_repair.MAX_BUILD_REPAIRS:
                    raise
                diagnostics = progress_text("\n".join(dict.fromkeys(
                    line for line in exc.output.splitlines() if "[ERROR]" in line
                )), 6800)
                message = f"PR 前 Java 编译失败，正在进行第 {attempt + 1} 次源码修复"
                worker.store.update_step(request_id, "submit", "running", message)
                worker.store.add_event(request_id, "verification.repair_started", message, level="warning",
                                       metadata={"repositories": sorted(targets), "diagnostics": diagnostics[:1600]})
                for state in states:
                    if paths := targets.get(state["name"]):
                        check()
                        _repair(worker, detail, project, state, paths, diagnostics, patches[state["name"]])
                worker.store.update_step(request_id, "submit", "running", "正在用原构建命令重新校验全部变更仓库")

        for state in states:
            if patches[state["name"]] and (report := java_code_checks.scan(project, state)):
                java_code_checks.verify_staged(report, state)
                state["java_code_check"] = report
            if _verify_workspace(state, set(patches[state["name"]])) != trees[state["name"]]:
                raise RuntimeError(f"{state['name']} 源码在构建期间发生变化，须重新校验")

        for state in states:
            if patches[state["name"]]:
                check()
                root = Path(state["worktree_path"])
                git(root, "commit", "--no-verify", "-m", f"fix(#{detail['work_item_id']}): 修复 PR 前 Java 编译错误")
                state["commit_hash"] = git(root, "rev-parse", "HEAD")
                if git(root, "rev-parse", "HEAD^{tree}") != trees[state["name"]]:
                    raise RuntimeError(f"{state['name']} 修复提交与构建验证的内容不一致")
                worker.store.add_event(request_id, "verification.repair_passed", f"{state['name']} 源码修复已通过构建",
                                       metadata={"commit": state["commit_hash"], "paths": sorted(patches[state["name"]])})
                patches[state["name"]].clear()
        return output
    finally:
        for state in states:
            if patch := patches[state["name"]]:
                root = Path(state["worktree_path"])
                if git(root, "rev-parse", "HEAD") == original_heads[state["name"]]:
                    source_repair._write_patch(root, patch, restore=True)
                    git(root, "--literal-pathspecs", "restore", "--staged", "--", *sorted(patch))
