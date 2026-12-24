"""Isolated SonarJava analysis. No scanner upload, project build or remote credentials."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
from functools import lru_cache
from pathlib import Path, PurePosixPath

import httpx

from ..config import ROOT, settings
from .command_logs import progress_text
from .process_env import sanitized_process_env
from .sonar_learning import RULE, RULE_HINTS

TOOLS = ROOT / "local-runner" / "java-checks"
JAVA_PLUGIN = "6.5.1.22586"
_CORE = "4.12.0.18542"
_JARS = (
    ("sonarlint/core", "sonarlint-client-api", _CORE, "b0805058a2e554ecb3a93a6830687bac325b449e5fb198673f42c7f29ab14bca"),
    ("sonarlint/core", "sonarlint-core", _CORE, "73023ba5ced4b1f3b63f35ec751458e30e15330b23d50922fac06820357d10e2"),
    ("java", "sonar-java-plugin", JAVA_PLUGIN, "8e8deae3d576f5c5f659d1efab3592208a138cb9f4d391a615d2bc8850128423"),
)
_LOCK = threading.Lock()


def _artifact(cache: Path, group: str, name: str, version: str, digest: str) -> Path:
    file = cache / f"{name}-{version}.jar"
    if file.is_file() and hashlib.sha256(file.read_bytes()).hexdigest() == digest:
        return file
    suffix = f"org/sonarsource/{group}/{name}/{version}/{file.name}"
    for mirror in ("https://repo.maven.apache.org/maven2", "https://maven.aliyun.com/repository/central"):
        try:
            response = httpx.get(f"{mirror}/{suffix}", timeout=40)
            response.raise_for_status()
        except httpx.HTTPError:
            continue
        if hashlib.sha256(response.content).hexdigest() != digest:
            raise RuntimeError(f"SonarJava 依赖 {file.name} 校验失败")
        with tempfile.TemporaryDirectory(dir=cache) as directory:
            pending = Path(directory) / file.name
            pending.write_bytes(response.content)
            pending.replace(file)
        return file
    raise RuntimeError(f"无法获取 SonarJava 依赖 {file.name}，请核对执行器网络或预置固定版本缓存")


def _command() -> list[str]:
    home = os.environ.get("AUTODEV_SONAR_JAVA_HOME") or os.environ.get("JAVA_HOME")
    path = str(Path(home) / "bin") if home else None
    java, javac = shutil.which("java", path=path), shutil.which("javac", path=path)
    if not java or not javac:
        raise RuntimeError("SonarJava 本地扫描需要完整 JDK，请配置 AUTODEV_SONAR_JAVA_HOME")
    cache = (settings.data_dir / "java-checks-tools" / "sonar").resolve()
    with _LOCK:
        cache.mkdir(parents=True, exist_ok=True)
        api, core, plugin = [_artifact(cache, *spec) for spec in _JARS]
        classpath = os.pathsep.join(map(str, (api, core)))
        source = TOOLS / "SonarPreflight.java"
        key = hashlib.sha256(source.read_bytes() + classpath.encode() + javac.encode()).hexdigest()[:20]
        classes = cache / key
        if not (classes / "SonarPreflight.class").is_file():
            with tempfile.TemporaryDirectory(dir=cache) as temp:
                pending = Path(temp) / key
                pending.mkdir()
                compiled = subprocess.run(
                    [javac, "-encoding", "UTF-8", "-proc:none", "-cp", classpath, "-d", str(pending), str(source)],
                    env=sanitized_process_env(), cwd=temp, capture_output=True, timeout=45,
                )
                if compiled.returncode:
                    raise RuntimeError("SonarJava 本地扫描器编译失败，请检查执行器 JDK")
                if not classes.exists():
                    pending.rename(classes)
    return [java, "-Xmx768m", "-Dfile.encoding=UTF-8", "-cp", classpath + os.pathsep + str(classes),
            "SonarPreflight", str(plugin)]


def _decode(text: str) -> str:
    return base64.b64decode(text, validate=True).decode("utf-8")


@lru_cache(maxsize=48)
def _classpath(maven: str, module: str, poms: tuple[tuple[str, bytes], ...]) -> tuple[str, ...]:
    """Only inspect the target branch's POM chain, offline and outside the task checkout."""
    with tempfile.TemporaryDirectory(prefix="autodev-sonar-maven-") as directory:
        root = Path(directory)
        for name, data in poms:
            path = (root / name).resolve()
            if not path.is_relative_to(root.resolve()):
                raise ValueError("非法 Maven 模块路径")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        cwd = root / module
        result = subprocess.run(
            [maven, "-B", "-o", "-N", "-ntp", "-q",
             "org.apache.maven.plugins:maven-dependency-plugin:3.6.1:build-classpath", "-Dmdep.outputFile=cp.txt"],
            cwd=cwd, env=sanitized_process_env(), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45,
        )
        if result.returncode:
            raise RuntimeError("本地 Maven 依赖未就绪")
        entries = (cwd / "cp.txt").read_text(encoding="utf-8").strip().split(os.pathsep)
        return tuple(p for p in entries if p.lower().endswith(".jar") and Path(p).is_absolute()
                     and not any(c in p for c in ",\r\n*?"))


def libraries(state: dict, files: dict, read_tree) -> tuple[list[str], str]:
    maven = shutil.which("mvn.cmd" if os.name == "nt" else "mvn")
    if not maven or not state.get("worktree_path"):
        return [], "source"
    modules = set()
    for name in files:
        parts = PurePosixPath(name).parts
        modules.add(PurePosixPath(*parts[:parts.index("src")]) if "src" in parts else PurePosixPath("."))
    jars = {}
    resolved = 0
    for module in sorted(modules):
        try:
            poms = []
            for parent in (module, *module.parents):
                path = (parent / "pom.xml").as_posix()
                if data := read_tree(Path(state["worktree_path"]), state["base_commit"], path):
                    poms.append((path, data))
            if not poms:
                continue
            paths = _classpath(maven, str(PurePosixPath(poms[0][0]).parent), tuple(poms))
            available = [path for path in paths if Path(path).is_file()]
            jars.update(dict.fromkeys(available))
            if available and len(available) == len(paths):
                resolved += 1
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            continue
    coverage = "maven" if resolved == len(modules) else ("partial" if jars else "source")
    return list(jars), coverage


def _results(output: str, trees: dict[str, dict], rules: set[str], required: set[str]):
    findings = {tree: [] for tree in trees}
    done = {}
    missing = set()
    for line in output.splitlines():
        fields = line.split("\t")
        if fields[0] == "done" and len(fields) == 3:
            done[fields[1]] = int(fields[2])
        elif fields[0] == "missing" and len(fields) == 2:
            missing.update(fields[1].split(","))
        elif fields[0] == "issue" and len(fields) == 8:
            _, tree, rule, kind, number, path, message, related = fields
            path = _decode(path)
            if tree not in trees or path not in trees[tree] or rule not in rules or int(number) <= 0:
                raise RuntimeError("SonarJava 返回未登记的文件、行号或规则")
            # Keep literals and other source excerpts out of delivery events and the next prompt.
            diagnostic = _decode(message)
            hint = RULE_HINTS.get(rule) or progress_text(re.sub(r'"[^"]*"', '"…"', diagnostic), 300)
            occurrences = re.search(r' (?:\d+) times?\.$', diagnostic) if rule == "java:S1192" else None
            if occurrences:
                diagnostic = diagnostic[:occurrences.start()]
            findings[tree].append({
                "tool": "SonarJava", "rule": rule, "path": path, "line": int(number),
                "category": kind, "message": hint, "_signature": hashlib.sha256(diagnostic.encode()).digest(),
                "_occurrences": int(occurrences[0].split()[0]) if occurrences else 0,
                "_related": tuple(int(n) for n in related.split(",") if n),
                "severity": "error" if kind in {"BUG", "VULNERABILITY", "CODE_SMELL"} else "warning",
            })
        else:
            raise RuntimeError("SonarJava 扫描报告格式异常")
    if done != {tree: len(files) for tree, files in trees.items() if files}:
        raise RuntimeError("SonarJava 未完整分析基线和变更文件")
    if missing & required:
        raise RuntimeError("SonarJava 缺少内置规则 " + ", ".join(sorted(missing & required)[:10]))
    return findings["baseline"], findings["candidate"], {
        "version": JAVA_PLUGIN, "active_rules": len(rules - missing), "unsupported_rules": sorted(missing),
        "extra_rules": sorted(rules - required - missing),
    }


def analyze(before: dict[str, bytes], after: dict[str, bytes], extra_rules: list[str], libraries=()):
    """Compare both snapshots in one JVM with exactly the same rule parameters."""
    profile = (TOOLS / "sonar-java.tsv").read_text(encoding="utf-8").splitlines()
    required = {line.split("\t")[0] for line in profile}
    if len(required) != 356 or not all(RULE.fullmatch(key) for key in required):
        raise RuntimeError("SonarJava 规则快照不完整")
    extras = {key for key in extra_rules if isinstance(key, str) and RULE.fullmatch(key)} - required
    trees = {"baseline": before, "candidate": after}
    with tempfile.TemporaryDirectory(prefix="autodev-sonar-") as directory:
        root = Path(directory)
        for tree, files in trees.items():
            for name, data in files.items():
                target = (root / tree / name).resolve()
                if not target.is_relative_to(root.resolve() / tree):
                    raise RuntimeError("SonarJava 文件超出扫描目录")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        (root / "rules.tsv").write_text("\n".join(profile + sorted(extras)), encoding="utf-8")
        if libraries:
            (root / "libraries.txt").write_text("\n".join(libraries), encoding="utf-8")
        result = subprocess.run(_command(), cwd=root, capture_output=True, stdin=subprocess.DEVNULL,
                                env=sanitized_process_env(), timeout=180)
        if result.returncode:
            raise RuntimeError(f"SonarJava 分析失败（退出码 {result.returncode}），请检查 JDK 8/11、Java 语法版本和工具缓存")
        return _results(result.stdout.decode("utf-8"), trees, required | extras, required)
