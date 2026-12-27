"""Animated botanical and mechanical desk miniatures for AutoDev Windows.

Run with Blender 4.5 or its bpy distribution. Geometry and animation are
constructed here. Outputs (including .blend projects) go to a separate folder.
"""

from pathlib import Path
import json
import sys
from math import pi, tau, sin, cos, radians
import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2]
ARGS = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else sys.argv[1:]
OUT = Path(ARGS[0]).resolve()
CAT = json.loads((ROOT / "app/static/themes/catalog.json").read_text("utf8"))["themes"]
N = 48


def rgb(raw):
    return tuple((int(raw[i : i + 2], 16) / 255) ** 2.2 for i in (1, 3, 5))


def mat(name, col, metal=0, rough=0.32, light=0, coat=0.22):
    c = rgb(col) if isinstance(col, str) else col
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    m.diffuse_color = (*c, 1)
    p = m.node_tree.nodes["Principled BSDF"]
    for k, v in {
        "Base Color": (*c, 1),
        "Roughness": rough,
        "Metallic": metal,
        "Coat Weight": coat,
        "Coat Roughness": 0.17,
        "Emission Color": (*c, 1),
        "Emission Strength": light,
    }.items():
        p.inputs[k].default_value = v
    return m


def group(name, loc=(0, 0, 0), parent=None):
    obj = bpy.data.objects.new(name, None)
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = parent
    obj.location = loc
    return obj


def finish(obj, paint, parent, name, bev=0, smooth=True):
    obj.name = name
    obj.parent = parent
    obj.data.materials.append(paint)
    if smooth:
        for f in obj.data.polygons:
            f.use_smooth = True
    if bev:
        b = obj.modifiers.new("Rolled edge", "BEVEL")
        b.width = bev
        b.segments = 4
        b.harden_normals = True
        obj.modifiers.new("Weighted highlights", "WEIGHTED_NORMAL")
    return obj


def ball(p, s, c, parent, name="Enamel", rot=(0, 0, 0)):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=40, ring_count=24, location=p)
    obj = finish(bpy.context.object, c, parent, name)
    obj.scale = s if isinstance(s, tuple) else (s, s, s)
    obj.rotation_euler = rot
    return obj


def cube(p, s, c, parent, bev=0.026, rot=(0, 0, 0), name="Inlay"):
    bpy.ops.mesh.primitive_cube_add(size=1, location=p)
    ob = bpy.context.object
    for v in ob.data.vertices:
        v.co.x *= s[0]
        v.co.y *= s[1]
        v.co.z *= s[2]
    ob.rotation_euler = rot
    return finish(ob, c, parent, name, bev, False)


def disc(p, r, h, c, parent, bev=0.025, rot=(0, 0, 0), name="Plinth"):
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=96, radius=r, depth=h, location=p, rotation=rot
    )
    return finish(bpy.context.object, c, parent, name, bev)


def ring(p, r, wire, c, parent, rot=(0, 0, 0), name="Orbit"):
    bpy.ops.mesh.primitive_torus_add(
        major_radius=r,
        minor_radius=wire,
        major_segments=96,
        minor_segments=12,
        location=p,
        rotation=rot,
    )
    return finish(bpy.context.object, c, parent, name)


def arc(points, w, c, parent, name="Filament", cyclic=False):
    path = bpy.data.curves.new(name, "CURVE")
    path.dimensions = "3D"
    path.resolution_u = 4
    path.bevel_depth = w
    path.bevel_resolution = 4
    seg = path.splines.new("POLY")
    seg.points.add(len(points) - 1)
    for v, pt in zip(seg.points, points):
        v.co = (*pt, 1)
    seg.use_cyclic_u = cyclic
    obj = bpy.data.objects.new(name, path)
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = parent
    obj.data.materials.append(c)
    return obj


def shell(name, coords, faces, c, parent, thick=0.022):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(coords, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    finish(obj, c, parent, name, 0, False)
    m = obj.modifiers.new("Thickness", "SOLIDIFY")
    m.thickness = thick
    b = obj.modifiers.new("Fine edge", "BEVEL")
    b.width = 0.009
    b.segments = 3
    return obj


def leaf(p, d, span, c, vein, parent):
    pivot = group("Foliage", p, parent)
    pivot.rotation_euler = Vector(d).to_track_quat("Z", "Y").to_euler()
    length = Vector(d).length
    verts = []
    faces = []
    spine = []
    for i in range(17):
        t = i / 16
        w = span * (0.015 + sin(t * pi) ** 0.77)
        y = span * (t * t * 0.64 - 0.19 * sin(t * pi))
        verts.extend(
            [
                (-w, y + span * 0.24 * sin(t * pi), t * length),
                (0, y, t * length),
                (w, y + span * 0.24 * sin(t * pi), t * length),
            ]
        )
        spine.append((0, y - 0.008, t * length))
        if i:
            j = i * 3
            faces.extend([(j - 3, j - 2, j + 1, j), (j - 2, j - 1, j + 2, j + 1)])
    ob = shell("Curved leaf", verts, faces, c, pivot, 0.018)
    for f in ob.data.polygons:
        f.use_smooth = True
    arc(spine[:-3], 0.009, vein, pivot, "Vein")
    return pivot


def light(p, color, watts, size):
    data = bpy.data.lights.new("Studio softbox", "AREA")
    data.color = color
    data.energy = watts
    data.shape = "DISK"
    data.size = size
    ob = bpy.data.objects.new("Studio softbox", data)
    bpy.context.scene.collection.objects.link(ob)
    ob.location = p
    ob.rotation_euler = (
        (Vector((0, 0, 1.3)) - ob.location).to_track_quat("-Z", "Y").to_euler()
    )


def model(theme, small):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.resolution_percentage = 100
    scene.render.resolution_x = 264 if small else 528
    scene.render.resolution_y = 240 if small else 480
    scene.render.fps = 20
    scene.frame_start = 1
    scene.frame_end = N
    scene.render.use_persistent_data = True
    scene.cycles.samples = 13 if small else 36
    scene.cycles.max_bounces = 5
    scene.cycles.sample_clamp_indirect = 3.5
    scene.cycles.use_denoising = True
    pref = bpy.context.preferences.addons["cycles"].preferences
    if any(dev.type == "OPTIX" for dev in pref.get_devices_for_type("OPTIX")):
        pref.compute_device_type = "OPTIX"
        for dev in pref.devices:
            dev.use = dev.type == "OPTIX"
        scene.cycles.device = "GPU"
        scene.cycles.denoiser = "OPTIX"
    else:
        scene.render.threads_mode = "FIXED"
        scene.render.threads = 6
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.world = bpy.data.worlds.new("Sky fill")
    scene.world.color = (0.29, 0.32, 0.37)
    scene.render.filepath = str(OUT)
    camera = bpy.data.objects.new(
        "Product camera", bpy.data.cameras.new("Parallel lens")
    )
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = 4.28
    camera.location = (0, -10, 4.9)
    camera.rotation_euler = (
        (Vector((0, 0, 1.38)) - camera.location).to_track_quat("-Z", "Y").to_euler()
    )
    key = theme["scene"]
    night = theme["mode"] == "dark"
    palettes = {
        "garden": ("#23956a", "#afe069", "#fff2bd", "#087865"),
        "moon": ("#31366d", "#98b2fc", "#ffe4a8", "#424c82"),
        "sky": ("#4093da", "#a4d8ff", "#f9fbff", "#70c8f2"),
        "autumn": ("#ad4929", "#ffb138", "#fff4c0", "#f69848"),
        "paper": ("#d26a51", "#ffbe83", "#fff9d9", "#679f8a"),
        "ocean": ("#03497c", "#3ee9e4", "#fd826d", "#09a7c2"),
        "space": ("#293545", "#6ce6fb", "#f69c52", "#b55d34"),
        "porcelain": ("#327b82", "#aee3d3", "#fffcf6", "#15549c"),
        "arcade": ("#50378a", "#4bfbce", "#ff6eac", "#744dee"),
        "gallery": ("#1b2834", "#b7c4c8", "#ffffff", "#434550"),
    }
    base, tint, ivory, deep = palettes[key]
    light((-3.6, -4.3, 6), (1, 0.86, 0.67), 510, 4.1)
    light((3.5, -2, 3.7), (0.65, 0.85, 1), 240, 3.4)
    light((1.2, 3.3, 4.6), rgb(tint), 560 if night else 410, 2.7)
    jade = mat("Body glaze", base, 0.22, 0.29)
    accent = mat("Frosted trim", tint, 0.18, 0.27, 0.14)
    edge = mat("Accent stripe", deep, 0.28, 0.23)
    bone = mat("Ceramic", ivory, 0.05, 0.35)
    copper = mat("Chamfered brass", "#e39942", 0.76, 0.22)
    black = mat("Carbon glass", "#141928", 0.35, 0.14)
    white = mat("Milk opal", "#fffdf5", 0.07, 0.29)
    orange = mat("Clementine lacquer", "#ff8118", 0.07, 0.33)
    peel = mat("Tangerine peel", "#ed5615", 0.04, 0.38)
    green = mat("Leaf glaze", "#67ab38", 0.08, 0.33)
    inner = mat("Growth line", "#c3f981", 0.04, 0.36)
    ray = mat("Fiber light", ivory, 0.08, 0.25, 1.25)
    neon = mat("Beacon", tint, 0.14, 0.24, 1.7)
    rose = mat("Cheeks", "#ff6142", 0.0, 0.45)
    stage = group("AutoDev / " + theme["id"])
    basegroup = group("01 / rotating undercarriage", (0, 0, 0), stage)
    disc((0, 0, 0.17), 1.46, 0.20, jade, basegroup, 0.082)
    disc(
        (0, 0, 0.285),
        1.56,
        0.10,
        copper if key not in ("gallery", "sky") else edge,
        basegroup,
        0.044,
    )
    disc((0, 0, 0.385), 1.62, 0.17, edge, basegroup, 0.072)
    disc((0, 0, 0.485), 1.52, 0.10, jade if night else bone, basegroup, 0.037)
    ring((0, 0, 0.54), 1.40, 0.025, accent, basegroup)
    ring((0, 0, 0.34), 1.595, 0.014, ray, basegroup)
    for i in range(40):
        t = tau * i / 40
        cube(
            (1.302 * sin(t), 1.302 * cos(t), 0.543),
            (0.037, 0.105 if i % 5 == 0 else 0.055, 0.018),
            copper if i % 5 else accent,
            basegroup,
            0.008,
            (0, 0, -t),
        )
    for i in range(8):
        t = tau * i / 8
        disc(
            (1.497 * sin(t), 1.497 * cos(t), 0.469),
            0.042,
            0.024,
            copper,
            basegroup,
            0.009,
        )
    disc((0, 0, 0.55), 0.97, 0.07, accent, stage, 0.034)
    ring((0, 0, 0.593), 0.883, 0.022, edge, stage)
    # The figure's pivot is between the feet. The upper rig follows the
    # weight shift while the individual leaf, hands and eyelids have their own arcs.
    hero = group("02 / Orange", (0, -0.13, 1.38), stage)
    ball((0, 0, 0), (0.768, 0.706, 0.72), orange, hero, "Citrus")
    for side in [-1, 1]:
        ball((side * 0.277, -0.164, 0.673), (0.125, 0.055, 0.027), peel, hero, "Dimple")
        ball((side * 0.301, -0.205, -0.664), (0.216, 0.274, 0.115), peel, hero, "Shoe")
        ball(
            (side * 0.437, -0.579, -0.047),
            (0.093, 0.025, 0.046),
            rose,
            hero,
            "Blush",
            (0, 0, side * 0.56),
        )
    eyes = []
    hands = []
    for side in [-1, 1]:
        blink = group("Eyelid", (side * 0.249, -0.657, 0.116), hero)
        ball((0, 0, 0), (0.060, 0.048, 0.118), black, blink, "Obsidian eye")
        ball((-0.014, -0.041, 0.047), 0.017, white, blink, "Catchlight")
        eyes.append(blink)
        hand = group("Mitten pivot", (side * 0.678, -0.064, -0.173), hero)
        ball(
            (side * 0.104, -0.132, 0.02), (0.137, 0.155, 0.182), orange, hand, "Mitten"
        )
        hands.append(hand)
    arc(
        [
            (0.106 * cos(a), -0.692, -0.049 - 0.091 * sin(a))
            for a in [pi * i / 20 for i in range(21)]
        ],
        0.016,
        black,
        hero,
        "Smile",
    )
    disc((0, 0, 0.74), 0.057, 0.169, green, hero, 0.022, (-0.15, 0.18, 0), "Stem")
    shoot = group("Sprout", (0, 0, 0.811), hero)
    leaf((0, 0, 0), (0.41, -0.09, 0.20), 0.137, green, inner, shoot)
    leaf((0.01, 0.012, 0), (-0.25, -0.04, 0.095), 0.09, inner, green, shoot)
    # Enamel infinity badge on the front edge of the plinth.
    plaque = group("03 / Continuous delivery", (0, -1.573, 0.41), stage)
    cube((0, 0, 0), (0.77, 0.105, 0.245), jade, plaque, 0.048)
    arc(
        [
            (0.212 * sin(t), -0.068 + 0.024 * cos(t), 0.081 * sin(2 * t))
            for t in [i * tau / 96 for i in range(96)]
        ],
        0.022,
        ray,
        plaque,
        "Infinity",
        True,
    )
    for s in (-1, 1):
        arc(
            [
                (s * 0.256, -0.068, 0.061),
                (s * 0.322, -0.068, 0),
                (s * 0.256, -0.068, -0.061),
            ],
            0.016,
            copper,
            plaque,
        )
    floating = group("04 / Motion study", (0, 0.26, 1.54), stage)

    def pebble(x, y, z, r, m):
        ball((x, y, z), (r, r * 0.92, r * 0.74), m, stage, "River stone")

    if key in ("garden", "autumn"):
        for side in (-1, 1):
            for i in range(6):
                x = side * (0.83 + i * 0.075)
                y = 0.56 - i * 0.182
                leaf(
                    (x, y, 0.52),
                    (side * (0.21 + 0.034 * i), -0.21, 0.60 + 0.45 * cos(i * 0.75)),
                    0.18 if i % 2 else 0.21,
                    [edge, accent, jade][i % 3],
                    bone,
                    stage,
                )
                pebble(x + 0.17 * side, y, 0.595, 0.138, accent if i % 2 == 0 else jade)
            for i in range(2):
                x = side * (1.10 + i * 0.28)
                z = 1.59 - i * 0.28
                for n in range(5):
                    a = n * tau / 5
                    ball(
                        (x + 0.115 * cos(a), -0.014, z + 0.115 * sin(a)),
                        (0.094, 0.05, 0.085),
                        white if key == "garden" else accent,
                        stage,
                        "Bloom",
                    )
                ball((x, -0.088, z), 0.069, copper, stage, "Pollen")
        if key == "autumn":
            for i in range(3):
                leaf(
                    (1.23 - 0.2 * i, -0.18, 0.58 + 0.115 * i),
                    (0.32, -0.16, 0.26),
                    0.15,
                    accent,
                    bone,
                    floating,
                )
        else:
            ball(
                (-1.18, -0.22, 0.54),
                (0.152, 0.122, 0.123),
                copper,
                floating,
                "Bumblebee",
            )
            for s in (-1, 1):
                ball(
                    (-1.18 + s * 0.071, -0.18, 0.66),
                    (0.09, 0.05, 0.119),
                    white,
                    floating,
                    "Wing",
                    (0, s * 0.41, 0),
                )
    elif key == "moon":
        arc(
            [
                (1.19 + 0.437 * cos(t), 0, 0.56 + 0.437 * sin(t))
                for t in [radians(68 + 240 * i / 52) for i in range(53)]
            ],
            0.098,
            ray,
            floating,
            "Crescent",
        )
        for s in [-1, 1]:
            for i in range(3):
                leaf(
                    (s * (0.86 + 0.142 * i), 0.15, 0.55),
                    (s * 0.31, -0.15, 0.64 + i * 0.16),
                    0.112,
                    [edge, accent, jade][i],
                    white,
                    stage,
                )
        for x, y, z in [
            (-1.25, -0.03, 0.51),
            (-0.87, 0.3, 0.97),
            (0.73, 0.2, 0.80),
            (-1.53, 0.08, 0.12),
            (1.51, -0.12, 0.27),
        ]:
            for a in [0, pi / 2]:
                ball(
                    (x, y, z),
                    (0.031, 0.04, 0.106),
                    ray,
                    floating,
                    "Starlight",
                    (0, a, 0),
                )
    elif key in ("sky", "paper"):
        for s in [-1, 1]:
            for i in range(4):
                x = s * (0.89 + i * 0.198)
                ball(
                    (x, 0.26, 0.67 + 0.063 * i),
                    (0.318, 0.286, 0.214 + 0.12 * sin(pi * i / 3)),
                    white if key == "sky" else accent,
                    stage,
                    "Cloudbank",
                )
            wing = group("Folded glider", (s * 1.23, 0.06, 0.31 + s * 0.33), floating)
            wing.rotation_euler = (0.18, s * 0.23, -0.47 * s)
            shell(
                "Paper wings",
                [
                    (0, -0.71, 0),
                    (-0.48, 0.37, 0.19),
                    (-0.05, 0.23, 0),
                    (0, 0.20, -0.24),
                    (0.05, 0.23, 0),
                    (0.48, 0.37, 0.19),
                ],
                [(0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 5)],
                bone,
                wing,
                0.023,
            )
            arc([(0, -0.71, 0), (0, 0.20, -0.24)], 0.017, edge, wing)
        if key == "paper":
            for n in range(5):
                cube(
                    (1.03, -0.41, 0.603 + 0.061 * n),
                    (0.52, 0.51, 0.055),
                    [jade, bone, white][n % 3],
                    stage,
                    0.012,
                    (0, 0, n * 0.2),
                    "Sketchbook",
                )
    elif key == "ocean":
        for s in [-1, 1]:
            for i in range(4):
                x = s * (0.91 + i * 0.109)
                arc(
                    [
                        (
                            x + s * (0.17 * t + 0.083 * sin(t * 8)),
                            0.15 - 0.1 * i,
                            0.52 + t * (0.57 + 0.17 * i),
                        )
                        for t in [n / 30 for n in range(31)]
                    ],
                    0.066,
                    bone if i % 2 else accent,
                    stage,
                    "Branch coral",
                )
                for n in [0, 1]:
                    arc(
                        [
                            (x, 0.15 - 0.1 * i, 0.55 + 0.15 * n),
                            (x + s * 0.235, 0.1 - 0.1 * i, 0.68 + 0.15 * n),
                            (x + s * 0.277, 0.09 - 0.1 * i, 0.94 + 0.17 * n),
                        ],
                        0.047,
                        jade if i % 2 else bone,
                        stage,
                    )
            for i in range(4):
                x = s * (1.35 + 0.23 * cos(2.62 * i))
                z = 0.23 * i - 0.034
                r = 0.089 + (i % 3) * 0.045
                ball((x, 0.1, z), r, accent, floating, "Pearl")
                ball((x - 0.031, 0.1 - r, z + 0.026), 0.023, white, floating, "Spark")
        ring((0, 0.55, 1.42), 1.08, 0.032, accent, stage, (pi / 2, 0, 0), "Porthole")
    elif key == "space":
        for i in range(2):
            ring(
                (0, 0, 0.04),
                1.56 - i * 0.12,
                0.025,
                copper if i == 0 else accent,
                floating,
                (0.37 + i * 0.38, 0.53 - i * 0.89, 0),
            )
        moon = group("Satellite", (1.29, -0.36, 0.27), floating)
        ball((0, 0, 0), 0.23, accent, moon)
        ring((0, 0, 0), 0.36, 0.045, copper, moon, (0.35, -0.52, 0))
        for s in [-1, 1]:
            cube((s * 1.19, 0.42, 0.94), (0.18, 0.23, 0.80), jade, stage, 0.065)
            for j in range(3):
                cube(
                    (s * 1.19, 0.291, 1.1 - j * 0.14),
                    (0.115, 0.04, 0.061),
                    neon,
                    stage,
                    0.012,
                )
    elif key == "porcelain":
        for s in [-1, 1]:
            pot = group("Celadon vessel", (s * 1.134, 0.015, 0.584), stage)
            ball((0, 0, 0.246), (0.303, 0.303, 0.294), accent, pot)
            disc((0, 0, 0.484), 0.162, 0.17, bone, pot, 0.017)
            ring((0, 0, 0.57), 0.172, 0.029, edge, pot)
            for j in range(3):
                ring((0, 0, 0.26 + j * 0.045), 0.299 - 0.008 * j, 0.009, edge, pot)
            for j in range(3):
                leaf(
                    (0, 0, 0.561),
                    (s * (0.21 + (j - 1) * 0.29), -0.146, 0.37 + 0.26 * sin(j * 2)),
                    0.135,
                    [jade, bone, accent][j],
                    edge,
                    pot,
                )
        for i in range(7):
            a = tau * i / 7
            ball(
                (-1.234 + 0.131 * cos(a), 0, 0.58 + 0.131 * sin(a)),
                (0.07, 0.051, 0.12),
                bone,
                floating,
                "Lotus",
                (0, pi / 2 - a, 0),
            )
        ball((-1.234, -0.053, 0.58), 0.079, copper, floating)
    elif key == "arcade":
        for s in (-1, 1):
            for i in range(3):
                for j in range(3 - i):
                    cube(
                        (s * (0.932 + i * 0.279), -0.09, 0.694 + 0.27 * j),
                        (0.26, 0.273, 0.26),
                        [jade, accent, bone, edge][(j + i) % 4],
                        stage,
                        0.025,
                    )
            for i in range(2):
                disc(
                    (s * (1.13 + i * 0.272), 0.09, 0.47 - 0.32 * i),
                    0.209,
                    0.084,
                    copper,
                    floating,
                    0.02,
                    (pi / 2, 0, 0.25 * s),
                    "Arcade token",
                )
                cube(
                    (s * (1.13 + i * 0.272), 0.01, 0.47 - 0.32 * i),
                    (0.076, 0.075, 0.22),
                    ray,
                    floating,
                    0.014,
                )
    else:
        for s in [-1, 1]:
            ob = group("Gallery study", (s * 1.163, 0, 0.52), stage)
            cube((0, 0, 0.21), (0.48, 0.52, 0.42), white, ob, 0.057, (0, 0, s * 0.27))
            disc((0, 0, 0.645), 0.214, 0.42, jade, ob, 0.025)
            ring(
                (s * 1.27, 0.05, 0.42),
                0.282,
                0.086,
                white if s > 0 else edge,
                floating,
                (pi / 2, 0, s * 0.26),
            )
            ball((s * 1.27, 0, 0.42), 0.101, copper, floating)
    for i in range(9):
        a = tau * i / 9
        ball(
            (1.48 * sin(a), 0.94 * cos(a), 0.19 + 0.41 * cos(a * 2.0)),
            0.024 + 0.012 * (i % 3),
            neon if i % 2 else ray,
            floating,
            "Lumen",
        )
    if key in ("arcade", "space"):
        for s in (-1, 1):
            disc(
                (s * 0.72, 0, 0.02),
                0.249,
                0.138,
                jade,
                hero,
                0.035,
                (0, pi / 2, 0),
                "Headphone",
            )
            ring((s * 0.795, 0, 0.02), 0.17, 0.023, neon, hero, (0, pi / 2, 0))
            disc((s * 0.805, 0, 0.02), 0.129, 0.02, copper, hero, 0.006, (0, pi / 2, 0))
        arc(
            [
                (0.732 * cos(t), 0.08, 0.036 + 0.703 * sin(t))
                for t in [pi * i / 36 for i in range(37)]
            ],
            0.046,
            edge,
            hero,
            "Headband",
        )
        arc(
            [(0.741, -0.18, -0.058), (0.725, -0.532, -0.145), (0.507, -0.772, -0.16)],
            0.024,
            jade,
            hero,
            "Microphone",
        )
        ball((0.49, -0.775, -0.16), (0.096, 0.052, 0.055), black, hero)
    if key == "gallery":
        cap = group("Wool beret", (-0.12, 0, 0.588), hero)
        cap.rotation_euler.y = -0.15
        ball((0, 0, 0.035), (0.592, 0.578, 0.172), jade, cap)
        ring((0, 0, -0.041), 0.492, 0.047, black, cap)
        disc((-0.096, 0, 0.19), 0.044, 0.096, jade, cap)
    if key == "autumn":
        for s in (-1, 1):
            ball(
                (s * 0.126, -0.596, -0.382),
                (0.139, 0.071, 0.106),
                jade,
                hero,
                "Silk bow",
                (0, s * 0.26, 0),
            )
        ball((0, -0.643, -0.385), 0.062, copper, hero)
    if key == "paper":
        mill = group("Paper pinwheel", (-1.23, -0.15, 0.316), floating)
        for i in range(4):
            wing = group("Pinwheel wing", parent=mill)
            wing.rotation_euler.y = i * pi / 2
            shell(
                "Pleat",
                [
                    (0, 0, 0),
                    (0.245, 0.017, 0.333),
                    (-0.014, -0.102, 0.333),
                    (-0.095, -0.12, 0.136),
                ],
                [(0, 1, 2), (0, 2, 3)],
                jade if i % 2 else accent,
                wing,
            )
        ball((0, -0.046, 0), 0.058, copper, mill)
    for i in range(N + 1):
        t = tau * i / N
        k = i + 1
        if key == "paper":
            mill.rotation_euler.y = t
            mill.keyframe_insert("rotation_euler", frame=k)
        stage.rotation_euler.z = 0.154 * sin(t)
        basegroup.rotation_euler.z = -0.14 * sin(t)
        floating.location.z = 1.53 + 0.117 * sin(t + 0.62)
        floating.rotation_euler.z = -0.24 * sin(t + 0.23)
        hero.location.z = 1.38 + 0.073 * (1 - cos(t * 2))
        hero.rotation_euler = (0.031 * sin(t * 2), 0.060 * sin(t), -0.143 * cos(t))
        shoot.rotation_euler.y = 0.19 * sin(t * 2 + 0.2)
        for n, hand in enumerate(hands):
            hand.rotation_euler.y = (-1 if n else 1) * (
                0.28 + 0.75 * (0.5 + 0.5 * sin(t * 2 + n * pi))
            )
            hand.location.z = -0.17 + 0.115 * sin(t * 2 + n * pi)
        for eye in eyes:
            eye.scale.z = 1 - 0.92 * max(0, 1 - abs(i - 29) / 2)
            eye.keyframe_insert("scale", frame=k)
        for ob in (hero, stage, shoot, *hands, basegroup, floating):
            ob.keyframe_insert("rotation_euler", frame=k)
            ob.keyframe_insert("location", frame=k)
    scene.frame_set(1)
    return scene


def execute():
    mode = ARGS[1] if len(ARGS) > 1 else "poster"
    for theme in CAT:
        if len(ARGS) > 2 and theme["id"] not in ARGS[2:]:
            continue
        p = OUT / theme["id"]
        p.mkdir(parents=True, exist_ok=True)
        scene = model(theme, mode == "motion")
        if mode == "motion":
            scene.render.filepath = str(p / "frame-")
            bpy.ops.render.render(animation=True)
        else:
            scene.render.filepath = str(p / "poster.png")
            bpy.ops.wm.save_as_mainfile(
                filepath=str(p / "miniature.blend"), compress=True
            )
            bpy.ops.render.render(write_still=True)
        print("Finished", theme["id"], flush=True)


if __name__ == "__main__":
    execute()
