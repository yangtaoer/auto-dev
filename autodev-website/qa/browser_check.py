"""Real-browser UI verification against the locally running production website."""
import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'qa/screenshots'
URL = os.environ.get('WEBSITE_TEST_URL', 'http://127.0.0.1:4173')
ROUTES = ['/', '/product', '/solutions', '/cases', '/pricing', '/docs', '/docs/api', '/about', '/demo', '/privacy', '/not-a-page']

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    results, failures, errors = [], [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge', headless=True)
        # Playwright's polling predicates use eval; bypass CSP for automation only.
        # The production server CSP is asserted separately by server.test.mjs.
        context = browser.new_context(viewport={'width': 1440, 'height': 900}, reduced_motion='reduce', bypass_csp=True)
        page = context.new_page()
        page.on('pageerror', lambda e: errors.append(str(e)))
        for width, height, label in [(1440, 900, 'desktop'), (820, 1180, 'tablet'), (390, 844, 'mobile')]:
            page.set_viewport_size({'width': width, 'height': height})
            for route in ROUTES:
                page.goto(URL + route, wait_until='networkidle')
                page.locator('h1').wait_for()
                for image in page.locator('img[loading=lazy]').all():
                    image.scroll_into_view_if_needed()
                page.wait_for_function('Array.from(document.images).every(i => i.complete)')
                page.evaluate('scrollTo(0,0)')
                overflow = page.evaluate('document.documentElement.scrollWidth > innerWidth')
                broken = page.evaluate('Array.from(document.images).filter(i => !i.naturalWidth).map(i=>i.src)')
                slug = route.strip('/').replace('/', '-') or 'home'
                page.screenshot(path=str(OUT / f'{label}-{slug}.png'), full_page=True)
                result = {'viewport': label, 'route': route, 'overflow': overflow, 'broken_images': broken, 'title': page.title()}
                results.append(result)
                if overflow or broken: failures.append(result)
                if route == '/':
                    for section in ['engine', 'idea', 'validation', 'deploy']:
                        page.evaluate('(id)=>scrollTo(0,document.getElementById(id).offsetTop)', section)
                        page.evaluate('() => new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
                        page.screenshot(path=str(OUT / f'{label}-scene-{section}.png'))
        page.set_viewport_size({'width': 1440, 'height': 900})
        page.goto(URL)
        page.get_by_role('button', name='观看产品视频', exact=True).click()
        page.locator('dialog[open]').wait_for()
        page.get_by_role('tab', name='02 从需求到任务').click()
        assert '从需求到任务' in page.locator('.preview-stage').inner_text()
        page.keyboard.press('Escape')
        assert not page.locator('dialog').evaluate('(el)=>el.open')
        page.goto(URL + '/cases')
        page.get_by_role('tab', name='02 问题分析').click()
        assert '证据链' in page.locator('.case-output').inner_text()
        page.get_by_role('tab', name='03 联合研发').click()
        assert '多仓库变更' in page.locator('.case-output').inner_text()
        page.keyboard.press('Home')
        assert page.get_by_role('tab', name='01 需求研发').get_attribute('aria-selected') == 'true'
        page.keyboard.press('ArrowRight')
        assert page.get_by_role('tab', name='02 问题分析').get_attribute('aria-selected') == 'true'
        page.goto(URL + '/pricing')
        page.get_by_label('多团队协作', exact=True).check()
        assert '企业协同方案' in page.locator('.pricing-summary h3').inner_text()
        page.locator('.pricing-summary .button').click()
        assert '企业协同方案' in page.locator('[name=message]').input_value()
        page.goto(URL + '/docs')
        page.get_by_role('searchbox').fill('不存在的文档xyz')
        assert page.locator('.no-results').is_visible()
        page.get_by_role('button', name='清除搜索').click()
        assert page.locator('.docs-sidebar nav a').count() == 6
        for slug in ['start', 'workflow', 'delivery', 'analysis', 'deployment', 'api']:
            response = page.goto(URL + '/docs/' + slug)
            assert response.status == 200
            assert page.locator('.docs-article section').count() >= 3
        page.get_by_role('button', name='复制', exact=True).click()
        page.get_by_role('button', name='已复制', exact=True).wait_for()
        page.goto(URL + '/demo')
        page.get_by_label('你的称呼').fill('官网自动测试')
        page.get_by_label('工作邮箱').fill('website-qa@example.com')
        page.get_by_label('团队或公司').fill('本地验证团队')
        page.get_by_label('你希望了解什么').fill('本地浏览器验收，不需要联系。')
        page.locator('[name=consent]').check()
        page.get_by_role('button', name='提交演示申请').click()
        page.locator('.demo-success').wait_for()
        assert page.locator('.receipt b').inner_text().startswith('AD-')
        with page.expect_download() as download:
            page.get_by_role('button', name='保存申请回执').click()
        assert download.value.suggested_filename.startswith('AutoDev-AD-')
        page.screenshot(path=str(OUT / 'desktop-demo-success.png'), full_page=True)
        page.set_viewport_size({'width': 390, 'height': 844})
        page.goto(URL)
        page.get_by_role('button', name='打开菜单').click()
        assert page.locator('#mobile-menu').is_visible()
        assert page.locator('main').get_attribute('inert') is not None
        assert page.locator('footer').get_attribute('inert') is not None
        page.locator('#mobile-menu .mobile-actions a').last.focus()
        page.keyboard.press('Tab')
        assert page.get_by_role('button', name='关闭菜单').evaluate('(el)=>el===document.activeElement')
        page.keyboard.press('Tab')
        assert page.locator('#mobile-menu > a').first.evaluate('(el)=>el===document.activeElement')
        page.screenshot(path=str(OUT / 'mobile-menu.png'))
        page.keyboard.press('Escape')
        assert page.get_by_role('button', name='打开菜单').evaluate('(el)=>el===document.activeElement')
        page.get_by_role('button', name='打开菜单').click()
        page.locator('#mobile-menu').get_by_role('link', name='场景案例').click()
        page.wait_for_url('**/cases')
        page.locator('#mobile-menu').wait_for(state='detached')
        assert not page.locator('#mobile-menu').count()
        assert page.locator('main').get_attribute('inert') is None
        page.goto(URL)
        copy_bottom = page.locator('#validation .scene-copy').evaluate('(el)=>el.getBoundingClientRect().bottom')
        visual_top = page.locator('#validation .code-visual').evaluate('(el)=>el.getBoundingClientRect().top')
        assert visual_top > copy_bottom + 15, 'Mobile code visual overlaps copy/CTA'
        assert page.evaluate("getComputedStyle(document.documentElement).scrollSnapType") == 'none'
        # Native snap on desktop, and its release into the regular product sections.
        page.set_viewport_size({'width': 1440, 'height': 900})
        page.emulate_media(reduced_motion='no-preference')
        page.goto(URL, wait_until='networkidle')
        assert page.evaluate("getComputedStyle(document.documentElement).scrollSnapType") == 'y mandatory'
        page.mouse.wheel(0, 650)
        page.wait_for_function('Math.abs(scrollY - innerHeight) < 3', timeout=6000)
        assert page.locator('.section-indicator').inner_text().startswith('02')
        page.locator('.product-showcase').scroll_into_view_if_needed()
        page.wait_for_function("getComputedStyle(document.documentElement).scrollSnapType === 'none'")
        # All navigation targets are real; no hash-only placeholders.
        assert not page.locator('a[href="#"],a[href=""],a[href^="javascript:"]').count()
        page.goto(URL, wait_until='networkidle')
        page.screenshot(path=str(OUT / 'desktop-home-first-screen.png'))
        context.close()
        # Local performance evidence; this is explicitly not a public-network SLA.
        perf = browser.new_context(viewport={'width': 1440, 'height': 900})
        page = perf.new_page()
        page.add_init_script("""window.__metrics={lcp:0,cls:0};new PerformanceObserver(l=>{for(const e of l.getEntries())window.__metrics.lcp=e.startTime}).observe({type:'largest-contentful-paint',buffered:true});new PerformanceObserver(l=>{for(const e of l.getEntries())if(!e.hadRecentInput)window.__metrics.cls+=e.value}).observe({type:'layout-shift',buffered:true});""")
        page.goto(URL, wait_until='networkidle')
        metrics = page.evaluate('window.__metrics')
        metrics['context'] = 'Local production server, Edge, 1440x900, no network throttling'
        perf.close(); browser.close()
    report = {'routes': results, 'failures': failures, 'javascript_errors': errors, 'interaction_checks': 'preview, cases, pricing handoff, docs search/copy/routes, valid booking/receipt, mobile menu/focus, native snap/exit', 'local_performance': metrics}
    (OUT / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps({'views': len(results), 'failures': failures, 'javascript_errors': errors, 'local_performance': metrics}, ensure_ascii=False, indent=2))
    assert not failures and not errors, 'Browser checks failed; inspect screenshots/report.json'

if __name__ == '__main__': main()
