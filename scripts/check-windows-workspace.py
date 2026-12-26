"""Exercise the release EXE against a disposable HTTPS AutoDev instance on Windows.

Run with Python, cryptography, the server requirements and Playwright installed.
The WebView2 profile, local database, certificate and debug port are temporary.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import ctypes
from datetime import UTC, datetime, timedelta
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from playwright.sync_api import expect, sync_playwright
import uvicorn


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOST = "auto.yangtaoer.com.cn"
WIN = ctypes.windll.user32
WIN.FindWindowW.restype = ctypes.c_void_p


def wait_for(test, seconds=18):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := test():
            return value
        time.sleep(.1)
    raise TimeoutError("Timed out waiting for the isolated workspace")


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def server(root, app):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (root/"cert.pem").write_bytes(cert.public_bytes(pem))
    (root/"key.pem").write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    pin = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    listen = port()
    instance = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=listen, log_level="error",
        ssl_certfile=str(root/"cert.pem"), ssl_keyfile=str(root/"key.pem")))
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    try:
        wait_for(lambda: instance.started)
        yield listen, base64.b64encode(hashlib.sha256(pin).digest()).decode()
    finally:
        instance.should_exit = True
        thread.join(8)


def window():
    return WIN.FindWindowW("AutoDev.Workspace.Windows", None)


@contextmanager
def launch(pw, exe, root, relay, output):
    listen, pin = relay
    debug = port()
    args = (f"--remote-debugging-port={debug} --remote-debugging-address=127.0.0.1 "
            f'--host-resolver-rules="MAP {HOST} 127.0.0.1:{listen}, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" '
            f"--no-proxy-server --ignore-certificate-errors-spki-list={pin}")
    env = {k: v for k, v in os.environ.items() if not k.startswith("WEBVIEW2_")}
    env.update(LOCALAPPDATA=str(root), WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=args)
    assert not window(), "Close other instances before testing"
    proc = subprocess.Popen([exe], cwd=root, env=env)
    page = None
    try:
        def ready():
            assert proc.poll() is None
            with socket.socket() as conn:
                return conn.connect_ex(("127.0.0.1", debug)) == 0

        wait_for(ready)
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{debug}")
        page = wait_for(lambda: browser.contexts[0].pages)[0]
        page.set_default_timeout(12000)
        page.wait_for_function("window.autoDevDesktop && document.readyState !== 'loading'")
        hwnd = ctypes.c_void_p(wait_for(window))
        pid = ctypes.c_ulong()
        WIN.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        assert pid.value == proc.pid
        yield page, hwnd
        WIN.PostMessageW(hwnd, 0x10, 0, 0)
        assert proc.wait(timeout=10) == 0
    except Exception:
        if page and not page.is_closed():
            print("Page", page.url, page.title())
            if output:
                page.screenshot(path=output/"failure.png")
        raise
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=8)


def check(root, exe, output, preview):
    os.environ.update(
        AUTODEV_DATA_DIR=str(root/"data"), AUTODEV_SEED_DEMO="1", AUTODEV_ENV="development",
        AUTODEV_ENV_FILE=str(root/"no.env"), AUTODEV_ALLOWED_HOSTS=HOST, AUTODEV_SECURE_COOKIES="1",
        AUTODEV_WORKER_ENABLED="0", AUTODEV_REDIS_URL="", SMTP_HOST="",
        BOOTSTRAP_ADMIN_PASSWORD=uuid4().hex, BOOTSTRAP_PM_PASSWORD=uuid4().hex,
    )
    from app import main, db
    assert main.settings.data_dir == root/"data"
    marker = uuid4().hex

    @main.app.get("/fixture")
    def fixture():
        return {"marker": marker}

    def login(page, name, keep):
        expect(page.locator("#desktop-remember")).to_be_visible()
        assert page.evaluate("fetch('/fixture').then(r => r.json()).then(x => x.marker)") == marker
        page.locator('[name=username]').fill(name)
        page.locator("#login-password").fill(os.environ[f"BOOTSTRAP_{name.upper()}_PASSWORD"])
        page.locator("#desktop-remember input").set_checked(keep)
        page.locator("#login-form button[type=submit]").click()
        expect(page.locator("#desktop-settings")).to_be_visible()
        assert page.evaluate("window.__USER__.role") == name

    def shot(page, name):
        if output:
            page.screenshot(path=output/(name+".png"))

    with server(root, main.app) as relay, sync_playwright() as pw:
        with launch(pw, exe, root, relay, output) as (page, hwnd):
            assert page.evaluate("window.autoDevDesktop") == main.app.version
            shot(page, "login")
            login(page, "pm", True)
            expect(page.locator('[data-view=users]')).to_have_count(0)
            cookie, = [c for c in page.context.cookies() if c["name"] == "autodev_session"]
            assert cookie["httpOnly"] and cookie["secure"] and cookie["expires"] > time.time() + 86400*300
            page.keyboard.press("Control+n")
            expect(page.locator("#request-modal")).to_be_visible()
            page.keyboard.press("Escape")
            expect(page.locator("#request-modal")).to_be_hidden()
            page.keyboard.press("Control+2")
            expect(page.locator("#view-requests")).to_be_visible()
            page.keyboard.press("Control+1")
            expect(page.locator("#view-dashboard")).to_be_visible()
            for section in ("daily", "system-releases", "dashboard"):
                page.locator(f'button[data-view="{section}"]').click()
                expect(page.locator(f"#view-{section}")).to_be_visible()
                if section == "daily":
                    page.locator("#dy-dismiss").click()
            page.route("**/api/desktop/pulse*", lambda route: route.abort())
            page.evaluate("desktopUI.poll()")
            expect(page.locator("#desktop-offline")).to_be_visible()
            page.unroute("**/api/desktop/pulse*")
            page.locator("#desktop-offline").click()
            expect(page.locator("#desktop-offline")).to_be_hidden()
            page.locator("#desktop-settings").click()
            expect(page.locator("#desktop-panel")).to_be_visible()
            if preview:
                page.locator("[data-preview]").click()
                page.wait_for_timeout(800)
                print("SAPI preview accepted:", page.locator("#desktop-panel p").is_hidden())
            shot(page, "preferences")
            tray = page.locator('#desktop-panel [name=tray]')
            tray.check()
            page.keyboard.press("Escape")
            WIN.PostMessageW(hwnd, 0x10, 0, 0)
            wait_for(lambda: not WIN.IsWindowVisible(hwnd))
            subprocess.run([exe], timeout=8, check=True)
            wait_for(lambda: WIN.IsWindowVisible(hwnd))
            page.locator("#desktop-settings").click()
            tray.uncheck()
            page.keyboard.press("Escape")
            print("PM, hotkeys, daily, release, reconnection, persistent cookie, tray, single instance OK")
            project = db.row("SELECT * FROM projects LIMIT 1")
            pm = db.row("SELECT id FROM users WHERE role='pm'")
            task = db.create_delivery_request(project, pm["id"], 43210, "local_package", [])
            page.evaluate("desktopUI.poll()")
            with db.transaction() as conn:
                conn.execute("UPDATE delivery_requests SET status='waiting_input' WHERE id=?", (task,))
            page.evaluate("desktopUI.poll()")
            expect(page.locator("#desktop-notice")).to_contain_text("补充信息")
            shot(page, "notice")
            page.locator("#desktop-notice [data-dismiss]").click()
            page.evaluate("desktopUI.poll()")
            expect(page.locator("#desktop-notice")).to_be_hidden()
            page.keyboard.press("Control+,")
            popup = page.locator('#desktop-panel [name=popup]')
            popup.uncheck()
            page.keyboard.press("Escape")
            with db.transaction() as conn:
                conn.execute("UPDATE delivery_requests SET status='failed' WHERE id=?", (task,))
            page.evaluate("desktopUI.poll()")
            page.wait_for_timeout(300)
            expect(page.locator("#desktop-notice")).to_be_hidden()
            page.locator("#desktop-settings").click()
            popup.check()
            page.keyboard.press("Escape")
            with db.transaction() as conn:
                conn.execute("UPDATE delivery_requests SET status='delivered' WHERE id=?", (task,))
            # Leave the browser idle. Only the Rust timer should trigger this check.
            expect(page.locator("#desktop-notice")).to_contain_text("已交付", timeout=22000)
            page.locator("#desktop-notice [data-open]").click()
            expect(page.locator("#detail-content")).to_contain_text("43210")
            print("Native periodic notifications, mute, deduplication and task link OK")
        with launch(pw, exe, root, relay, output) as (page, hwnd):
            expect(page.locator("#desktop-settings")).to_be_visible()
            assert page.evaluate("window.__USER__.role") == "pm"
            for path, selector in (("/requirements", "#sendForm"), ("/project-qa", "#qa-form"), ("/", "#profile-trigger")):
                page.goto(f"https://{HOST}{path}", wait_until="domcontentloaded")
                expect(page.locator(selector)).to_have_count(1)
                expect(page.locator("#desktop-settings")).to_be_visible()
            page.locator("#profile-trigger").click()
            page.locator("#logout").click()
            expect(page.locator("#desktop-remember")).to_be_visible()
            assert not any(c["name"] == "autodev_session" for c in page.context.cookies())
            login(page, "admin", False)
            page.locator(".sidebar-nav-group summary").last.click()
            page.locator('button[data-view=users]').click()
            expect(page.locator("#view-users")).to_be_visible()
            shot(page, "admin")
            print("Restart, both assistants, logout, admin user management OK")
        with launch(pw, exe, root, relay, output) as (page, hwnd):
            expect(page.locator("#desktop-remember")).to_be_visible()
            print("Session-only login discarded on restart OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--preview-voice", action="store_true")
    options = parser.parse_args()
    if options.screenshots:
        options.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        check(Path(temp), options.exe.resolve(strict=True), options.screenshots, options.preview_voice)
