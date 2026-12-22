"""Opt-in DevCore analysis from a bounded set of project-scoped Git evidence."""

from __future__ import annotations

from pathlib import Path
import re
import tempfile

from ..config import settings
from .intake import public_text
from .intake_brain import IntakeError
from .intake_knowledge import git, repositories, vocabulary


def extract(project, locations, query):
    repos = {p.name: p for p, _ in repositories(project)}
    hints = vocabulary(query)
    evidence = []
    for name, rev, path in locations[:4]:
        if name not in repos or not re.fullmatch("[a-f0-9]{40,64}", rev):
            continue
        if (
            path.startswith(("/", ":", "."))
            or ".." in path.split("/")
            or re.search(
                "password|secrets?|credential|config|private|token|password|jdbc|vendor|dist/",
                path,
                re.I,
            )
        ):
            continue
        raw = git(repos[name], "show", rev + ":" + path)
        lines = raw.splitlines()
        # Summarise relevant code paths with business strings, never send raw sources.
        seen = set()
        for i, line in enumerate(lines):
            if not any(h in line for h in hints) or len(line) > 500:
                continue
            window = "\n".join(lines[max(0, i - 3) : i + 4])
            labels = re.findall(r"[\u3400-\u9fff]{2,36}", window)
            phrases = tuple(
                dict.fromkeys(label for label in labels if vocabulary(label))
            )
            if not phrases or phrases in seen:
                continue
            seen.add(phrases)
            evidence.append(
                f"{rev[:9]} / 模块 {len(evidence) + 1} / 行 {i + 1} 附近："
                + "、".join(phrases[:10])
            )
            if len(seen) >= 8:
                break
    return evidence


def research(job, project, locations, query, cancelled):
    from .project_qa_runner import answer

    snippets = extract(project, locations, query)
    if not snippets:
        return {
            "ref": "代码核实",
            "fact": "本地基线没有匹配的证据，请核对模块或提供场景。",
        }
    request = {
        "history": [],
        "projects": [project["name"]],
        "model_config": job["model_config"],
        "local_knowledge": False,
        "sources": [
            {
                "kind": "file",
                "number": 1,
                "title": "已选项目 Git 基线的业务文字摘录",
                "body": "\n".join(snippets),
            }
        ],
        "question": "只读分析以下需求。只根据本项目摘录，提炼可支持的现状、相关入口、例外和仍缺的业务证据。"
        "不要执行操作，不把词语相邻当成权限已开通或功能已上线。只输出不超过400字的业务摘要，不含源码和个人信息。\n"
        + query,
    }
    with tempfile.TemporaryDirectory(
        dir=settings.data_dir, prefix="intake-read-"
    ) as temp:
        summary = answer(
            request, Path(temp), [], progress=lambda *a: None, cancelled=cancelled
        )
    if cancelled():
        raise IntakeError("已停止本次研究")
    return {
        "ref": "DevCore 只读核实 · " + locations[0][1][:9],
        "fact": public_text(summary, 800),
    }
