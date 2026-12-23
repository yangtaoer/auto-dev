"""Read relevant local code, documents and skill references by path or keyword."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from app.config import ROOT, settings
from app.project_catalog import load_project_presets
from . import artifact_content, project_qa_material
from .codex_runner import CodexRunner


TEXT_SUFFIXES = {
    ".adoc", ".bat", ".c", ".cc", ".cfg", ".conf", ".cpp", ".cs", ".css", ".csv", ".go", ".gradle",
    ".h", ".html", ".ini", ".java", ".js", ".json", ".json5", ".jsx", ".kt", ".less", ".lua", ".md",
    ".markdown", ".mjs", ".php", ".properties", ".ps1", ".py", ".rb", ".rs", ".rst", ".scss",
    ".sh", ".sql", ".svelte", ".swift", ".toml", ".ts", ".tsx", ".txt", ".vue", ".xml", ".yaml", ".yml",
}
DOCUMENT_SUFFIXES = {".pdf", *project_qa_material.OFFICE_TYPES}
PRIVATE_PARTS = {
    ".git", ".ssh", ".gnupg", ".aws", ".azure", ".docker", ".kube", ".npm", ".gradle", ".m2", ".cache",
    ".venv", ".venv-runner", ".idea", ".hg", "__pycache__", "node_modules", "appdata", "secrets", "private",
    ".terraform", "credentials", "keyring", "wsl", "system volume information", "$recycle.bin", "dist", "build",
    "target", "vendor", "coverage", "backups", "windows", "program files", "program files (x86)", "programdata",
}
PRIVATE_NAME = re.compile(
    r"(?i)^(?:\.env(?:\.|$)|id_(?:rsa|ed25519|ecdsa)|auth\.json$|credentials?(?:[._-]|$)|"
    r"secrets?(?:[._-]|$)|token(?:[._-]|$)|.*\.(?:p12|pfx|pem|key|jks|keystore)$)"
)
CODE_NAMES = {"dockerfile", "makefile", "rakefile", "gemfile"}
FILE_LIMIT = 2 * 1024 * 1024


def search_terms(query: str) -> list[str]:
    tokens = re.findall(r"[\w.-]{2,72}", query.casefold(), re.UNICODE)
    terms = []
    for token in tokens[:12]:
        if token.strip("._-"):
            terms.append(token)
        if len(token) > 10 and re.search(r"[\u3400-\u9fff]", token):
            terms.extend(token[index:index + 4] for index in range(0, len(token) - 3, 3))
    return list(dict.fromkeys(terms))[:20]


def _safe_parts(path: Path) -> bool:
    return not any(part.casefold() in PRIVATE_PARTS or PRIVATE_NAME.match(part) for part in path.parts)


def _roots(candidates) -> list[Path]:
    result = []
    for candidate in candidates:
        try:
            path = Path(candidate).expanduser().resolve(strict=True)
            if not path.is_dir() or path == Path(path.anchor) or not _safe_parts(path):
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        if path not in result:
            result.append(path)
    return [root for root in result if not any(parent != root and root.is_relative_to(parent) for parent in result)]


def workspace_roots(codex_home: Path, workspaces: list[Path]) -> list[Path]:
    home = Path.home()
    candidates = [
        ROOT, settings.repository_dir, home / "Documents", home / "Desktop", home / "Downloads",
        home / "source" / "repos", codex_home / "worktrees", codex_home / "tfs-workspaces", *workspaces,
    ]
    for project in load_project_presets():
        candidates.extend(path for path in [project.get("repository_path"), *project.get("repository_paths", [])] if path)
    return _roots(candidates)


def project_roots(names: list[str]) -> list[Path]:
    """Try a narrow, trusted project match before scanning all workspaces."""
    if not 1 <= len(names) <= 3:
        return []
    return _roots(
        path for project in load_project_presets() if project.get("name") in names
        for path in (project.get("repository_path"), *(project.get("repository_paths") or [])) if path
    )


def skill_roots(codex_home: Path) -> list[Path]:
    installed = (codex_home / "plugins" / "cache").glob("*/*/*/skills")
    return _roots([codex_home / "skills", Path.home() / ".agents" / "skills", ROOT / ".agents" / "skills", *installed])


def _permitted(path: Path, roots: list[Path]) -> Path | None:
    try:
        resolved = path.resolve(strict=True)
        in_scope = any(resolved.is_relative_to(root) and _safe_parts(resolved.relative_to(root)) for root in roots)
        if not resolved.is_file() or not in_scope:
            return None
        return resolved if (resolved.suffix.casefold() in TEXT_SUFFIXES | DOCUMENT_SUFFIXES
                            or resolved.name.casefold() in CODE_NAMES) else None
    except (OSError, RuntimeError, ValueError):
        return None


def _text(path: Path) -> str:
    if path.suffix.casefold() in DOCUMENT_SUFFIXES:
        if path.stat().st_size > project_qa_material.MAX_FILE_BYTES:
            return ""
        result = project_qa_material.attachment(path.read_bytes(), path.name)
        return result.preview or result.preview_note
    with path.open("rb") as stream:
        raw = stream.read(FILE_LIMIT + 1)
    return artifact_content.decode_artifact_text(raw[:FILE_LIMIT], truncated=len(raw) > FILE_LIMIT)


def _source(path: Path, text: str, line: int, *, skill: bool = False) -> dict:
    return {
        "kind": "skill" if skill else "file",
        "title": path.name,
        "locator": str(path) + (f" · 第 {line} 行起" if line else ""),
        "body": CodexRunner._reply_text(text, 3800),
    }


def read_file(raw_path: str, roots: list[Path], skills: list[Path], *, start: int = 1, count: int = 80) -> dict:
    supplied = Path(raw_path)
    candidates = [supplied] if supplied.is_absolute() else [root / supplied for root in roots + skills]
    for candidate in candidates:
        path = _permitted(candidate, roots + skills)
        if path is not None:
            lines = _text(path).splitlines()
            if start > len(lines):
                raise ValueError("文件文字预览中找不到该行。")
            text = "\n".join(f"{number}: {line}" for number, line in enumerate(lines[start - 1:start - 1 + count], start))
            return _source(path, text, start, skill=any(path.is_relative_to(root) for root in skills))
    raise ValueError("没有找到可读取的代码或文档，请使用检索返回的完整路径。")


def _rg_filters(suffixes: set[str], roots: list[Path]) -> list[str]:
    filters = ["--no-config", "--hidden", "--no-ignore", "--color", "never"]
    for suffix in sorted(suffixes):
        filters.extend(("--iglob", "*" + suffix))
    for name in sorted(CODE_NAMES | {"SKILL.md"}):
        filters.extend(("--iglob", name))
    root_parts = {part.casefold() for root in roots for part in root.parts}
    for name in sorted(PRIVATE_PARTS - root_parts):
        filters.extend(("--iglob", "!**/" + name + "/**"))
    for pattern in ("!**/.env*", "!**/*credentials*", "!**/secrets*", "!**/id_rsa*", "!**/auth.json"):
        filters.extend(("--iglob", pattern))
    return filters


def _matches_rg(command: str, terms: list[str], roots: list[Path]) -> dict[Path, str]:
    args = ["--json", "--ignore-case", "--fixed-strings", "--max-count", "4",
            "--max-columns", "420", "--max-columns-preview", "--max-filesize", "2M"]
    patterns = [part for term in terms for part in ("-e", term)]
    try:
        run = subprocess.run([command, *_rg_filters(TEXT_SUFFIXES, roots), *args, *patterns, "--", *map(str, roots)],
                             capture_output=True, timeout=14, check=False,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        output = run.stdout
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or b""
    hits: dict[Path, str] = {}
    for line in output.splitlines():
        try:
            match = json.loads(line)
            if match["type"] == "match":
                data = match["data"]
                path = Path(data["path"]["text"])
                hits[path] = (hits.get(path, "") + data["lines"]["text"])[:2200]
        except (UnicodeError, ValueError, KeyError, TypeError):
            continue
    return hits


def _paths(command: str | None, roots: list[Path], terms: list[str]):
    if command:
        try:
            result = subprocess.run([command, "--files", *_rg_filters(TEXT_SUFFIXES | DOCUMENT_SUFFIXES, roots),
                                     "--", *map(str, roots)], capture_output=True, timeout=8, check=False,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            output = result.stdout
        except subprocess.TimeoutExpired as exc:
            output = exc.stdout or b""
        for raw in output.decode("utf-8", errors="replace").splitlines():
            if any(term in raw.casefold() for term in terms):
                yield Path(raw)
        return
    deadline = time.monotonic() + 10
    for root in roots:
        for directory, subdirs, filenames in os.walk(root, followlinks=False):
            subdirs[:] = [name for name in subdirs if name.casefold() not in PRIVATE_PARTS]
            if time.monotonic() >= deadline:
                return
            for name in filenames:
                yield Path(directory) / name


def search_files(terms: list[str], roots: list[Path], *, limit: int, skill: bool = False) -> list[dict]:
    if not terms or not roots:
        return []
    command = shutil.which("rg")
    matches = _matches_rg(command, terms, roots) if command else {}
    for path in _paths(command, roots, terms):
        matches.setdefault(path, "")

    def relevance(item):
        path, text = item
        filename = path.name.casefold()
        full = str(path).casefold() + " " + text.casefold()
        return sum((2 * (term in filename) + (term in full)) * min(len(term), 14) for term in terms)

    hits = []
    for candidate, _ in sorted(matches.items(), key=relevance, reverse=True):
        path = _permitted(candidate, roots)
        if not path:
            continue
        try:
            lines = _text(path).splitlines()
        except (OSError, ValueError):
            continue
        if not lines:
            continue
        index = max(range(len(lines)), key=lambda index: sum(term in lines[index].casefold() for term in terms))
        candidate_match = any(term in str(path).casefold() or term in lines[index].casefold() for term in terms)
        if candidate_match:
            start = max(0, index - 4)
            text = "\n".join(f"{number}: {line}" for number, line in enumerate(lines[start:index + 17], start + 1))
            hits.append(_source(path, text, start + 1, skill=skill))
            if len(hits) >= limit:
                break
    return hits
