"""Capture real AutoDev templates against a disposable, synthetic database."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

def main():
    with tempfile.TemporaryDirectory(prefix='autodev-website-product-') as tmp:
        os.environ.update(AUTODEV_DATA_DIR=tmp, AUTODEV_ENV_FILE=str(Path(tmp) / 'absent.env'),
                          AUTODEV_WORKER_ENABLED='0', AUTODEV_SEED_DEMO='1',
                          BOOTSTRAP_ADMIN_PASSWORD='website-preview-only',
                          BOOTSTRAP_PM_PASSWORD='website-preview-only', AUTODEV_RUNNER_TOKEN='preview-only')
        from app import db
        from playwright.sync_api import sync_playwright
        import httpx
        db.init_db()
        admin = db.row("SELECT * FROM users WHERE username='admin'")
        project = db.row('SELECT * FROM projects LIMIT 1')
        titles = ['统一待办与消息提醒', '用户权限与流程优化', '交付包与配置归集', '列表查询性能优化']
        for i in range(12):
            rid = db.create_delivery_request(project, admin['id'], 910100 + i, 'local_package', ['preview@example.com'])
            db.update_request(rid, title=titles[i % 4], requirement_summary='根据需求完善功能，完成测试与构建。',
                              status='developing' if i == 11 else 'delivered', result_summary='测试与构建通过，交付产物已归集。')
            if i == 11:
                db.update_step(rid, 'validate', 'completed', '需求准入校验通过')
                db.update_step(rid, 'prepare', 'completed', '隔离研发工作区已就绪')
                db.update_step(rid, 'develop', 'running', '正在实现功能并验证验收项')
                db.add_event(rid, 'development.progress', '正在实现功能并验证验收项')
        proc = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '28770'],
                                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            for _ in range(100):
                try:
                    if httpx.get('http://127.0.0.1:28770/healthz').status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(.2)
            with sync_playwright() as p:
                browser = p.chromium.launch(channel='msedge', headless=True)
                page = browser.new_page(viewport={'width': 1440, 'height': 950}, device_scale_factor=1)
                page.goto('http://127.0.0.1:28770/')
                page.locator('[name=username]').fill('admin')
                page.locator('[name=password]').fill('website-preview-only')
                page.locator('#login-form button').click()
                page.wait_for_url('http://127.0.0.1:28770/')
                page.locator('#recent-table tr').first.wait_for()
                page.emulate_media(reduced_motion='reduce')
                page.screenshot(path=str(ROOT / 'autodev-website/qa/dashboard-source.png'))
                browser.close()
        finally:
            proc.terminate()
            proc.wait(timeout=15)
    print('Captured real AutoDev dashboard with synthetic data only.')

if __name__ == '__main__':
    main()
