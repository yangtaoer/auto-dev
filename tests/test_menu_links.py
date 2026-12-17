from pathlib import Path
import subprocess
import tempfile
import unittest

from app.services.menu_links import menu_path, resolve_menu_links


class MenuLinkTests(unittest.TestCase):
    def test_framework_html_and_vue_paths(self):
        resources = "src/main/resources/META-INF/resources/"
        xml = resources + "tbp_config/runtime/module/ddtz/view/cqOnlineStat.view.xml"
        html = resources + "scsd/html/xxx.html"
        vue = "src/views/Dispatch.vue"
        router = "src/router/routes.ts"
        new = [xml, html, vue, resources + "tbp_config/runtime/module/a/forms/report.form.html"]
        entries = [
            {"view_file": "ui/" + xml, "menu_link": "/netorder/eomp/view/cqOnlineStat"},
            {"view_file": html, "menu_link": "/netorder/scsd/html/xxx.html"},
            {"view_file": vue, "menu_link": "/plans/dispatch/:id"},
            {"view_file": router, "menu_link": "/plans/dispatch/:id"},
            {"view_file": router, "menu_link": "/#/plans/list"},
            {"view_file": "different/" + vue, "menu_link": "/other"},
        ]
        self.assertEqual(resolve_menu_links("ui", new, [router], entries),
                         ["/scsd/html/xxx.html", "/eomp/view/cqOnlineStat", "/plans/dispatch/:id", "/#/plans/list"])
        self.assertEqual(resolve_menu_links("ui", [], [xml, html], entries), [])

    def test_normalization_and_safe_delivery(self):
        from app.domain import visible_delivery_artifacts
        from app.services.delivery import ArtifactService

        path = "/eomp/view/cqOnlineStat"
        for invalid in ["javascript:alert(1)", "//other.host/path", "/%2e%2e/x", "https://a/x", "src/page.vue",
                        "/src/views/page.vue", "/scsd?a=b&token=secret", "/src/router.ts"]:
            self.assertFalse(menu_path(invalid))
        items = [{"kind": "menu_link", "name": p, "external_url": p} for p in ("/netorder" + path, path, "//host")]
        shown = visible_delivery_artifacts("sichuan_auto_review", items)
        self.assertEqual([item["name"] for item in shown], [path])
        self.assertEqual(items[0]["name"], "/netorder" + path)
        manifest = ArtifactService().delivery_manifest_html({"artifacts": items})
        self.assertEqual(manifest.count(path), 1)
        self.assertNotIn("/netorder/", manifest)
        self.assertNotIn('href="/eomp', manifest)

    def test_delivery_is_scoped_to_frozen_commit_and_idempotent(self):
        from app.services.delivery import ArtifactService

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def git(*args):
                return subprocess.check_output(["git", "-C", folder, *args], text=True).strip()
            git("init", "-q")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "test")
            git("commit", "--allow-empty", "-qm", "base")
            base = git("rev-parse", "HEAD")
            path = "src/main/webapp/scsd/html/xxx.html"
            (root / path).parent.mkdir(parents=True)
            (root / path).write_text("page")
            git("add", "--", path)
            git("commit", "-qm", "page")
            head = git("rev-parse", "HEAD")
            (root / path).with_name("other.html").write_text("concurrent")
            items = []
            def record(rid, kind, name, local_path, external_url):
                items.append({"kind": kind, "name": name, "external_url": external_url})
                return len(items)
            service = ArtifactService(recorder=record, detail_loader=lambda _: {"artifacts": items})
            for _ in range(2):
                service.collect_menu_links("id", root, base, commit=head, changed_paths=[path])
            self.assertEqual([i["name"] for i in items], ["/scsd/html/xxx.html"])
