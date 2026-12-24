"""Windows smoke test. Run after local-runner/build-desktop.ps1 with Playwright installed.

The executable, Python environment, monitor, presets, WebView profile and control
script all live in a temporary installation. No cloud service or installed runner
is used. Pass a directory to save screenshots from the isolated WebView.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import venv

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "local-runner"

# Executed only in the fixture's new venv by the real desktop control script.
FIXTURE = '''
from pathlib import Path
import os
import time
from .local_monitor import LocalMonitorServer
from .live_stream import live_codex_streams

class Worker:
    @property
    def current_request_ids(self):
        return ["demo-1"] if Path("working").exists() else []

    @property
    def system_release_active(self):
        return Path("release").exists()

class Store:
    def list_tasks(self, limit):
        labels = ["优化工单导出表头", "修复查询超时", "巡检记录筛选", "新增审批人字段", "调整日报格式", "导入前校验必填项"]
        states = ["developing","delivered","delivered","failed","delivered","waiting_input"]
        numbers = [4821,4807,4799,4786,4772,4765]
        return [dict(id=f"demo-{n+1}",work_item_id=numbers[n],title=title,requester_name="陈明",
                     current_activity="正在调整导出表头映射" if n==0 else "", status=states[n],
                     project_name=["工单中心","工单中心","运维平台","工单中心","统计报表","工单中心"][n],
                     task_type="analysis" if n==2 else "development")
                for n,title in enumerate(labels)]

    def detail(self, key):
        task = next(t for t in self.list_tasks(80) if t["id"]==key)
        steps = [dict(step_code=code,name=code,status="completed" if i<2 else "running" if i==2 else "pending")
                 for i,code in enumerate(["validate","prepare","develop","clarify","submit","release","deliver"])]
        return dict(**task,branch_name="dev",steps=steps,policy_snapshot={"secret":"private"},result_summary="完成验证",
                    error_message="<b>模拟构建失败</b>" if task["status"]=="failed" else "")

server=LocalMonitorServer(Worker(),Store(),lambda: {"available": True,"primary":{"remaining_percent":78}})
server.start()
sent=False
Path("runner-pid").write_text(str(os.getpid()))
while not Path("quit").exists():
    if live_codex_streams.active("demo-1"):
        if not sent:
            for kind,text in [
                ("status","已连接到本机会话"), ("plan","正在分析导出模块"),
                ("command","git status --short"), ("file","✓ 工作区检查完成"),
                ("status","正在调整表头映射…"), ("command","python tools/update_export_header.py"),
                ("file","✓ 表头映射已更新（8 项）"), ("status","正在生成导出配置…"),
                ("file","✓ 导出配置生成完成"), ("status","正在准备"), ("status","提交代码…")]:
                live_codex_streams.publish("demo-1",{"kind":kind,"content":text,"group":"final","delta":text in ["正在准备","提交代码…"]})
                time.sleep(.06)
            Path("watch").touch()
            sent=True
    else:
        Path("watch").unlink(missing_ok=True)
        sent=False
    time.sleep(.05)
server.stop()
'''


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def wait_for(predicate, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.1)
    raise AssertionError("Timed out waiting for isolated runner")


def close_window(process):
    user = ctypes.windll.user32
    sent = []

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    def close(hwnd, _):
        pid = ctypes.c_ulong()
        user.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        if pid.value == process.pid:
            title = ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(ctypes.c_void_p(hwnd), title, 256)
            if title.value == "AutoDev 执行器":
                sent.append(user.PostMessageW(ctypes.c_void_p(hwnd), 0x10, 0, 0))
        return True

    user.EnumWindows(close, 0)
    assert sent and all(sent), sent
    process.wait(timeout=10)


def check(root, output):
    runner = root / "local-runner"
    (runner / "bin").mkdir(parents=True)
    (root / "app/static/brand").mkdir(parents=True)
    for item in ["app/config.py","app/local_monitor.py","app/live_stream.py","app/static/brand/favicon.ico",
                 "local-runner/desktop-control.ps1","local-runner/bin/autodev-runner.exe","local-runner/bin/WebView2Loader.dll"]:
        if (ROOT / item).is_file():
            shutil.copyfile(ROOT / item, root / item)
    (root / "app/local_runner_main.py").write_text(FIXTURE, encoding="utf-8")
    (root / "app/__init__.py").touch()
    venv.EnvBuilder(with_pip=False).create(root / ".venv-runner")
    (root / "working").touch()
    log = root / "data/logs/runner.log"
    log.parent.mkdir(parents=True)
    log.write_text("本机模拟日志", encoding="utf-8")
    preset = runner / "project-presets/sample.json"
    preset.parent.mkdir()
    preset.write_text(json.dumps({"project_key":"desk","name":"工单中心","routing_title_keywords":["工单"],"other":42}))
    port, debug = free_port(), free_port()
    while debug == port:
        debug = free_port()
    (runner / ".env.runner").write_text(f"AUTODEV_RUNNER_ID=dev-pc\nAUTODEV_RUNNER_MONITOR_PORT={port}\n")
    env = {k:v for k,v in os.environ.items() if not k.startswith(("AUTODEV_","WEBVIEW2_","PYTHONPATH"))}
    env.update(WEBVIEW2_USER_DATA_FOLDER=str(root / "browser"),
               WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={debug} --remote-debugging-address=127.0.0.1")
    exe = runner / "bin/autodev-runner.exe"
    proc = subprocess.Popen([exe], cwd=root, env=env)
    try:
        with sync_playwright() as pw:
            def listening():
                with socket.socket() as s:
                    return s.connect_ex(("127.0.0.1", debug)) == 0
            wait_for(listening,20)
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{debug}")
            page = browser.contexts[0].pages[0]
            page.set_default_timeout(12000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            loc = page.locator
            try:
                expect(loc("#address")).to_have_text(f"127.0.0.1:{port}")
                expect(loc("#logs")).to_have_text("本机模拟日志")
                if output:
                    output.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=output / "offline.png")
                loc("#start").click()
                expect(loc("#online")).to_have_text("在线",timeout=25000)
                expect(loc("#session")).to_contain_text("正在准备提交代码…",timeout=12000)
                expect(loc("#steps li")).to_have_count(7)
                expect(loc("#stop")).to_be_disabled()
                assert not page.evaluate("Boolean(detail.policy_snapshot)")
                if output:
                    output.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=output / "desktop.png")
                loc('[data-tab="logs"]').click()
                wait_for(lambda: not (root / "watch").exists())
                loc("#search").fill("4786")
                expect(loc(".task")).to_have_count(1)
                loc('[data-tab="detail"]').click()
                expect(loc("#detail")).to_contain_text("<b>模拟构建失败</b>")
                expect(loc("#detail b")).to_have_count(0)
                loc("#search").fill("")
                loc('[data-filter="done"]').click()
                expect(loc(".task")).to_have_count(3)
                loc('[data-id="demo-3"]').click()
                expect(loc("#type")).to_have_text("问题分析")
                loc("#aliases").click()
                expect(loc("#keywords")).to_have_value("工单")
                if output:
                    page.screenshot(path=output / "aliases.png")
                loc("#keywords").fill("工单\n  导出 \n导出")
                loc("#save").click()
                expect(loc("#editor")).not_to_be_visible()
                saved = json.loads(preset.read_text(encoding="utf-8"))
                assert saved["other"] == 42 and saved["routing_title_keywords"] == ["工单","导出"]
                (root / "release").touch()
                (root / "working").unlink()
                expect(loc("#state")).to_have_attribute("title","正在执行系统发版", timeout=8000)
                expect(loc("#restart")).to_be_disabled()
                (root / "release").unlink()
                expect(loc("#restart")).to_be_enabled(timeout=8000)
                old_pid = (root / "runner-pid").read_text()
                loc("#restart").click()
                loc("#accept").click()
                wait_for(lambda: (root / "runner-pid").read_text() not in ("",old_pid), 25)
                expect(loc("#stop")).to_be_enabled(timeout=12000)
                loc("#stop").click()
                loc("#accept").click()
                expect(loc("#online")).to_have_text("离线",timeout=15000)
                expect(loc("#start")).to_be_enabled(timeout=8000)
                (root / "working").touch()
                loc("#start").click()
                expect(loc("#online")).to_have_text("在线",timeout=25000)
                loc('[data-filter="active"]').click()
                loc('[data-tab="session"]').click()
                wait_for(lambda: (root / "watch").exists())
                assert not errors, errors
                close_window(proc)
                wait_for(lambda: not (root / "watch").exists(),5)
                with socket.create_connection(("127.0.0.1",port),timeout=2):
                    pass
                print("PASS Windows / WebView2, IPC, monitor, stream lifecycle, controls, filters, details, aliases, logs")
            except Exception:
                print(page.locator("body").inner_text()[:1200],errors)
                if output:
                    output.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=output / "failure.png")
                raise
    finally:
        (root / "quit").touch()
        if proc.poll() is None:
            proc.terminate()
            proc.wait(5)
        time.sleep(1.5)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="AutoDev-桌面-",ignore_cleanup_errors=True) as temp:
        check(Path(temp), Path(sys.argv[1]) if len(sys.argv)>1 else None)
