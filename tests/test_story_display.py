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

    def test_browser_entry_icons_use_the_original_mark(self):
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

    def test_windows_icons_use_the_compact_infinity_mark(self):
        desktop = ROOT / "desktop"
        self.assertIn("../icons/autodev.png", (desktop / "ui/workspace.slint").read_text("utf8"))
        self.assertIn("icons/autodev.ico", (desktop / "build.rs").read_text("utf8"))
        self.assertEqual((desktop / "installer.nsi").read_text("utf8").count(r"icons\autodev.ico"), 2)
        self.assertIn(r"icons\autodev.ico", (desktop / "package-windows.ps1").read_text("utf8"))
        with Image.open(desktop / "icons/autodev.png") as window:
            self.assertEqual(window.size, (512, 512))
            self.assert_compact_mark(window)
        with Image.open(desktop / "icons/autodev.ico") as icon:
            expected = {(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)}
            self.assertTrue(expected <= icon.ico.sizes())
            for size in icon.ico.sizes():
                with self.subTest(size=size):
                    self.assert_compact_mark(icon.ico.getimage(size))

    def assert_compact_mark(self, image):
        pixels = image.convert("RGBA")
        w = pixels.width
        self.assertEqual(pixels.getpixel((0, 0))[3], 0)
        # Compare the middle row with the backing visible inside the left loop.
        backing = pixels.getpixel((round(w / 3), w // 2))
        self.assertEqual(backing[3], 255)
        row = (pixels.getpixel((x, w // 2)) for x in range(w // 25, w - w // 25))
        active = [max(abs(a - b) for a, b in zip(color[:3], backing[:3])) >= 80 for color in row]
        # Two chevrons and three strokes of the infinity sign stay separate.
        self.assertEqual(sum(on and not prev for on, prev in zip(active, [False] + active)), 5)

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
