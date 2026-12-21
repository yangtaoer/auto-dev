"""Select current delivery SQL and check the entire batch before connecting to 14."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
import subprocess
from pathlib import Path
import re

from .artifact_content import ArtifactContentError, decode_artifact_text, read_artifact_bytes
from .artifact_contract import safe_asset_path
from .delivery_sql import (SQL_BUNDLE_HEADER, SQL_BUNDLE_NAME, JOINT_SQL_BUNDLE_NAME,
                           delivery_script_problem, sql_bundle_sections)


REGIONS = {
    "cq": ("CQ_OPCARD", "CQ_PLATFORM"),
    "sd": ("SCWLXL_OPCARD", "SCWLXL_PLATFORM"),
    "cd": ("SCCDWLXL_OPCARD", "SCCDWLXL_PLATFORM"),
    "ga": ("GAWLXL_OPCARD", "GAWLXL_PLATFORM"),
    "nc": ("SCNC_OPCARD", "SCNC_PLATFORM"),
    "ab": ("SCAB_OPCARD", "SCAB_PLATFORM"),
}
_SKIP_PATH = re.compile(
    r"(?:^|[/_. -])(?:roll[_ -]?back|revert|undo|downgrade|down|restore|cleanup|check|verify|precheck|"
    r"snapshot|test|demo|sample|R\d+(?:\.\d+)*)(?:$|[/_. -])|回滚|回退|撤销|降级|预检|造数|清理脚本", re.I)
_SKIP_PURPOSE = re.compile(r"^(?:仅供|单独|独立|历史|用于|旧版|仅|手工|手动|\s|【|\[)*(?:回滚|回退|撤销|降级|预检|核查|验证|清理|造数|rollback|undo|revert|downgrade|check\b)", re.I)
_TOKEN = re.compile(r"""--[^\r\n]*|/\*.*?\*/|'(?:''|[^'])*'|"(?:""|[^"])*"|;|[^'"/;-]+|[-/]""", re.S)
_PLACEHOLDER = re.compile(r"\$\{([a-zA-Z_]\w*)\}")
_IDENTIFIER = re.compile(r"[A-Za-z_][a-zA-Z0-9_$]*")
_TAG = re.compile(r"(?im)^\s*--\s*autodev14\s*:\s*(forward|skip|rollback|check|install|upgrade)\s*$")


# sqlglot's unsupported-dialect warnings can include the statement text.
logging.getLogger("sqlglot").setLevel(logging.ERROR)


class Sql14Error(RuntimeError):
    pass


@dataclass(frozen=True)
class Source:
    name: str
    purpose: str
    text: str


def sources(detail: dict, root: Path, limit: int) -> list[Source]:
    """Never scan the checkout, deployment package, parent joint task or previous requests."""
    request_id = str(detail["id"])
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", request_id):
        raise Sql14Error("任务标识无效")
    scripts = [a for a in detail.get("artifacts") or [] if a.get("kind") == "sql"]
    declared = {f"{x['repository']}/{x['path']}": str(x.get("purpose") or "")
                for x in (detail.get("quality_gate_result") or {}).get("delivery_assets") or []
                if x.get("kind") == "sql"}
    if not scripts:
        if declared:
            raise Sql14Error("本次声明的 SQL 尚未归集，未执行")
        return []
    files = [a for a in scripts if a["name"] not in (SQL_BUNDLE_NAME, JOINT_SQL_BUNDLE_NAME)]
    bundle = [a for a in scripts if a["name"] == SQL_BUNDLE_NAME]
    folder = (root / request_id).resolve()
    if folder.parent != root.resolve():
        raise Sql14Error("SQL 来源不属于当前任务")
    selected: dict[str, Source] = {}
    remaining = limit
    if not files and not bundle:
        raise Sql14Error("缺少当前项目独立交付的 SQL，不能使用其他项目的联合脚本")
    for item in files or bundle:
        name = item["name"]
        if (item.get("request_id") not in (None, request_id) or not safe_asset_path(name)
                or not name.lower().endswith(".sql") or "\\" in name or ":" in name):
            raise Sql14Error("SQL 来源标识无效")
        candidate = (folder / name if name == SQL_BUNDLE_NAME else folder / "sql" / name).resolve()
        if not candidate.is_relative_to(folder):
            raise Sql14Error("交付 SQL 路径越界")
        if candidate.is_file():
            item = {**item, "local_path": str(candidate)}
        elif item.get("local_path") and not Path(item["local_path"]).resolve().is_relative_to(folder):
            item = {**item, "local_path": ""}
        try:
            raw = read_artifact_bytes(item, root, remaining + 1)
            remaining -= len(raw)
            if remaining < 0:
                raise Sql14Error("本次 SQL 文件大小超出交付限制")
            text = decode_artifact_text(raw).lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        except (OSError, ArtifactContentError) as exc:
            raise Sql14Error(f"无法读取本次交付 SQL：{name}") from exc
        for state in detail.get("repository_states") or []:
            if not name.startswith(str(state.get("name")) + "/") or not state.get("commit_hash"):
                continue
            revision = str(state["commit_hash"])
            worktree = Path(state.get("worktree_path") or "")
            if not re.fullmatch("[0-9a-f]{40}", revision) or not state.get("worktree_path") or not worktree.is_dir():
                raise Sql14Error("SQL 对应的提交现场不可用")
            try:
                git = subprocess.run(["git", "-C", str(worktree), "show", revision + ":" + name.split("/", 1)[1]],
                                     capture_output=True, timeout=30, check=True)
                frozen = decode_artifact_text(git.stdout).lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
            except (ArtifactContentError, OSError, subprocess.SubprocessError):
                raise Sql14Error(f"无法读取本次提交中的 SQL：{name}") from None
            if frozen != text:
                raise Sql14Error(f"SQL 与本次提交不一致：{name}")
        bundled = text.partition("\n")[0] == SQL_BUNDLE_HEADER
        if name == SQL_BUNDLE_NAME and not bundled:
            raise Sql14Error("合并 SQL 缺少来源标识")
        sections = sql_bundle_sections(text) if bundled else [(name, declared.get(name, ""), text)]
        if not sections:
            raise Sql14Error("合并 SQL 无可识别来源")
        for label, purpose, sql in sections:
            if not safe_asset_path(label) or not label.lower().endswith(".sql") or "\\" in label:
                raise Sql14Error("合并 SQL 源路径无效")
            entry = Source(label, declared.get(label, purpose), sql)
            if selected.setdefault(label, entry) != entry:
                raise Sql14Error(f"同名 SQL 的内容不一致：{label}")
    if set(declared) - selected.keys():
        raise Sql14Error("缺少本次声明的交付 SQL")
    if declared and selected.keys() - set(declared):
        raise Sql14Error("本次 SQL 与任务交付清单不一致")
    return [selected[key] for key in declared] if declared else list(selected.values())


def _split(source: str, schemas: tuple[str, str]):
    mapping = dict(BIZ_SCHEMA=schemas[0], TH_DC_DCS_DATAUSER=schemas[0],
                   PLATFORM_SCHEMA=schemas[1], SCHEMA_THCLOUD=schemas[1])
    parts, end = [], 0
    for token in _TOKEN.finditer(source):
        v = token.group()
        if (token.start() != end or source.startswith(("/*!", "/*M!", "/*m!"), token.start())
                or v == "/" and source.startswith("/*", token.start())):
            raise Sql14Error("存在不完整或不可执行的 SQL 字面量或注释")
        end = token.end()
        if v == ";":
            if statement := "".join(parts).strip():
                yield statement
            parts = []
        elif v.startswith(("--", "/*")):
            parts.append(" ")
        elif v.startswith(("'", '"')):
            parts.append(v)
        else:
            v = _PLACEHOLDER.sub(lambda m: mapping.get(m[1], m[0]), v)
            if any(marker in v for marker in ("$"+"{", "#{", "@", "\x00", chr(96), "*/")):
                raise Sql14Error("存在未解析的变量或外部对象引用")
            parts.append(v)
    if end != len(source):
        raise Sql14Error("SQL 字符串未闭合")
    if statement := "".join(parts).strip():
        yield statement


def _checked(statement: str, schemas: tuple[str, str]):
    """Keep the original DM syntax after checking the parsed targets."""
    import sqlglot
    from sqlglot import exp
    try:
        trees = sqlglot.parse(statement, read="oracle", error_level=sqlglot.ErrorLevel.RAISE)
        if len(trees) != 1 or not trees[0]:
            raise ValueError()
        node = trees[0]
    except Exception:
        raise Sql14Error("无法识别达梦 SQL 结构") from None
    if isinstance(node, exp.Select):
        return None
    kind = str(node.args.get("kind") or "").upper()
    if isinstance(node, exp.Create):
        if (node.args.get("replace") or kind not in {"TABLE", "INDEX"}
                or node.args.get("expression") or node.args.get("properties")):
            raise Sql14Error("仅自动创建常规业务表和索引")
    elif isinstance(node, exp.Alter):
        actions = node.args.get("actions") or []
        if (kind != "TABLE" or not actions or not all(isinstance(a, (exp.ColumnDef, exp.Schema, exp.AddConstraint)) for a in actions)
                or not re.search(r"\bADD\b", statement, re.I)):
            raise Sql14Error("ALTER 仅支持新增字段或约束")
    elif isinstance(node, exp.Comment):
        parts = [piece.name for piece in node.this.parts]
        if kind not in ("COLUMN", "TABLE") or len(parts) not in ({2, 3} if kind == "COLUMN" else {1, 2}):
            raise Sql14Error("仅支持表与列注释")
        if kind == "COLUMN" and len(parts) == 3 and parts[0].upper() not in schemas:
            raise Sql14Error("列注释引用了其他项目")
    elif isinstance(node, (exp.Update, exp.Delete)):
        predicate = node.args.get("where")
        if not predicate or not predicate.find(exp.Column):
            raise Sql14Error("不自动执行没有 WHERE 的更新或删除")
    elif not isinstance(node, (exp.Insert, exp.Merge)):
        raise Sql14Error("禁止执行回退、删除结构、授权、过程或数据库管理命令")
    tables = list(node.find_all(exp.Table))
    if not tables and not isinstance(node, exp.Comment):
        raise Sql14Error("缺少项目内目标表")
    for table in tables:
        if (table.catalog or (table.db and table.db.upper() not in schemas)
                or not isinstance(table.this, exp.Identifier) or not _IDENTIFIER.fullmatch(table.name)
                or table.name.upper().startswith(("SYS", "DBA_", "V$", "ALL_", "USER_"))):
            raise Sql14Error("SQL 包含越界或无法确认的表")
    if any(item.args.get("replace") or item.args.get("overwrite") for item in node.find_all(exp.Insert)):
        raise Sql14Error("不执行覆盖写入")
    for column in node.find_all(exp.Column):
        if column.catalog or (column.db and column.db.upper() not in schemas):
            raise Sql14Error("列引用了其他项目")
    for func in node.find_all(exp.Anonymous):
        if func.name.upper() not in {"SYSDATE", "SYS_GUID", "NVL", "NVL2", "TO_DATE", "TO_CHAR", "TO_TIMESTAMP", "TO_NUMBER", "INSTR", "DECODE", "LENGTHB"}:
            raise Sql14Error("SQL 包含未支持的函数")
    if any(isinstance(x, (exp.Command, exp.Drop, exp.Into, exp.Dot)) for x in node.walk()):
        raise Sql14Error("SQL 包含不支持的操作")
    return "ddl" if isinstance(node, (exp.Create, exp.Alter, exp.Comment)) else "dml"


def plan(scripts: list[Source], area: str) -> tuple[list[dict], list[str]]:
    if area not in REGIONS:
        raise Sql14Error("当前区域尚未登记达梦模式")
    selected, ignored, routes = [], [], set()
    for src in scripts:
        tags = set(_TAG.findall(src.text.lower()))
        if re.search(r"(?im)^\s*--\s*autodev14\s*:", src.text) and not tags:
            raise Sql14Error(f"{src.name} 含无法识别的部署指令")
        if (_SKIP_PATH.search(src.name) or _SKIP_PURPOSE.search(src.purpose.strip())
                or re.search(r"^(?:.{1,30}的)?(?:回退脚本|回滚脚本|回退至|回滚至|撤销本次|rollback\b)", src.purpose, re.I)
                or tags.intersection({"skip", "rollback", "check"})):
            ignored.append(src.name)
            continue
        if "install" in tags or re.search(r"(^|[._/-])install[._/-]", src.name, re.I):
            routes.add("install")
        if "upgrade" in tags or re.search(r"(^|[._/-])upgrade[._/-]", src.name, re.I):
            routes.add("upgrade")
        chunks = []
        try:
            if delivery_script_problem("sql", src.text):
                raise Sql14Error("交付 SQL 未通过直接语句与字段注释复核")
            for stmt in _split(src.text, REGIONS[area]):
                category = _checked(stmt, REGIONS[area])
                if category:
                    chunks.append([category, stmt])
            if not chunks:
                ignored.append(src.name)
                continue
        except Sql14Error as exc:
            raise Sql14Error(f"{src.name} 第 {len(chunks)+1} 条：{exc}") from None
        digest = hashlib.sha256("\n;\n".join(x[1] for x in chunks).encode()).hexdigest()
        selected.append({"name": src.name, "sha256": digest, "statements": chunks})
    if len(routes) > 1:
        raise Sql14Error("安装与升级路径同时出现，请将不适用的路径标记为 -- autodev14: skip")
    return selected, ignored
