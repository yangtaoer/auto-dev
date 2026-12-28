"""Integration test for admin role menus using temporary local users only."""

import ctypes
import os
from pathlib import Path
import runpy
import tempfile
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "scripts/audit-desktop-pages.py"))
wait = audit["wait"]
BASE = audit["BASE"]
ROLE = "/api/admin/roles/pm/menus"


def exercise(exe, out):
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        root = Path(temp)
        creds = {role: uuid4().hex for role in ("admin", "pm")}
        os.environ.update(
            AUTODEV_DATA_DIR=temp + "/db",
            AUTODEV_ENV_FILE=temp + "/none",
            AUTODEV_ENV="development",
            AUTODEV_REDIS_URL="",
            AUTODEV_SEED_DEMO="1",
            AUTODEV_WORKER_ENABLED="0",
            AUTODEV_ALLOWED_HOSTS="127.0.0.1",
            BOOTSTRAP_ADMIN_PASSWORD=creds["admin"],
            BOOTSTRAP_PM_PASSWORD=creds["pm"],
            SMTP_HOST="",
        )
        from app import main, db

        assert main.settings.data_dir == root / "db"
        with audit["server"](main.app), sync_playwright() as pw:
            audit["seed"](db, main)
            uid = db.row("SELECT id FROM users WHERE role='pm'")["id"]
            browser = pw.chromium.launch(args=["--disable-gpu"])
            errors = []

            def page(role, width):
                p = browser.new_page(
                    viewport={"width": width, "height": 850}, locale="zh-CN"
                )
                p.route(
                    "**/*",
                    lambda r: (
                        r.continue_()
                        if urlsplit(r.request.url).netloc == "127.0.0.1:28941"
                        else r.abort()
                    ),
                )
                p.on("pageerror", lambda e: errors.append(str(e)[:170]))
                p.set_default_timeout(60000)
                assert p.request.post(
                    BASE + "/api/auth/login",
                    data={"username": role, "password": creds[role]},
                ).ok
                return p

            def edit(p, mobile=False):
                p.goto(
                    BASE + ("/mobile/?view=users" if mobile else "/?view=users"),
                    wait_until="commit",
                )
                p.locator("[data-role-menus]").click()
                p.locator("#rights-editor[open] input[name=daily]").wait_for()
                assert (
                    p.locator("[data-role-choice=pm]").get_attribute("aria-pressed")
                    == "true"
                )
                assert p.evaluate("document.documentElement.scrollWidth<=innerWidth")

            def save(p):
                with p.expect_response(
                    lambda r: r.url.endswith(ROLE) and r.request.method == "PUT"
                ) as result:
                    p.locator("#rights-editor [type=submit]").click()
                assert result.value.ok, result.value.status
                p.locator("#rights-editor").wait_for(state="hidden")

            def login(ui, role):
                ui.expect("进入工作台")
                wait(lambda:len(ui.edits())==2)
                time.sleep(0.65)
                ui.enter(0, role)
                ui.enter(1, creds[role])
                ui.click("进入工作台")
                ui.expect("最近任务")

            def forget():
                ctypes.windll.advapi32.CredDeleteW(
                    "AutoDev.Workspace/TestFixture", 1, 0
                )

            admin, phone, pm = page("admin", 1440), page("admin", 390), page("pm", 1280)
            try:
                pm.goto(BASE + "/?view=skills",wait_until="commit")
                pm.locator("#skill-add").wait_for()
                assert not pm.locator("[data-role-menus]").count()
                edit(admin)
                admin.locator("[data-role-choice=admin]").click()
                admin.locator("#rights-editor input[name=users]").wait_for()
                assert admin.locator("#rights-editor input[name=users]").is_disabled()
                assert admin.locator("#rights-editor input[name=users]").is_checked()
                admin.screenshot(path=out / "admin-role.png")
                admin.locator("[data-role-choice=pm]").click()
                admin.locator("#rights-editor input[name=users]").wait_for(
                    state="detached"
                )
                forget()
                with audit["launch"](root, exe, out) as ui:
                    login(ui, "pm")
                    ui.expect("技能共享")
                    ui.click("技能共享")
                    ui.expect("分享技能")
                    for k in ("skills", "daily", "project-qa"):
                        admin.locator("#rights-editor input[name=" + k + "]").uncheck()
                    admin.screenshot(path=out / "web.png")
                    save(admin)
                    wait(lambda: pm.request.get(BASE + "/api/daily").status == 403)
                    assert pm.request.get(BASE + "/api/shared-skills").status == 403
                    assert (
                        pm.request.get(BASE + "/api/project-qa/conversations").status
                        == 403
                    )
                    wait(
                        lambda: not ui.find("技能共享") and not ui.find("每日填报"),
                        timeout=32,
                    )
                    ui.shot("hidden")
                    pm.reload(wait_until="commit")
                    assert not pm.locator(
                        ".sidebar .nav-item[data-view=skills]"
                    ).count()
                    admin.locator(f'[data-manage-rights="{uid}"]').click()
                    inherited = admin.locator("#rights-editor[open] input[name=skills]")
                    inherited.wait_for()
                    assert not inherited.is_checked() and inherited.is_disabled()
                    assert admin.locator(
                        "#rights-editor input[name=skill-share]"
                    ).is_disabled()
                    inherited.scroll_into_view_if_needed()
                    admin.screenshot(path=out / "inherited.png")
                    admin.locator("#rights-editor [data-dismiss]").click()
                    edit(phone, True)
                    daily = phone.locator("#rights-editor input[name=daily]")
                    assert not daily.is_checked()
                    phone.screenshot(path=out / "phone.png")
                    for k in ("daily", "project-qa", "skills"):
                        phone.locator("#rights-editor input[name=" + k + "]").check()
                    save(phone)
                    wait(
                        lambda: ui.find("每日填报") and ui.find("技能共享"), timeout=32
                    )
                    ui.shot("restored")
                    assert pm.request.get(BASE + "/api/shared-skills").status == 200
                forget()
                with audit["launch"](root, exe, out) as ui:
                    login(ui, "admin")
                    ui.click("账号管理")
                    ui.expect("角色菜单")
                    ui.shot("users")
                    ui.click("角色菜单")
                    ui.expect("配置菜单")
                    ui.shot("select")
                    ui.press_last("配置菜单")
                    ui.expect("保存角色菜单")
                    ui.toggle("每日填报")
                    ui.shot("native")
                    ui.press_last("保存角色菜单")
                    wait(lambda: pm.request.get(BASE + "/api/daily").status == 403)
                    assert phone.request.get(BASE + "/api/daily").status == 200
                    edit(phone, True)
                    assert not phone.locator(
                        "#rights-editor input[name=daily]"
                    ).is_checked()
                    phone.locator("#rights-editor input[name=daily]").check()
                    save(phone)
                    assert pm.request.get(BASE + "/api/daily").status == 200
                assert not errors, errors
                print(
                    "Role menus and inherited permissions verified on Windows, web, mobile and live PM session."
                )
            except Exception:
                for k, v in [("admin", admin), ("phone", phone), ("pm", pm)]:
                    v.screenshot(path=out / f"failure-{k}.png")
                raise
            finally:
                browser.close()
                forget()


if __name__ == "__main__":
    exercise(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
