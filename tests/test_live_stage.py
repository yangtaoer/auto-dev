"""Portable checks for the order and integrity of the native Blender assets."""

import json
import math
from pathlib import Path
import re
import struct
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
RIG = ROOT / "desktop/src/stage/rig.rs"
SCENES = ROOT / "app/static/desktop-scenes/models"
THEMES = json.loads((ROOT / "app/static/themes/catalog.json").read_text("utf8"))[
    "themes"
]


class NativeStage(unittest.TestCase):
    def test_scene_ids_are_in_catalogue_order(self):
        ids = [t["id"] for t in THEMES]
        meshes = re.findall(
            r'include_bytes!\(\s*"(?:\.\./){3}app/static/desktop-scenes/models/([^/"]+)\.meshz"\s*\)', RIG.read_text("utf8")
        )
        self.assertEqual(meshes, ids)
        self.assertEqual({f.stem for f in SCENES.glob("*.meshz")}, set(ids))
        theatre = (ROOT / "desktop/ui/scenes.slint").read_text("utf8")
        names = json.loads(re.search(r"names:(\[.*?\]);", theatre)[1])
        self.assertEqual(names, [t["name"] for t in THEMES])

    def test_shared_citrus_actor_is_separate_from_the_theme_order(self):
        actor = ROOT / "desktop/stage/companions"
        self.assertEqual(zlib.decompress((actor / "citrus.meshz").read_bytes())[:5], b"AD3D\x01")
        poses = (actor / "citrus.poses").read_bytes()
        self.assertEqual(len(poses), 420 * (9 * 16 + 1) * 4)
        self.assertTrue(all(math.isfinite(v) for v, in struct.iter_unpack("<f", poses)))

    def test_embedded_geometry_and_transforms(self):
        # Validate the actual bytes a new offline installation will ship.
        for theme in THEMES:
            with self.subTest(theme=theme["id"]):
                data = zlib.decompress((SCENES / (theme["id"] + ".meshz")).read_bytes())
                self.assertEqual(data[:5], b"AD3D\x01")
                self.assertLess(len(data), 8 << 20)
                (shapes,) = struct.unpack_from("<I", data, 5)
                offset, triangles = 9, 0
                joints = set()
                peel = 0
                for _ in range(shapes):
                    vertices, indices = struct.unpack_from("<II", data, offset)
                    offset += 8 + 9 * vertices
                    self.assertEqual(indices % 3, 0)
                    self.assertLess(
                        max(struct.unpack_from(f"<{indices}H", data, offset)), vertices
                    )
                    offset += 2 * indices
                    (copies,) = struct.unpack_from("<I", data, offset)
                    offset += 4
                    for _ in range(copies):
                        joint, orange, *affine = struct.unpack_from(
                            "<BB6x16f", data, offset
                        )
                        self.assertLess(joint, 18)
                        self.assertTrue(all(map(math.isfinite, affine)))
                        self.assertEqual(affine[3::4], [0.0, 0.0, 0.0, 1.0])
                        if orange:
                            self.assertEqual(joint, 1)
                            peel += 1
                        joints.add(joint)
                        triangles += indices // 3
                        offset += 72
                self.assertEqual(offset, len(data))
                self.assertEqual(peel, 1)
                self.assertTrue(set(range(18)) - {9, 16} <= joints)
                self.assertEqual(9 in joints, theme["id"] == "paper-workshop")
                self.assertEqual(16 in joints, theme["id"] == "orbital-station")
                self.assertGreater(triangles, 0)
