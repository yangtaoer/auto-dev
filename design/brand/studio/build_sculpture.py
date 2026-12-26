"""AutoDev / Folded circuit. Run with Blender 4.5 (bpy), output outside the tree.

python build_sculpture.py OUT [poster|film|proof]
A complete 8 second seamless turntable with an independent moving softbox.
"""
import sys
from pathlib import Path
from math import cos, sin, pi, tau, radians
import bpy
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
out = Path(argv[0]).resolve()
mode = argv[1] if len(argv) > 1 else "proof"
out.mkdir(parents=True, exist_ok=True)
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = {"proof": 10, "poster": 72, "film": 24}[mode]
scene.cycles.use_denoising = True
scene.cycles.max_bounces = 5
scene.cycles.glossy_bounces = 3
scene.cycles.sample_clamp_indirect = 3.0
scene.cycles.use_adaptive_sampling = False
devices = bpy.context.preferences.addons["cycles"].preferences
if any(dev.type == "OPTIX" for dev in devices.get_devices_for_type("OPTIX")):
    devices.compute_device_type = "OPTIX"
    for dev in devices.devices:
        dev.use = dev.type == "OPTIX"
    scene.cycles.device = "GPU"
    scene.cycles.denoiser = "OPTIX"
scene.render.use_persistent_data = True
scene.render.resolution_x = {"proof": 960, "poster": 1920, "film": 1280}[mode]
scene.render.resolution_y = scene.render.resolution_x * 5 // 8
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.render.image_settings.color_mode = "RGB"
scene.render.fps = 24
scene.view_settings.view_transform = "AgX"
scene.view_settings.look = "AgX - Medium High Contrast"
scene.world = bpy.data.worlds.new("Midnight")
scene.world.color = (.042, .045, .054)
scene.frame_end = 192
collection = scene.collection.objects


def material(name, color, metal, roughness, coat=.26, light=0):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    p = mat.node_tree.nodes.get("Principled BSDF")
    mat.diffuse_color = (*color, 1)
    for key, value in {
        "Base Color": (*color, 1), "Metallic": metal, "Roughness": roughness,
        "Coat Weight": coat, "Coat Roughness": .16,
        "Emission Color": (*color, 1), "Emission Strength": light,
    }.items():
        p.inputs[key].default_value = value
    return mat


fire = material("Vermilion lacquer", (.94, .095, .009), .36, .26)
citrus = material("Clementine", (1, .218, .014), .34, .245)
blood = material("Blood orange", (.72, .041, .008), .48, .23)
gold = material("Saffron", (1, .395, .024), .46, .25)
petrol = material("Petrol blue", (.005, .155, .17), .55, .24)
lagoon = material("Lagoon", (.005, .29, .29), .4, .245)
edge = material("Cut champagne edge", (.93, .58, .265), .95, .2)
rose = material("Polished copper", (.69, .227, .075), .94, .23)
graphite = material("Smoked titanium", (.063, .074, .079), .85, .245)
inset = material("Black ceramic", (.009, .014, .02), .57, .3)
trace = material("Amber filament", (1, .17, .01), .23, .24, light=2.5)
stage = material("Ink", (.003, .004, .006), .38, .365, .045)

rig = bpy.data.objects.new("01   /   Continuous delivery", None)
collection.link(rig)


def solid(name, verts, faces, mats, bevel=0, smooth=True):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    ob = bpy.data.objects.new(name, mesh)
    collection.link(ob)
    ob.parent = rig
    for mat in mats:
        mesh.materials.append(mat)
    if smooth:
        mesh.shade_smooth()
        mesh.set_sharp_from_angle(angle=radians(35))
    if bevel:
        m = ob.modifiers.new("Machined roundover", "BEVEL")
        m.width = bevel
        m.segments = 4
        m.harden_normals = True
        m.limit_method = "ANGLE"
        m.angle_limit = radians(31)
        n = ob.modifiers.new("Surface", "WEIGHTED_NORMAL")
        n.keep_sharp = True
    return ob


# A spatial lemniscate. Counter-twist keeps the enamel facing the lens at the crossover.
def point(t, across, depth):
    c, s = cos(t), sin(t)
    mid = Vector((2.075*s, .625*c, 1.03*sin(2*t)))
    tangent = Vector((2.075*c, -.625*s, 2.06*cos(2*t))).normalized()
    up = Vector((-tangent.z, 0, tangent.x)).normalized()
    front = tangent.cross(up)
    phi = -.28*sin(2*t+.25) + .33*s - .12
    w = .424 + .045*cos(2*t+.6)
    crown = .046 * (1 - across**2)
    return (mid + (up*cos(phi) + front*sin(phi))*across*w
            + (front*cos(phi) - up*sin(phi))*(depth + crown))


def sweep(name, profile, mat, bevel=0, start=None, end=None, steps=288):
    """Profile in width / depth. Top panels have diagonally cut ends."""
    count = len(profile)
    closed = start is None
    verts, faces = [], []
    for i in range(steps + int(not closed)):
        for j, (w, d) in enumerate(profile):
            t = tau*i/steps if closed else start(w)+(end(w)-start(w))*i/steps
            verts.append(point(t, w, d))
            if i < steps:
                a, b = i*count+j, i*count+(j+1)%count
                size = steps * count if closed else (steps+1)*count
                faces.append([a, (a+count)%size, (b+count)%size, b])
    if not closed:
        faces += [list(range(count)), list(reversed(range(steps*count, (steps+1)*count)))]
    ob = solid(name, verts, [f[::-1] for f in faces], [mat], bevel)
    return ob


def strip(name, a, b, d, h, mat, bevel):
    sweep(name, [(a,d), (b,d), (b,h), (a,h)], mat, bevel=bevel)


strip("01.1  Structural copper spine", -1, 1, -.29, -.172, rose, .048)
strip("01.2  Inner graphite", -.98, .98, -.18, .075, graphite, .023)
strip("01.3  Light guide", -.988, .988, -.105, -.08, trace, .008)
strip("01.4  Floating gold bezel", -1.01, 1.01, .03, .11, edge, .02)
strip("01.5  Recess", -.973, .973, .09, .149, inset, .012)
for side in (-1, 1):
    m = .99*side
    strip("01.6  Engraved line", m-.011, m+.011, -.168, -.146, edge, .005)

# Cuts deliberately align with the changing facets of the two-tone brand mark.
# angles in degrees, bias of each cut at the two edges, enamel colour
facets = [
    (-10, 4, citrus), (11, -4, fire), (32, 7, citrus), (55, -8, blood),
    (76, 5, graphite), (89, -3, citrus), (112, 7, fire), (135, -7, blood),
    (155, 6, fire), (169, -4, petrol), (185, 5, lagoon), (197, -5, fire),
    (222, 6, citrus), (245, -6, gold), (261, 4, graphite), (273, -6, fire),
    (297, 7, gold), (319, -8, blood), (337, 5, fire),
]
for i, (a, skew, color) in enumerate(facets):
    b, skew2, _ = (facets + [(350, 4, None)])[i+1]
    sweep("02.%02d  %s" % (i, color.name),
          [(-.928,.14), (.928,.14), (.928,.287), (.46,.297), (0,.301), (-.46,.297), (-.928,.287)],
          color, bevel=.019, start=lambda w: radians(a+skew*w+.19),
          end=lambda w: radians(b+skew2*w-.19), steps=b-a)


# Two free-standing code brackets, each milled from a single billet with a split inlay.
def bracket(sign):
    x0 = 2.84
    def layer(name, z0, z1, w, back, face, mat, bevel):
        zs = [z0] + ([0] if z0 < 0 < z1 else []) + [z1]
        coords = [(x0+.72-abs(z)+w*e, z) for e in (1,-1) for z in (zs if e==1 else reversed(zs))]
        vs = [(sign*x, -d, z) for d in (face, back) for x,z in coords]
        n = len(coords)
        fs = [list(range(n)), list(reversed(range(n,2*n)))]
        fs += [[(i+1)%n, i, i+n, (i+1)%n+n] for i in range(n)]
        solid(name, vs, [f[::sign] for f in fs], [mat], bevel, False)

    layer("03   /   Angular chassis", -.714,.714,.243,-.20,.12,graphite,.075)
    layer("03.1  Hardware", -.709,.709,.236,.09,.165,edge,.02)
    layer("03.2  Centre", -.335,.335,.215,.15,.327,fire,.045)
    layer("03.3  Upper", .344,.703,.215,.15,.327,petrol if sign>0 else gold,.042)
    layer("03.4  Lower", -.703,-.344,.215,.15,.327,gold if sign>0 else petrol,.042)


    # Three small signal pins recessed in the tip form a directional data trail.
    for i in range(3):
        x = sign*(x0+.756-i*.099)
        for depth, radius, mat in ((.325, .041, rose), (.332, .028, trace if i == 0 else inset)):
            bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=radius, depth=.013,
                                               location=(x,-depth,0), rotation=(pi/2,0,0))
            pin = bpy.context.object
            pin.name = "03.5  Data"
            pin.data.materials.append(mat)
            pin.parent = rig


bracket(-1)
bracket(1)
bpy.ops.mesh.primitive_plane_add(size=620, location=(0,0,-1.98))
floor = bpy.context.object
floor.name = "04   /   Obsidian plinth"
floor.data.materials.append(stage)


def aim(ob, position, focus=(0,0,0)):
    ob.location = position
    ob.rotation_euler = (Vector(focus)-Vector(position)).to_track_quat("-Z", "Y").to_euler()


def light(name, position, power, size, height, tint, focus=(0,0,0)):
    data = bpy.data.lights.new(name, "AREA")
    data.energy, data.color, data.shape = power, tint, "RECTANGLE"
    data.size, data.size_y = size, height
    ob = bpy.data.objects.new(name, data)
    collection.link(ob)
    aim(ob, position, focus)
    return ob


light("Key", (-3,-4.5,6.2), 680, 6, 2.1, (1,.85,.71))
light("Fill", (4,-6,1.1), 330, 3.9, 4.4, (.75,.88,1))
light("Rim", (1,1.4,4.7), 1000, 6,.45, (1,.71,.48))
light("Ice", (-5,1,1.8), 440, .55, 4, (.36,.8,1))
light("Kicker", (5,1,1.8), 400, .4, 5, (1,.41,.15))
light("Bounce", (0,0,-1.77), 68, 5, 1, (1,.27,.075))
sweep_light = light("Travelling reflection", (0,-4,3), 290, .68, 4, (1, .952, .881))
camera = bpy.data.objects.new("Product / 82 mm", bpy.data.cameras.new("Studio"))
collection.link(camera)
scene.camera = camera
camera.data.lens = 82
aim(camera, (0,-20.2,3.25), (0,0,-.14))
for i in range(scene.frame_end+1):
    t = tau*i/scene.frame_end
    rig.rotation_euler = (radians(1+7*sin(t)), radians(-9+5*sin(t)), radians(-12+17*sin(t-.1)))
    rig.location.z = .09*sin(t*2)
    rig.keyframe_insert(data_path="rotation_euler", frame=i+1)
    rig.keyframe_insert(data_path="location", frame=i+1)
    aim(sweep_light, (6*sin(t-1.22), -5.5, 2+2.9*cos(t)))
    sweep_light.keyframe_insert(data_path="location", frame=i+1)
    sweep_light.keyframe_insert(data_path="rotation_euler", frame=i+1)
scene.frame_set(1)
if mode == "film":
    scene.render.filepath = str(out/"frame-")
    bpy.ops.render.render(animation=True)
else:
    if mode == "poster":
        scene.render.filepath = "//frame-"
        bpy.ops.wm.save_as_mainfile(filepath=str(out/"AutoDev-Folded-Circuit.blend"), compress=True)
    scene.render.filepath = str(out/(mode+".png"))
    bpy.ops.render.render(write_still=True)
