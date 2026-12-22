"""Project-scoped local retrieval. Only vocabulary and approved facts leave the index."""

from __future__ import annotations

import collections
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading

from .process_env import sanitized_process_env

LOG = logging.getLogger(__name__)
VOCAB = (
    "操作票 指令 复诵 下令 发令 受令 回令 监护 拟票 预发 审核 撤销 归档 作废 申请 签收 签到 "
    "通知 消息 弹窗 语音 个人 设置 开关 交接班 审批 查询 统计 明细 合计 总计 导出 权限 角色 "
    "单位 厂站 运维班 调度员 调度侧 厂站侧 值长 正值 副值 副职 受令端 发令端 班组 计划 关联 "
    "培训 考试 试卷 排班 休假 考核 绩效 折算 积分 云盘 上传 下载 预览 文件夹 自巡航 "
    "断面 指标 实时 越限 告警 刷新 采样 运行方式 拓扑 片区 日志 申请单 管辖 消缺 设备 "
    "停电 检修 变电站 天气 审计 模拟预演 在线统计 任务 报表 待办 自动发令 登录 AVC OMS"
).split()
WORD = re.compile("|".join(sorted(VOCAB, key=len, reverse=True)), re.I)
TOOLS = [
    {
        "name": name,
        "description": desc,
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 2, "maxLength": 120}
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    }
    for name, desc in [
        ("lookup_rules", "查当前项目的适用规则、入口、岗位字典及版本线索"),
        (
            "lookup_history",
            "查当前账号有权查看的相关交付、需求和验收经验，不表示当前业务规则",
        ),
        ("lookup_code", "从本机当前项目的目标分支索引查相邻业务模块，不返回源代码"),
    ]
]


def keywords(s):
    tokens = []
    for word in re.findall(r"[a-zA-Z][a-zA-Z0-9_]+|[\u3400-\u9fff]+", str(s)[:3000]):
        if word.isascii():
            tokens.append(word[:46].lower())
        else:
            tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
    return set(tokens)


def vocabulary(text):
    return list(dict.fromkeys(WORD.findall(text)))


def connect(path):
    c = sqlite3.connect(path, timeout=8)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(project UNINDEXED,
             source UNINDEXED, version UNINDEXED, words, detail UNINDEXED)""")
    return c


def git(path, *args):
    result = subprocess.run(
        ["git", "-C", str(path), "-c", "core.quotePath=false", *args],
        env=sanitized_process_env(),
        capture_output=True,
        timeout=40,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode and not (args[0] == "grep" and result.returncode == 1):
        raise ValueError("无法读取本地基线")
    return result.stdout.decode("utf-8", "replace")


def repositories(project):
    for raw in project.get("repository_paths") or [project.get("repository_path")]:
        if raw and Path(raw).is_dir():
            path = Path(raw)
            branch = (
                (project.get("repository_base_branches") or {}).get(path.name)
                or project.get("base_branch")
                or "dev"
            )
            yield path, branch


def index_project(c, project, stopped=lambda: False):
    """Update one repository atomically on movement of its locally available target reference."""
    key = project["project_key"]
    current = {
        row[0]: row[1]
        for row in c.execute(
            "SELECT DISTINCT source,version FROM terms WHERE project=?", (key,)
        )
    }
    keep = set()
    for path, branch in repositories(project):
        if stopped():
            return
        try:
            rev = ""
            for ref in ("refs/remotes/origin/" + branch, "refs/heads/" + branch):
                try:
                    rev = git(path, "rev-parse", "--verify", ref + "^{commit}").strip()
                    if re.fullmatch("[a-f0-9]{40,64}", rev):
                        break
                except ValueError:
                    continue
            if not rev:
                continue
            source = path.name
            keep.add(source)
            if current.get(source) == rev:
                continue
            raw = git(
                path,
                "grep",
                "--threads=1",
                "-I",
                "-o",
                "-E",
                "|".join(VOCAB),
                rev,
                "--",
                "*.vue",
                "*.html",
                "*.java",
                "*.jsp",
                "*.ts",
                "*.js",
                "*.xml",
                ":(exclude)**/vendor/**",
                ":(exclude)**/node_modules/**",
                ":(exclude)*.min.js",
                ":(exclude)**/dist/**",
                ":(exclude)**/target/**",
            )
            locations = collections.defaultdict(set)
            for line in raw.splitlines():
                src, _, match = line[len(rev) + 1 :].rpartition(":")
                if src and match in VOCAB:
                    locations[src].add(match)
            with c:
                c.execute(
                    "DELETE FROM terms WHERE project=? AND source=?", (key, source)
                )
                for src, terms in locations.items() or [("", set())]:
                    c.execute(
                        "INSERT INTO terms VALUES(?,?,?,?,?)",
                        (
                            key,
                            source,
                            rev,
                            " ".join(sorted(keywords(" ".join(terms)))),
                            json.dumps([src, sorted(terms)], ensure_ascii=False),
                        ),
                    )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            LOG.warning("未能索引项目 %s 的一个仓库", key)
    with c:
        for removed in set(current) - keep:
            c.execute("DELETE FROM terms WHERE project=? AND source=?", (key, removed))


def path_for_data():
    from ..config import settings

    path = settings.data_dir / "intake"
    path.mkdir(parents=True, exist_ok=True)
    return path / "knowledge.sqlite"


def refresh_index(stop, counts):
    from ..project_catalog import load_project_presets

    while not stop.is_set():
        try:
            c = connect(path_for_data())
            try:
                counts.update(
                    dict(
                        c.execute("SELECT project,count(*) FROM terms GROUP BY project")
                    )
                )
                for p in load_project_presets():
                    if stop.is_set():
                        break
                    if p.get("enabled", True):
                        index_project(c, p, stop.is_set)
                        key = p["project_key"]
                        counts[key] = c.execute(
                            "SELECT COUNT(*) FROM terms WHERE project=?", (key,)
                        ).fetchone()[0]
            finally:
                c.close()
        except Exception as exc:
            LOG.warning("知识索引更新失败 %s", type(exc).__name__)
        stop.wait(300)


def approved(project):
    """Only scoped, administrator-authored vocabulary. Never harvest accounts from test notes."""
    from ..config import settings

    rules = []
    dictionary = {}
    if "网络发令" in project["name"]:
        rules.append(
            {
                "name": "当前岗位",
                "text": "当前岗位随交接班变化。区分登录身份、当前岗位、所属单位和票据管辖，不从人员姓名推断权限。",
            }
        )
    if project["project_key"] == "chengdu-network-command":
        rules.append(
            {
                "name": "管辖关系",
                "text": "发令与受令关系有方向和业务上下文。层级可达不代表允许跨级操作。",
            }
        )
    if re.fullmatch(r"[\w.-]{1,96}", project["project_key"]):
        file = (
            settings.project_preset_dir.parent
            / "intake-knowledge"
            / (project["project_key"] + ".json")
        )
        if file.is_file():
            config = json.loads(file.read_text(encoding="utf-8-sig"))
            for entry in config.get("facts", []):
                if entry.get("active", True):
                    rules.append(
                        {"name": entry["name"][:50], "text": entry["text"][:500]}
                    )
            for k, v in config.get("dictionary", {}).items():
                if k in ("role", "unit", "state", "client", "module") and isinstance(
                    v, list
                ):
                    dictionary[k] = list(
                        dict.fromkeys(
                            t.strip()
                            for t in v
                            if isinstance(t, str) and 0 < len(t.strip()) <= 48
                        )
                    )[:80]
    return rules, dictionary


def scoped_context(job, project):
    facts, fields = approved(project)
    history = []
    for r in job.get("history", []):
        # Keep raw history off the model and the persistent index. Dates and provenance remain local.
        terms = vocabulary(
            r["title"]
            + " "
            + r["requirement_summary"]
            + " "
            + r.get("verified_scope", "")
        )
        if terms:
            history.append(
                {
                    "ref": "TFS #" + str(r["work_item_id"]),
                    "terms": terms[:30],
                    "focus": vocabulary(r.get("feedback_note", ""))[:10],
                    "date": r["updated_at"][:10],
                    "feedback": r.get("feedback") or "unverified",
                }
            )
    return {
        "key": project["project_key"],
        "history": history,
        "facts": facts,
        "dictionary": fields,
    }


def lookup(c, context, name, params):
    if (
        name not in {t["name"] for t in TOOLS}
        or not isinstance(params, dict)
        or set(params) != {"query"}
    ):
        raise ValueError("不可用工具或超出当前项目")
    q = params["query"]
    if not isinstance(q, str) or not 2 <= len(q) <= 120:
        raise ValueError("无效检索词")
    tokens = keywords(q)
    if not tokens:
        return []
    if name == "lookup_code":
        expr = " OR ".join('"' + t + '"' for t in sorted(tokens)[:48])
        hits = c.execute(
            """SELECT source,version,detail FROM terms WHERE project=? AND terms MATCH ?
                     ORDER BY rank LIMIT 14""",
            (context["key"], expr),
        ).fetchall()
        result = []
        for src, version, value in hits:
            path, words = json.loads(value)
            if len(words) < 2:
                continue
            result.append(
                {
                    "ref": f"本地代码 {version[:9]}",
                    "fact": "同一文件出现的业务词，仅供定位：" + "、".join(words[:18]),
                    "location": [src, version, path],
                }
            )
            if len(result) >= 4:
                break
        return result
    candidates = []
    if name == "lookup_history":
        for item in context["history"]:
            entry = "、".join(item["terms"])
            outcome = {"passed": "有通过记录", "failed": "曾未通过"}.get(
                item["feedback"], "未记录人工验收"
            )
            focus = "、".join(item.get("focus", []))
            suffix = f"反馈涉及{focus}。" if focus else ""
            candidates.append(
                (
                    entry + focus,
                    {
                        "ref": item["ref"],
                        "fact": f"{item['date']} 历史交付，{outcome}。涉及{entry}，需核对当前版本。"
                        + suffix,
                    },
                )
            )
    else:
        for f in context["facts"]:
            candidates.append(
                (f["name"] + " " + f["text"], {"ref": f["name"], "fact": f["text"]})
            )
    scored = sorted(
        ((len(keywords(s) & tokens), i, r) for i, (s, r) in enumerate(candidates)),
        key=lambda p: -p[0],
    )
    return [r for score, _, r in scored if score][:4]


def serve():
    """stdio transport. Trusted launcher supplies the immutable scope before MCP initialization."""
    context = json.loads(sys.stdin.readline())
    c = connect(sys.argv[1])
    c.execute("PRAGMA query_only=ON")
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        reply = {"id": request["id"], "jsonrpc": "2.0"}
        op = request["method"]
        if op == "initialize":
            reply["result"] = {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "autodev-knowledge", "version": "1"},
                "capabilities": {"tools": {}},
            }
        elif op == "tools/list":
            reply["result"] = {"tools": TOOLS}
        elif op == "tools/call":
            try:
                p = request["params"]
                data = lookup(c, context, p["name"], p["arguments"])
                reply["result"] = {
                    "content": [
                        {"type": "text", "text": json.dumps(data, ensure_ascii=False)}
                    ]
                }
            except (ValueError, KeyError, TypeError):
                reply["result"] = {
                    "isError": True,
                    "content": [{"type": "text", "text": "查询被拒绝"}],
                }
        elif op == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": "unsupported"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)
    c.close()


class Knowledge:
    def __init__(self, job, project):
        self.context = scoped_context(job, project)
        self.sequence = 0
        self.sources = []
        self.locations = []

    def __enter__(self):
        from ..config import ROOT

        cmd = (
            "import sys;sys.path.insert(0,"
            + repr(str(ROOT))
            + ");from app.services.intake_knowledge import serve;serve()"
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"SYSTEMROOT", "TEMP", "TMP", "WINDIR", "LANG", "PATH"}
        }
        self.child = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                "-u",
                "-c",
                cmd,
                str(path_for_data()),
            ],
            text=True,
            encoding="utf-8",
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.timer = threading.Timer(480, self.child.kill)
        self.timer.daemon = True
        self.timer.start()
        try:
            self.child.stdin.write(json.dumps(self.context, ensure_ascii=False) + "\n")
            self.rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "AutoDev", "version": "1"},
                },
            )
            self.rpc("notifications/initialized", {}, True)
            self.tools = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["inputSchema"],
                    },
                }
                for t in self.rpc("tools/list", {})["tools"]
            ]
            return self
        except Exception:
            self.__exit__()
            raise

    def rpc(self, method, params, notify=False):
        self.sequence += 1
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            msg["id"] = self.sequence
        self.child.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.child.stdin.flush()
        if notify:
            return
        result = json.loads(self.child.stdout.readline())
        if result["id"] != self.sequence or "error" in result:
            raise ValueError("本机知识服务返回异常")
        return result["result"]

    def search(self, name, query):
        data = self.rpc("tools/call", {"name": name, "arguments": query})
        if data.get("isError"):
            return []
        results = json.loads(data["content"][0]["text"])
        for item in results:
            location = item.pop("location", None)
            if location and location not in self.locations:
                self.locations.append(location)
            if item not in self.sources:
                self.sources.append(item)
        return results

    def prefetch(self, query):
        for t in TOOLS:
            self.search(t["name"], {"query": query[:120].strip().ljust(2)})
        return self.sources

    def __exit__(self, *args):
        self.timer.cancel()
        self.child.stdin.close()
        try:
            self.child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()
        self.child.stdout.close()


if __name__ == "__main__":
    serve()
