"""Compile the ten Blender rigs to indexed, instanced meshes for the Windows GPU.
Run in the Blender 4.5 Python environment. Each file has a dictionary of unique
mesh buffers, then compact object records with their rest matrices and joint IDs.
No scripts, paths, textures, drivers or untrusted code enter the runtime format.
"""

import argparse
import collections
import hashlib
import math
from pathlib import Path
import struct
import sys
import zlib
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import studio_scenes as art

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "app/static/desktop-scenes/models"
JOINTS = {
    "02 / Orange": 1,
    "Mitten pivot": 2,
    "Mitten pivot.001": 3,
    "Eyelid": 4,
    "Eyelid.001": 5,
    "Sprout": 6,
    "01 / rotating undercarriage": 7,
    "04 / Motion study": 8,
    "Paper pinwheel": 9,
    "Shoe": 10,
    "Shoe.001": 11,
    "Courier": 12,
    "Turbine L": 13,
    "Turbine R": 14,
    "Cloud beacon": 15,
    "Satellite": 16,
    "Smile": 17,
}


def rig(theme):
    scene = art.model(theme, True)
    stage = bpy.data.objects["AutoDev / " + theme["id"]]
    # Rebase animated nodes to a neutral pose. Rust supplies smooth joint
    # matrices and an independent camera, with no fixed clip or frame index.
    for ob in scene.objects:
        if ob.animation_data:
            ob.animation_data_clear()
    for name in list(JOINTS) + [stage.name]:
        ob = bpy.data.objects.get(name)
        if ob:
            ob.rotation_euler = (0, 0, 0)
    hero = bpy.data.objects["02 / Orange"]
    hero.location = (0, -0.13, 1.38)
    bpy.data.objects["04 / Motion study"].location = (0, 0.26, 1.54)
    for suffix in ("", ".001"):
        hand = bpy.data.objects["Mitten pivot" + suffix]
        hand.location.z = -0.173
    glaze = art.mat("Courier / warm porcelain", "#fff9ed", 0.10, 0.19)
    metal = art.mat("Anodised copper", "#c37041", 0.68, 0.245)
    dark = art.mat("Oxidised enamel", "#102732", 0.36, 0.20)
    lime = art.mat("Plasma", theme["tokens"]["skin-success"], 0.23, 0.17, 1.35)
    gold = art.mat("Golden pollen", "#ffd673", 0.18, 0.14, 1.45)
    glow = art.mat("Signal", "#75fcff", 0.11, 0.12, 2.3)
    peach = art.mat("Peel highlights", "#ffc653", 0.1, 0.36)
    # Nose and cheek freckles, a gemstone clasp and tiny shoe seams.
    for side in (-1, 1):
        for j in range(3):
            x = side * (0.437 + 0.046 * j)
            y = -0.71 * math.sqrt(max(0.001, 1 - (x / 0.772) ** 2 - 0.004)) - 0.004
            art.ball(
                (x, y, 0.038 + 0.023 * (j % 2)),
                (0.015, 0.014, 0.014),
                peach,
                hero,
                "Freckle",
            )
        for j in range(2):
            art.ball(
                (side * (0.308 + 0.044 * j), -0.396, -0.664),
                (0.023, 0.016, 0.018),
                glaze,
                hero,
                "Boot stitch",
            )
    art.ball((0, -0.59, -0.403), (0.076, 0.048, 0.076), metal, hero, "Pin")
    art.ball((0, -0.623, -0.401), (0.049, 0.032, 0.049), gold, hero, "Pin jewel")
    for side in (-1, 1):
        for i in range(2):
            art.ball(
                (side * (0.24 + 0.045 * i), -0.51, 0.448 - 0.04 * i),
                (0.018, 0.012, 0.017),
                peach,
                hero,
                "Pore",
            )
    # A separate, hovering, twin-rotor survey drone with counter-rotating
    # propellers, a smoked visor, twin LED eyes and a sprung antenna.
    courier = art.group("Courier", (0, 0, 0), stage)
    art.ball((0, 0, 0), (0.257, 0.166, 0.206), glaze, courier, "Helmet")
    art.ball((0, -0.112, 0.016), (0.233, 0.104, 0.143), dark, courier, "Visor")
    art.ring((0, 0, -0.12), 0.152, 0.021, metal, courier)
    art.disc((0, 0, -0.166), 0.115, 0.06, dark, courier, 0.012)
    art.ring((0, 0, -0.188), 0.091, 0.016, glow, courier)
    art.arc([(0.04, 0, 0.15), (0.06, 0, 0.23), (0.122, 0, 0.30)], 0.012, metal, courier)
    art.ball((0.123, 0, 0.302), 0.041, gold, courier, "Beacon")
    for side in (-1, 1):
        art.ball(
            (side * 0.078, -0.210, 0.018), (0.023, 0.013, 0.044), glow, courier, "LED"
        )
        art.cube(
            (side * 0.237, 0.015, 0.004), (0.213, 0.065, 0.056), metal, courier, 0.019
        )
        engine = art.group(
            "Turbine L" if side < 0 else "Turbine R", (side * 0.358, 0, 0.033), courier
        )
        art.ring((0, 0, 0.011), 0.142, 0.021, dark, engine)
        art.ring((0, 0, 0.03), 0.141, 0.007, lime, engine)
        art.disc((0, 0, 0), 0.041, 0.123, metal, engine, 0.012)
        for j in range(3):
            a = math.tau * j / 3
            art.ball(
                (0.076 * math.cos(a), 0.076 * math.sin(a), 0.019),
                (0.066, 0.021, 0.009),
                glaze,
                engine,
                "Blade",
                (0.22, 0, a),
            )
    # Illuminated radial bars ride the turntable but react to the current job.
    ring = art.group("Cloud beacon", (0, 0, 0), stage)
    for j in range(24):
        angle = math.tau * j / 24
        art.cube(
            (1.52 * math.cos(angle), 1.52 * math.sin(angle), 0.468),
            (0.029, 0.13, 0.022),
            gold if j % 4 == 0 else lime,
            ring,
            0.008,
            (0, 0, angle),
            "Dial",
        )
    bpy.context.view_layer.update()
    return scene


def joint_for(obj):
    o = obj
    while o is not None:
        if o.name in JOINTS:
            return JOINTS[o.name]
        o = o.parent
    return 0


def encode_mesh(obj, graph):
    evaluated = obj.evaluated_get(graph)
    mesh = evaluated.to_mesh()
    try:
        mesh.calc_loop_triangles()
        vertices = []
        indices = []
        lookup = {}
        for tri in mesh.loop_triangles:
            poly = mesh.polygons[tri.polygon_index]
            for j in tri.loops:
                corner = mesh.loops[j]
                vert = mesh.vertices[corner.vertex_index]
                normal = corner.normal if poly.use_smooth else poly.normal
                # Quantization error stays under 1/10 pixel even in expanded mode.
                packed = struct.pack(
                    "<3h3b",
                    *(round(a * 8192) for a in vert.co),
                    *(round(a * 127) for a in normal),
                )
                if packed not in lookup:
                    lookup[packed] = len(vertices)
                    vertices.append(packed)
                indices.append(lookup[packed])
        assert 0 < len(vertices) < 65535
        return (
            struct.pack("<II", len(vertices), len(indices))
            + b"".join(vertices)
            + struct.pack("<%dH" % len(indices), *indices)
        )
    finally:
        evaluated.to_mesh_clear()


def compile_rig(scene, target):
    graph = bpy.context.evaluated_depsgraph_get()
    objects = collections.defaultdict(list)
    spheres = {}
    for ob in scene.objects:
        if ob.type not in ("MESH", "CURVE"):
            continue
        # Spheres in the procedural model share the same unit mesh.
        key = (
            (len(ob.data.vertices), len(ob.data.polygons))
            if ob.type == "MESH" and ob.data.name.startswith("Sphere")
            else None
        )
        if key and key in spheres:
            payload = spheres[key]
        else:
            payload = encode_mesh(ob, graph)
            if key:
                spheres[key] = payload
        material = ob.data.materials[0]
        p = material.node_tree.nodes["Principled BSDF"]
        c = material.diffuse_color[:3]
        values = (
            *[v ** (1 / 2.2) for v in c],
            p.inputs["Metallic"].default_value,
            p.inputs["Roughness"].default_value,
            p.inputs["Emission Strength"].default_value / 3,
        )
        matrix = ob.matrix_world.transposed()
        item = struct.pack(
            "<8B16f",
            joint_for(ob),
            int(ob.name.startswith("Citrus")),
            *(min(255, round(v * 255)) for v in values),
            *(v for axis in matrix for v in axis),
        )
        objects[payload].append(item)
    raw = b"AD3D\x01" + struct.pack("<I", len(objects))
    for mesh, instances in objects.items():
        raw += mesh + struct.pack("<I", len(instances)) + b"".join(instances)
    target.write_bytes(zlib.compress(raw, 9))
    print(
        target.name,
        len(objects),
        "unique shapes",
        sum(map(len, objects.values())),
        "objects",
        target.stat().st_size,
        "bytes",
        hashlib.sha256(raw).hexdigest()[:12],
        flush=True,
    )


def source_animation(scene):
    # Sample a neutral flight for people opening the exported Blender files.
    scene.frame_end = 120
    scene.render.fps = 30
    for frame in range(1, 122, 3):
        t = (frame - 1) * math.tau / 120
        for name, idx in JOINTS.items():
            ob = bpy.data.objects.get(name)
            if ob is None:
                continue
            if idx == 1:
                ob.location.z = 1.38 + 0.27 * (max(0, math.sin(t * 2)) ** 2)
                ob.rotation_euler = (
                    0.067 * math.cos(2 * t),
                    0.15 * math.sin(2 * t),
                    0.37 * math.sin(t),
                )
            elif idx in (2, 3):
                ob.rotation_euler.y = (1 if idx == 2 else -1) * (
                    0.55 + 0.65 * math.cos(t * 4)
                )
            elif idx in (4, 5):
                ob.scale.z = 1 - 0.94 * max(0, 1 - abs(frame - 52) / 4)
            elif idx == 6:
                ob.rotation_euler.y = 0.32 * math.sin(t * 3)
            elif idx == 7:
                ob.rotation_euler.z = t
            elif idx == 8:
                ob.location.z = 1.54 + 0.14 * math.cos(t * 2)
                ob.rotation_euler.z = 0.39 * math.sin(t)
            elif idx == 9:
                ob.rotation_euler.y = t * 2
            elif idx == 12:
                ob.location = (
                    1.24 * math.cos(t),
                    0.65 * math.sin(t),
                    2.28 + 0.18 * math.sin(t * 3),
                )
                ob.rotation_euler.y = 0.19 * math.sin(t * 3)
            elif idx in (13, 14, 15):
                ob.rotation_euler.z = t * (12 if idx == 13 else -12 if idx == 14 else 1)
            else:
                continue
            for name2 in ("location", "rotation_euler", "scale"):
                ob.keyframe_insert(name2, frame=frame)
    scene.frame_set(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path)
    parser.add_argument("--only")
    opt = parser.parse_args()
    FOLDER.mkdir(parents=True,exist_ok=True)
    for theme in art.CAT:
        if opt.only and theme["id"] != opt.only:
            continue
        scene = rig(theme)
        compile_rig(scene, FOLDER / (theme["id"] + ".meshz"))
        if opt.source:
            opt.source.mkdir(exist_ok=True, parents=True)
            source_animation(scene)
            bpy.ops.wm.save_as_mainfile(
                filepath=str(opt.source.resolve() / (theme["id"] + ".blend")),
                compress=True,
            )
