"""Tianfu starter configuration is delivered from the isolated workspace, never a PR."""
from __future__ import annotations

import hashlib
from pathlib import Path

from ..config import settings
from .artifact_contract import delivery_only_config, tianfu_starter
from .commit_policy import assert_delivery_history, committable_changes
from .delivery import git


def separate_starter_configs(worker, request_id: str, project: dict, states: list[dict], gate: dict) -> int:
    """Capture the checked files before any repository is committed or pushed."""
    if project.get("project_key") != "tianfu-section" or project.get("simulation_mode"):
        return 0
    assets = gate.get("delivery_assets") or []
    total = 0
    for state in states:
        name = state["name"]
        if not tianfu_starter(project, name) or not state.get("changed_files"):
            continue
        root = Path(state["worktree_path"]).resolve()
        workspace = settings.worktree_dir.resolve() / request_id
        if root != workspace / name or workspace.parent != settings.worktree_dir.resolve():
            raise RuntimeError("仅允许在本任务的隔离 Starter 工作区归集独立配置")
        assert_delivery_history(root, state["base_commit"], project=project)
        configs = {item["path"]: item for item in assets
                   if item["repository"] == name and item["kind"] == "config"}
        paths = [path for path in state["changed_files"]
                 if delivery_only_config(project, name, path, declared_kind=configs.get(path, {}).get("kind", ""))]
        if not paths:
            continue

        worker._check_cancelled(request_id)
        if git(root, "branch", "--show-current") != state["branch"]:
            raise RuntimeError("Starter 分支已变化，未移动配置")
        saved = {}
        for path in paths:
            source = root / path
            if path not in configs or not source.is_file() or source.resolve() != source:
                raise RuntimeError(f"请在隔离仓库提供可交付的配置模板，不能直接删除或链接配置：{name}/{path}")
            if (git(root, "--literal-pathspecs", "diff", "--cached", "--name-only", "--", path)
                    and git(root, "--literal-pathspecs", "diff", "--name-only", "--", path)):
                raise RuntimeError(f"配置文件另有未暂存的修改，已保留现场：{name}/{path}")
            saved[path] = hashlib.sha256(source.read_bytes()).digest()

        service = worker.artifacts
        ids = service.collect_changed_assets(
            request_id, root, state["base_commit"], project, repository_name=name,
            declared_assets=[configs[path] for path in paths], changed_paths=paths,
        )
        recorded = {(a["name"], a["id"]) for a in (worker.store.detail(request_id) or {}).get("artifacts", [])
                    if a.get("kind") == "config"}
        if len(ids) != len(paths) or any((f"{name}/{path}", aid) not in recorded for path, aid in zip(paths, ids)):
            raise RuntimeError("Starter 配置未完整归集，已停止提交")
        for path in paths:
            template = service.request_dir(request_id) / "config" / name / path
            configs[path]["delivery_sha256"] = hashlib.sha256(template.read_bytes()).hexdigest()
        # Retain originals (including untracked templates) outside Git and outside
        # the downloadable directory. Only the redacted artifact is distributed.
        archive = workspace / ".starter-config" / name
        if archive.resolve() != archive or archive.exists():
            raise RuntimeError("独立配置备份目录异常或已存在，已保留现场")
        archive.mkdir(parents=True, mode=0o700)
        for path in paths:
            source = root / path
            if source.resolve() != source or hashlib.sha256(source.read_bytes()).digest() != saved[path]:
                raise RuntimeError(f"归集期间配置内容变化，已停止提交：{name}/{path}")
            backup = archive / path
            backup.parent.mkdir(parents=True, exist_ok=True)
            source.rename(backup)
            # Restore tracked defaults for the exact same build the PR will see.
            if git(root, "--literal-pathspecs", "ls-tree", "--name-only", "HEAD", "--", path):
                git(root, "--literal-pathspecs", "restore", "--source=HEAD", "--staged", "--worktree", "--", path)
            elif git(root, "--literal-pathspecs", "ls-files", "--", path):
                git(root, "--literal-pathspecs", "restore", "--source=HEAD", "--staged", "--", path)

        code = [path for path in state["changed_files"] if path not in saved]
        if set(committable_changes(root, state["base_commit"])) != set(code):
            raise RuntimeError(f"{name} 归集独立配置后代码范围已变化，已停止提交")
        state["delivery_only_configs"] = paths
        state["changed_files"] = code
        if not code:
            state["status"] = "config_only"
        total += len(paths)
        worker.store.add_event(
            request_id, "delivery.config_only",
            f"{name} 的 {len(paths)} 份配置已归集为独立交付物，不提交至总部仓库",
            metadata={"repository": name, "paths": paths, "artifact_ids": ids},
        )
    if total:
        worker.store.update_request(request_id, repository_states=states, quality_gate_result=gate)
    return total
