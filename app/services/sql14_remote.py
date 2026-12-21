"""Runs on 14 via the existing authenticated connection. SQL travels on stdin."""
from __future__ import annotations

import base64
from collections import Counter
from contextlib import contextmanager
import json
from pathlib import Path
import re
import select
import subprocess
import tempfile


class ApplyError(Exception):
    pass


def encoded(value):
    return base64.b64encode(value.encode("utf8")) + b"\n"


@contextmanager
def database(payload, jdk_image, user, password):
    # Neither the project credential nor SQL text is put in arguments, logs or receipts.
    with tempfile.TemporaryDirectory(prefix="autodev-sql14-") as name:
        path = Path(name)
        (path / "Sql14Jdbc.java").write_text(payload["bridge"], encoding="utf8")
        cmd = ["docker", "run", "--rm", "-i", "--pull", "never", "--network", "host",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "--read-only", "--tmpfs", "/tmp:rw,size=128m", "--memory", "512m",
               "-v", f"{path}:/src:ro", "-v", "/opt/dmdbms/drivers/jdbc/Dm7JdbcDriver17.jar:/driver.jar:ro",
               jdk_image, "sh", "-ec", "javac -encoding UTF-8 -d /tmp /src/Sql14Jdbc.java && "
               "exec java -Xmx192m -Dfile.encoding=UTF-8 -cp /tmp:/driver.jar Sql14Jdbc"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            def exchange(data):
                proc.stdin.write(data)
                proc.stdin.flush()
                if not select.select([proc.stdout], [], [], 240)[0]:
                    raise ApplyError("数据库响应超时，请核对执行记录")
                return proc.stdout.readline(100).decode("ascii", "replace").strip()
            try:
                if exchange(encoded(user) + encoded(password)) != "READY":
                    raise ApplyError("14 数据库连接或身份核对失败")
                def send(statements):
                    return exchange(str(len(statements)).encode() + b"\n" +
                                    b"".join(encoded(statement) for statement in statements))
                yield send
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()


def execute_groups(files, ledger, save, send, build):
    """Record in-flight work first. Never replay a group after an uncertain commit."""
    totals = Counter()
    for index, item in enumerate(files, 1):
        key, statements = item["sha256"], item["statements"]
        record = ledger.setdefault(key, {"done": 0})
        if record.get("pending"):
            raise ApplyError(f"脚本 {index} 第 {record['done']+1} 条上次执行结果不明，须人工核实后接续")
        if record["done"] == len(statements):
            totals["reused"] += 1
            continue
        while record["done"] < len(statements):
            start = record["done"]
            end = start + 1
            if statements[start][0] == "dml":
                while end < len(statements) and statements[end][0] == "dml":
                    end += 1
            record.update(build=build, pending=True)
            save(ledger)
            reply = send([s[1] for s in statements[start:end]])
            if failed := re.fullmatch(r"FAIL (\d+) (-?\d+)", reply):
                record.update(pending=False, error=int(failed[2]))
                save(ledger)
                raise ApplyError(f"脚本 {index} 第 {start+int(failed[1])+1} 条达梦错误 {failed[2]}，已完成 {start} 条，后续已停止")
            if not re.fullmatch(r"OK \d+", reply):
                raise ApplyError(f"脚本 {index} 第 {start+1} 条执行状态不明，已阻止自动重放")
            record.update(done=end, pending=False)
            record.pop("error", None)
            save(ledger)
            totals["statements"] += end - start
            totals["rows"] += int(reply.split()[1])
        totals["applied"] += 1
    return dict(totals)


def apply(payload, worker):
    import fcntl
    target = payload["target"]
    request = {"target": target, "root": str(worker.ROOT)}
    area = worker.checked_area(request)
    build = int(payload["build"])
    with (area / ".codex-deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = worker.preflight(request)
        if plan["status"] != "ready" or plan["mode"] != "existing-compose":
            raise ApplyError("14 服务配置尚未就绪")
        directory = Path(plan["composeDirectory"])
        manifest = json.loads((directory / "release.json").read_text("utf8"))
        if (manifest.get("buildId") != build or manifest.get("definitionId") != target["definitionId"]
                or manifest.get("packageSha256") != payload["jarSha256"]):
            raise ApplyError("14 当前运行版本已变化，未执行旧版本 SQL")
        worker.runtime(plan, manifest)
        props = worker.properties(worker.text(directory / "config/netorder" /
                                               ("application-" + target["profile"] + ".properties")))
        auth = worker.properties(worker.text(directory / "config/auth.properties"))
        business, platform = payload["schemas"]
        master = "spring.datasource.dynamic.datasource.dcsdmaster."
        expected = {"db.schema.dcs": business, "db.schema.platform": platform, master+"username": business}
        if (any(props.get(k) != v for k, v in expected.items())
                or auth.get("spring.datasource.username") != business or auth.get("db.schema") != platform
                or any(not re.fullmatch(r"jdbc:dm7://192\.168\.101\.14:15236(?:/NETORDER)?/?(?:\?ignoreCase=true)?",
                                        url, re.I) for url in (props.get(master+"url", ""), auth.get("spring.datasource.url", "")))):
            raise ApplyError("业务库、权限库或运行账号与区域不匹配，未执行 SQL")
        password = auth.get("spring.datasource.password")
        if not password or password.startswith("ENC("):
            raise ApplyError("缺少项目可用的数据库连接")
        history = area / ".autodev-sql14.json"
        if history.is_symlink():
            raise ApplyError("执行记录路径无效")
        ledger = json.loads(history.read_text("utf8")) if history.exists() else {}
        def save(data):
            worker.atomic(history, json.dumps(data, sort_keys=True) + "\n")
        for item in payload["files"]:
            if ledger.get(item["sha256"], {}).get("pending"):
                raise ApplyError("上次数据库提交状态不明，已阻止重复执行，请先核对记录")
        with database(payload, worker.JAVA_IMAGE, business, password) as send:
            return execute_groups(payload["files"], ledger, save, send, build)


def serve(payload, worker):
    try:
        result = apply(payload, worker)
        return {"status": "verified", **result}
    except ApplyError as exc:
        return {"status": "failed", "error": str(exc)}
    except BlockingIOError:
        return {"status": "failed", "error": "区域正在切换版本，稍后重试"}
    except Exception:
        return {"status": "failed", "error": "14 运行包或执行环境复核失败，请核对服务和执行记录"}
