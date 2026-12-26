"""Guard the native page audit and keep motion off the content floor."""

import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class WorkspaceCoverage(unittest.TestCase):
    def test_every_native_page_has_an_audit_capture(self):
        script = (ROOT / "scripts/audit-desktop-pages.py").read_text("utf8")
        tree = ast.parse(script)
        screens = next(
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and getattr(node.targets[0], "id", "") == "SCREENS"
        )
        routes = set()
        for path in (ROOT / "desktop/src").glob("*.rs"):
            source = path.read_text("utf8")
            for label in re.findall(r"Page::new\(\s*([^,]+),", source):
                if label == "name" and path.name == "main.rs":
                    continue  # local_page wrapper, instantiated at the call sites below.
                names = re.findall(r'"([^"]+)"', label)
                self.assertTrue(names, (path.name, label))
                routes.update(names)
            routes.update(re.findall(r'local_page\(\s*"([^"]+)"', source))
        self.assertEqual(routes, set(screens))
        self.assertEqual(len(screens), len(set(screens.values())))
        used = {
            n.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        }
        self.assertFalse(set(screens.values()) - used)

    def test_no_workspace_ribbon_or_background_clock(self):
        for folder, globs in [
            ("app/templates", ("*.html",)),
            ("app/static", ("*.css", "motion.js")),
            ("desktop/ui", ("*.slint",)),
        ]:
            for pattern in globs:
                for path in (ROOT / folder).glob(pattern):
                    body = path.read_text("utf8")
                    self.assertNotRegex(
                        body,
                        r"(?i)\bmotion-horizon\b|\bdata-ribbon\b|\bHorizon\b",
                        str(path),
                    )
        self.assertFalse((ROOT / "desktop/ui/horizon.svg").exists())
        script = (ROOT / "app/static/motion.js").read_text("utf8")
        self.assertNotRegex(
            script,
            r"\b(requestAnimationFrame|ResizeObserver|IntersectionObserver|fitHorizon|ribbon)\(",
        )
        self.assertIn("window.AutoDevMotion", script)

    def test_mobile_packages_share_the_checked_workspace(self):
        for path in (
            "android/src/main/java/com/yangtaoer/autodev/admin/MainActivity.java",
            "harmonyos/entry/src/main/ets/pages/Index.ets",
            "ios/AutoDev/WorkspaceOrigin.swift",
        ):
            self.assertIn("/mobile/", (ROOT / "mobile" / path).read_text("utf8"))
