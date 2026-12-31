"""Check user-facing layout inputs and the shared brand artwork."""
from pathlib import Path
import json
import unittest

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


class StoryPresentationTests(unittest.TestCase):
    def test_daily_forms_leave_project_resolution_to_existing_context(self):
        for name in ("app/templates/daily.html", "app/static/daily.js"):
            text = (ROOT / name).read_text("utf8")
            for control in ('id="dy-project"', 'id="dy-pref-project"', '$("project")', '$("pref-project")'):
                self.assertNotIn(control, text)
        form = (ROOT / "desktop/ui/daily.slint").read_text("utf8")
        self.assertNotIn('label:"所属项目"', form)
        self.assertNotIn('root.act("pref-project"', form)
        self.assertIn('label:"工作身份"', form)
        self.assertIn('label:"填报日期"', form)

    def test_all_browser_and_windows_entry_icons_use_the_original_mark(self):
        for name in ("index", "intake", "login", "project-qa", "mobile", "mobile-release"):
            page = (ROOT / f"app/templates/{name}.html").read_text("utf8")
            self.assertIn('rel="icon" href="/static/brand/', page)
            self.assertNotRegex(page, r'rel="(?:icon|apple-touch-icon)" href="/static/citrus/')
        for name in ("site", "mobile"):
            manifest = json.loads((ROOT / f"app/static/brand/{name}.webmanifest").read_text("utf8"))
            for icon in manifest["icons"]:
                self.assertTrue(icon["src"].startswith("/static/brand/"))
                with Image.open(ROOT / "app" / icon["src"].lstrip("/")) as img:
                    self.assertEqual(f"{img.width}x{img.height}", icon["sizes"])
        self.assertIn("brand/autodev-mark.png", (ROOT / "desktop/ui/workspace.slint").read_text("utf8"))
        self.assertIn("brand/favicon.ico", (ROOT / "desktop/build.rs").read_text("utf8"))
        self.assertEqual((ROOT / "desktop/installer.nsi").read_text("utf8").count(r"brand\favicon.ico"), 2)

    def test_infinity_icon_includes_both_chevrons(self):
        for file in ("favicon.ico","autodev-mark.png","autodev-app-icon.png","apple-touch-icon.png"):
            with Image.open(ROOT / "app/static/brand" / file) as image:
                if file.endswith(".ico"):
                    self.assertTrue({(16,16),(32,32),(48,48),(256,256)} <= image.ico.sizes())
                pixels = image.convert("RGBA")
                # At the horizontal midline the chevrons form two separate
                # outer strokes in addition to the three strokes of the loop.
                # The charcoal backing is 21, while the dark logo facets start above 35.
                row = (pixels.getpixel((x, pixels.height // 2)) for x in range(pixels.width))
                active = [a > 100 and max(r, g, b) > 35 for r, g, b, a in row]
                runs = sum(visible and not previous for visible, previous in zip(active, [False] + active))
                self.assertEqual(runs, 5, file)
