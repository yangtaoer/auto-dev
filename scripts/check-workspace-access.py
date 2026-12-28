"""End-to-end, online permission changes on three clients using one local account."""

import os
import sys
import tempfile
import runpy
import ctypes
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "scripts/audit-desktop-pages.py"))
BASE = audit["BASE"]
wait = audit["wait"]


def run(exe, out):
    out.mkdir(exist_ok=True, parents=True)
    assert b"http://127.0.0.1:28941" in exe.read_bytes()
    creds = {k: uuid4().hex for k in ("admin", "pm")}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as raw:
        root = Path(raw)
        os.environ.update(
            AUTODEV_ENV="development",
            AUTODEV_ENV_FILE=raw + "/none",
            AUTODEV_DATA_DIR=raw + "/db",
            AUTODEV_WORKER_ENABLED="0",
            AUTODEV_REDIS_URL="",
            AUTODEV_SEED_DEMO="1",
            AUTODEV_ALLOWED_HOSTS="127.0.0.1",
            BOOTSTRAP_ADMIN_PASSWORD=creds["admin"],
            BOOTSTRAP_PM_PASSWORD=creds["pm"],
            SMTP_HOST="",
        )
        from app import db, main

        assert main.settings.data_dir == root / "db"
        with audit["server"](main.app), sync_playwright() as pw:
            audit["seed"](db, main)
            uid = db.row("SELECT id FROM users WHERE role='pm'")["id"]
            api = "/api/users/" + str(uid) + "/permissions"
            browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
            errors = []

            def page(role, width=1440):
                p = browser.new_page(
                    viewport={"width": width, "height": 900 if width > 500 else 844},
                    locale="zh-CN",
                )
                p.route(
                    "**/*",
                    lambda r: (
                        r.continue_()
                        if urlsplit(r.request.url).netloc == "127.0.0.1:28941"
                        else r.abort()
                    ),
                )
                p.on("pageerror", lambda e: errors.append(str(e)[:155]))
                p.set_default_timeout(15000)
                assert p.request.post(
                    BASE + "/api/auth/login",
                    data={"username": role, "password": creds[role]},
                ).ok
                return p

            def manage(p, mobile=False):
                p.goto(
                    BASE + ("/mobile/?view=users" if mobile else "/?view=users"),
                    wait_until="domcontentloaded",
                )
                if mobile:
                    p.locator(
                        f'.mobile-person details:has([data-manage-rights="{uid}"]) summary'
                    ).click()
                p.locator(f'[data-manage-rights="{uid}"]').first.click()
                p.locator("#rights-editor[open]").wait_for()
                assert p.locator("#rights-editor input").count() >= 12
                assert "技能共享" in p.locator("#rights-editor legend").all_text_contents()
                p.wait_for_timeout(450)

            def save(p):
                with p.expect_response(
                    lambda r: r.url.endswith(api) and r.request.method == "PUT"
                ) as response:
                    p.locator("#rights-editor [type=submit]").click()
                assert response.value.ok, response.value.status
                p.locator("#rights-editor").wait_for(state="hidden")

            admin = page("admin")
            manager = page("pm")
            phone = page("pm", 390)
            mobile_admin = page("admin", 390)
            try:
                manage(admin)
                admin.screenshot(path=out / "web-rights.png")
                manager.goto(BASE + "/?view=skills", wait_until="domcontentloaded")
                manager.locator("#skill-add").wait_for()
                assert manager.locator(".sidebar [data-view=skills]").inner_text().strip()=="技能共享"
                assert manager.locator("#view-skills").get_attribute("aria-label")=="技能共享"
                assert not manager.locator(".sidebar .nav-index").count()
                phone.goto(BASE + "/mobile/#all", wait_until="domcontentloaded")
                phone.locator("#entry-studio").wait_for()
                ctypes.windll.advapi32.CredDeleteW(
                    "AutoDev.Workspace/TestFixture", 1, 0
                )
                with audit["launch"](root, exe, out) as ui:
                    ui.enter(0, "pm")
                    ui.enter(1, creds["pm"])
                    ui.click("进入工作台")
                    ui.expect("调整工单查询和导出字段")
                    ui.click("技能共享")
                    ui.expect("分享技能")
                    denied = [
                        "skills",
                        "daily",
                        "requirements",
                        "wallpaper",
                        "workshop",
                        "submit",
                        "system-releases",
                        "project-qa",
                    ]
                    for k in denied:
                        admin.locator(
                            '#rights-editor input[name="' + k + '"]'
                        ).uncheck()
                    assert admin.locator(
                        "#rights-editor input[name=design]"
                    ).is_disabled()
                    save(admin)
                    assert (
                        manager.request.get(BASE + "/api/shared-skills").status == 403
                    )
                    assert phone.request.get(BASE + "/api/daily").status == 403
                    assert not phone.request.get(BASE + "/api/mobile/session").json()[
                        "user"
                    ]["permissions"]["workshop"]
                    manager.reload(wait_until="domcontentloaded")
                    manager.locator("#view-dashboard.active").wait_for()
                    assert not manager.locator(
                        ".sidebar .nav-item[data-view=skills]"
                    ).count()
                    assert not manager.locator("#open-appearance").is_visible()
                    manager.screenshot(path=out / "web-restricted.png")
                    phone.reload(wait_until="domcontentloaded")
                    phone.locator("#function-search").wait_for()
                    assert not phone.locator(
                        "#entry-studio,#entry-look,#entry-reports"
                    ).count()
                    phone.screenshot(path=out / "phone-restricted.png")
                    wait(lambda: not ui.find("技能共享"), timeout=27)
                    ui.expect("任务总览")
                    wait(lambda: not ui.find("发起任务") and not ui.find("每日填报"))
                    ui.shot("native-restricted")
                    manage(mobile_admin, True)
                    mobile_admin.screenshot(path=out / "mobile-rights.png")
                    for k in denied:
                        mobile_admin.locator(
                            '#rights-editor input[name="' + k + '"]'
                        ).check()
                    save(mobile_admin)
                    wait(lambda: ui.find("技能共享"), timeout=27)
                    ui.click("每日填报")
                    ui.expect("设置工作身份")
                    ui.shot("native-restored")
                ctypes.windll.advapi32.CredDeleteW(
                    "AutoDev.Workspace/TestFixture", 1, 0
                )
                with audit["launch"](root, exe, out) as ui:
                    ui.enter(0, "admin")
                    ui.enter(1, creds["admin"])
                    ui.click("进入工作台")
                    ui.expect("今日任务")
                    ui.expect("套餐剩余")
                    ui.shot("admin-metrics")
                    ui.click("套餐剩余")
                    ui.expect("研发容量")
                    ui.shot("quota")
                    ui.press_last("关闭")
                    ui.click("账号管理")
                    ui.click("菜单权限")
                    ui.press_last("编辑权限")
                    ui.expect("保存权限")
                    ui.shot("native-rights")
                    ui.toggle("研发交付   ·   每日填报")
                    ui.press_last("保存权限")
                    wait(lambda: phone.request.get(BASE + "/api/daily").status == 403)
                    assert manager.request.get(BASE + "/api/daily").status == 403
                assert not errors, errors
                print(
                    "Web to Windows, mobile restore, desktop to web/mobile and quota verified"
                )
            except Exception:
                for name, p in [
                    ("admin", admin),
                    ("pm", manager),
                    ("phone", phone),
                    ("mobile-admin", mobile_admin),
                ]:
                    try:
                        p.screenshot(
                            path=out / ("error-" + name + ".png"), timeout=2000
                        )
                    except Exception:
                        pass
                print("browser errors", errors, flush=True)
                raise
            finally:
                browser.close()
                ctypes.windll.advapi32.CredDeleteW(
                    "AutoDev.Workspace/TestFixture", 1, 0
                )


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve())
