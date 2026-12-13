#!/usr/bin/env python3
"""Build a parametric architectural scene in headless Blender.

Run with Blender's own Python interpreter::

    blender -b -P scripts/02_build_blender_scene.py -- \
        --spec build/spec.json --out-blend build/scene.blend --ifc build/model.ifc

The scene contains parametric walls, a cove ceiling, modular cabinets, glass
partitions and a keyframed walkthrough camera. Geometry is authored in
millimetres in the spec and converted to metres in Blender (Z up). An optional
``--dxf`` input pulls wall centre-lines from the stage-1 CAD file.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from pathlib import Path

LOG = logging.getLogger("arch3d.blender")
MM = 0.001  # millimetres -> metres

try:
    import bpy  # type: ignore
except ImportError:  # allows importing constants outside Blender
    bpy = None  # type: ignore


DEFAULT_SPEC = {
    "name": "MyArchitect Demo Apartment",
    "floor": {"z": 0, "thickness": 150, "margin": 200},
    "walls": [
        {"start": [0, 0], "end": [8000, 0], "height": 2700, "thickness": 200},
        {"start": [8000, 0], "end": [8000, 6000], "height": 2700, "thickness": 200},
        {"start": [8000, 6000], "end": [0, 6000], "height": 2700, "thickness": 200},
        {"start": [0, 6000], "end": [0, 0], "height": 2700, "thickness": 200},
        {"start": [5000, 0], "end": [5000, 4500], "height": 2700, "thickness": 120},
        {"start": [5000, 4500], "end": [8000, 4500], "height": 2700, "thickness": 120},
    ],
    "ceiling": {
        "height": 2700, "cove": True,
        "cove_width": 250, "cove_depth": 120, "thickness": 80,
    },
    "cabinets": [
        {"origin": [5200, 300], "angle": 0, "count": 5, "module_width": 600,
         "depth": 600, "height": 900, "counter_thickness": 40, "gap": 6},
    ],
    "glass_partitions": [
        {"start": [5000, 4500], "end": [5000, 6000], "height": 2400, "thickness": 20},
    ],
    "camera": {
        "path": [
            [1500, 1500, 1600], [3500, 1500, 1600], [6800, 2200, 1600],
            [6800, 5000, 1600], [3000, 5000, 1600],
        ],
        "look_at": [4000, 3000, 1500],
        "fps": 24, "frame_end": 240,
    },
}


# --------------------------------------------------------------------------- #
# Blender helpers
# --------------------------------------------------------------------------- #
def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _set_input(node, names, value):
    for name in names:
        if name in node.inputs:
            node.inputs[name].default_value = value
            return True
    return False


def make_material(name, color, roughness=0.5, metallic=0.0,
                  transmission=0.0, alpha=1.0):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf is not None:
        _set_input(bsdf, ["Base Color"], (*color, 1.0))
        _set_input(bsdf, ["Roughness"], roughness)
        _set_input(bsdf, ["Metallic"], metallic)
        _set_input(bsdf, ["Transmission Weight", "Transmission"], transmission)
        _set_input(bsdf, ["Alpha"], alpha)
    if alpha < 1.0:
        mat.blend_method = "BLEND"
    return mat


def add_box(name, size, location, rotation=(0.0, 0.0, 0.0), material=None):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=location)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = (size[0], size[1], size[2])
    obj.rotation_euler = rotation
    if material is not None:
        obj.data.materials.append(material)
    return obj


def _bounds(walls_m):
    xs, ys = [], []
    for wall in walls_m:
        xs.extend([wall["start"][0], wall["end"][0]])
        ys.extend([wall["start"][1], wall["end"][1]])
    return min(xs), min(ys), max(xs), max(ys)


# --------------------------------------------------------------------------- #
# Scene components
# --------------------------------------------------------------------------- #
def build_floor(spec, walls_m, materials):
    x0, y0, x1, y1 = _bounds(walls_m)
    margin = spec.get("floor", {}).get("margin", 200) * MM
    thickness = spec.get("floor", {}).get("thickness", 150) * MM
    z = spec.get("floor", {}).get("z", 0) * MM
    add_box(
        "Floor",
        (x1 - x0 + 2 * margin, y1 - y0 + 2 * margin, thickness),
        ((x0 + x1) / 2, (y0 + y1) / 2, z - thickness / 2),
        material=materials["floor"],
    )


def build_walls(walls_m, base_z=0.0):
    for i, wall in enumerate(walls_m):
        sx, sy = wall["start"]
        ex, ey = wall["end"]
        length = math.hypot(ex - sx, ey - sy)
        if length < 1e-6:
            continue
        height = wall.get("height", 2700) * MM
        thickness = wall.get("thickness", 150) * MM
        angle = math.atan2(ey - sy, ex - sx)
        add_box(
            f"Wall_{i:02d}",
            (length, thickness, height),
            ((sx + ex) / 2, (sy + ey) / 2, base_z + height / 2),
            rotation=(0.0, 0.0, angle),
            material=bpy.data.materials.get("Wall"),
        )


def _perimeter_trim(name, x0, y0, x1, y1, z, bevel, material):
    curve = bpy.data.curves.new(name, type="CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = bevel
    curve.bevel_resolution = 4
    spline = curve.splines.new("POLY")
    spline.points.add(3)
    pts = [(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)]
    for point, (x, y, zz) in zip(spline.points, pts):
        point.co = (x, y, zz, 1.0)
    spline.use_cyclic_u = True
    obj = bpy.data.objects.new(name, curve)
    bpy.context.scene.collection.objects.link(obj)
    obj.data.materials.append(material)
    return obj


def build_cove_ceiling(spec, walls_m, materials):
    ceiling = spec.get("ceiling") or {}
    if not ceiling:
        return
    x0, y0, x1, y1 = _bounds(walls_m)
    z = ceiling.get("height", 2700) * MM
    thickness = ceiling.get("thickness", 80) * MM
    cove = ceiling.get("cove", True)
    if not cove:
        add_box("Ceiling", (x1 - x0, y1 - y0, thickness),
                ((x0 + x1) / 2, (y0 + y1) / 2, z), material=materials["ceiling"])
        return

    width = ceiling.get("cove_width", 250) * MM
    depth = ceiling.get("cove_depth", 120) * MM
    inner_x0, inner_y0 = x0 + width, y0 + width
    inner_x1, inner_y1 = x1 - width, y1 - width

    # Recessed central panel (pushed up by the cove depth).
    add_box(
        "Ceiling_Recess",
        (inner_x1 - inner_x0, inner_y1 - inner_y0, thickness),
        ((inner_x0 + inner_x1) / 2, (inner_y0 + inner_y1) / 2, z + depth),
        material=materials["ceiling"],
    )
    # Perimeter border ring at the lower ceiling plane.
    border = width
    add_box("Cove_N", (x1 - x0, border, thickness),
            ((x0 + x1) / 2, y1 - border / 2, z), material=materials["ceiling"])
    add_box("Cove_S", (x1 - x0, border, thickness),
            ((x0 + x1) / 2, y0 + border / 2, z), material=materials["ceiling"])
    add_box("Cove_E", (border, y1 - y0 - 2 * border, thickness),
            (x1 - border / 2, (y0 + y1) / 2, z), material=materials["ceiling"])
    add_box("Cove_W", (border, y1 - y0 - 2 * border, thickness),
            (x0 + border / 2, (y0 + y1) / 2, z), material=materials["ceiling"])
    # Rounded cove profile at the transition.
    _perimeter_trim("Cove_Trim", inner_x0, inner_y0, inner_x1, inner_y1,
                    z + depth / 2, max(depth * 0.35, 0.01), materials["trim"])


def build_cabinets(spec, materials):
    for idx, cab in enumerate(spec.get("cabinets", [])):
        ox, oy = cab["origin"]
        angle = math.radians(cab.get("angle", 0.0))
        count = int(cab.get("count", 4))
        module = cab.get("module_width", 600) * MM
        depth = cab.get("depth", 600) * MM
        height = cab.get("height", 900) * MM
        gap = cab.get("gap", 6) * MM
        counter = cab.get("counter_thickness", 40) * MM
        ca, sa = math.cos(angle), math.sin(angle)

        def place(local_x, local_y, local_z):
            return (
                ox * MM + local_x * ca - local_y * sa,
                oy * MM + local_x * sa + local_y * ca,
                local_z,
            )

        for i in range(count):
            x = i * module
            add_box(
                f"Cabinet_{idx}_{i}_Body",
                (module - gap, depth, height),
                place(x + module / 2, depth / 2, height / 2),
                rotation=(0.0, 0.0, angle),
                material=materials["cabinet"],
            )
            add_box(
                f"Cabinet_{idx}_{i}_Door",
                (module - 2 * gap, 0.02, height - 2 * gap),
                place(x + module / 2, depth + 0.011, height / 2),
                rotation=(0.0, 0.0, angle),
                material=materials["cabinet_door"],
            )
        # Countertop spanning the run with a small front overhang.
        add_box(
            f"Cabinet_{idx}_Counter",
            (count * module, depth + 0.04, counter),
            place(count * module / 2, depth / 2, height + counter / 2),
            rotation=(0.0, 0.0, angle),
            material=materials["counter"],
        )


def build_glass(spec, materials):
    for i, panel in enumerate(spec.get("glass_partitions", [])):
        sx, sy = panel["start"]
        ex, ey = panel["end"]
        length = math.hypot(ex - sx, ey - sy)
        angle = math.atan2(ey - sy, ex - sx)
        height = panel.get("height", 2400) * MM
        thickness = panel.get("thickness", 20) * MM
        cx, cy = (sx + ex) / 2, (sy + ey) / 2
        add_box(
            f"Glass_{i}",
            (length, thickness, height),
            (cx, cy, height / 2),
            rotation=(0.0, 0.0, angle),
            material=materials["glass"],
        )
        # Slim top and bottom rails for readability in renders.
        for j, zz in enumerate((0.02, height - 0.02)):
            add_box(
                f"Glass_{i}_Rail_{j}",
                (length, thickness * 2.5, 0.04),
                (cx, cy, zz),
                rotation=(0.0, 0.0, angle),
                material=materials["metal"],
            )


def build_camera(spec):
    cam_spec = spec.get("camera") or {}
    path = cam_spec.get("path") or DEFAULT_SPEC["camera"]["path"]
    look_at = cam_spec.get("look_at", [0, 0, 1500])
    frame_end = int(cam_spec.get("frame_end", 240))
    fps = int(cam_spec.get("fps", 24))

    scene = bpy.context.scene
    scene.render.fps = fps
    scene.frame_start = 1
    scene.frame_end = frame_end

    target = bpy.data.objects.new("Camera_Target", None)
    target.location = tuple(v * MM for v in look_at)
    scene.collection.objects.link(target)

    cam_data = bpy.data.cameras.new("WalkthroughCamera")
    cam_data.lens = 24
    cam_data.clip_end = 1000.0
    cam = bpy.data.objects.new("WalkthroughCamera", cam_data)
    scene.collection.objects.link(cam)
    scene.camera = cam

    constraint = cam.constraints.new(type="TRACK_TO")
    constraint.target = target
    constraint.track_axis = "TRACK_NEGATIVE_Z"
    constraint.up_axis = "UP_Y"

    if len(path) == 1:
        cam.location = tuple(v * MM for v in path[0])
        return
    step = max(1, (frame_end - 1) // (len(path) - 1))
    for i, point in enumerate(path):
        frame = 1 + i * step
        cam.location = tuple(v * MM for v in point)
        cam.keyframe_insert("location", frame=frame)
    for fcurve in cam.animation_data.action.fcurves:
        for kp in fcurve.keyframe_points:
            kp.interpolation = "LINEAR"


def configure_render(args):
    scene = bpy.context.scene
    try:
        scene.render.engine = args.engine
    except TypeError:
        for fallback in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "CYCLES"):
            try:
                scene.render.engine = fallback
                break
            except TypeError:
                continue
    if scene.render.engine == "CYCLES":
        scene.cycles.device = "GPU" if args.gpu else "CPU"
        scene.cycles.samples = args.samples
    w, h = (int(v) for v in args.resolution.lower().split("x"))
    scene.render.resolution_x = w
    scene.render.resolution_y = h
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = str(Path(args.render_dir) / "frame_")


# --------------------------------------------------------------------------- #
# Optional integrations
# --------------------------------------------------------------------------- #
def load_walls_from_dxf(path):
    """Pull WALL* line/polyline segments from a DXF as wall dicts (mm)."""
    try:
        import ezdxf  # type: ignore
    except ImportError:
        LOG.warning("ezdxf not available in Blender Python; skipping --dxf")
        return []
    doc = ezdxf.readfile(path)
    walls = []
    for entity in doc.modelspace():
        if not entity.dxf.layer.upper().startswith("WALL"):
            continue
        if entity.dxftype() == "LINE":
            s, e = entity.dxf.start, entity.dxf.end
            walls.append({"start": [s.x, s.y], "end": [e.x, e.y],
                          "height": 2700, "thickness": 200})
        elif entity.dxftype() == "LWPOLYLINE":
            pts = list(entity.get_points("xy"))
            for a, b in zip(pts, pts[1:]):
                walls.append({"start": list(a), "end": list(b),
                              "height": 2700, "thickness": 200})
    LOG.info("loaded %d wall segments from %s", len(walls), path)
    return walls


def export_ifc(spec, walls_m, path):
    """Export parametric walls to IFC with IfcOpenShell (best effort)."""
    try:
        import ifcopenshell  # noqa: F401
        import ifcopenshell.api  # type: ignore
    except ImportError:
        LOG.warning("ifcopenshell not available; skipping IFC export")
        return False

    run = ifcopenshell.api.run
    model = run("project.create_file")
    project = run("root.create_entity", model, ifc_class="IfcProject",
                  name=spec.get("name", "MyArchitect"))
    run("unit.assign_unit", model, length={"is_metric": True, "raw": "METERS"})
    model3d = run("context.add_context", model, context_type="Model")
    body = run("context.add_context", model, context_type="Model",
               context_identifier="Body", target_view="MODEL_VIEW",
               parent=model3d)
    site = run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    building = run("root.create_entity", model, ifc_class="IfcBuilding",
                   name="Building")
    storey = run("root.create_entity", model, ifc_class="IfcBuildingStorey",
                 name="Level 0")
    run("aggregate.assign_object", model, relating_object=project,
        products=[site])
    run("aggregate.assign_object", model, relating_object=site,
        products=[building])
    run("aggregate.assign_object", model, relating_object=building,
        products=[storey])

    for i, wall in enumerate(walls_m):
        sx, sy = wall["start"]
        ex, ey = wall["end"]
        length = math.hypot(ex - sx, ey - sy)
        if length < 1e-6:
            continue
        element = run("root.create_entity", model, ifc_class="IfcWall",
                      name=f"Wall_{i:02d}")
        rep = run(
            "geometry.add_wall_representation", model, context=body,
            length=length, height=wall.get("height", 2700) * MM,
            thickness=wall.get("thickness", 150) * MM,
        )
        run("geometry.assign_representation", model, product=element,
            representation=rep)
        run("spatial.assign_container", model, relating_structure=storey,
            products=[element])
        element.ObjectPlacement = None
        placement = run(
            "geometry.edit_object_placement", model, product=element,
            matrix=[[1, 0, 0, (sx + ex) / 2 * MM],
                    [0, 1, 0, (sy + ey) / 2 * MM],
                    [0, 0, 1, wall.get("height", 2700) * MM / 2],
                    [0, 0, 0, 1]],
        )
        element.ObjectPlacement = placement
    model.write(path)
    LOG.info("wrote IFC %s", path)
    return True


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #
def parse_args(argv):
    parser = argparse.ArgumentParser(description="Build a parametric Blender scene.")
    parser.add_argument("--spec", type=Path, default=None)
    parser.add_argument("--out-blend", type=Path, default=Path("build/scene.blend"))
    parser.add_argument("--ifc", type=Path, default=None)
    parser.add_argument("--dxf", type=Path, default=None)
    parser.add_argument("--engine", default="CYCLES")
    parser.add_argument("--samples", type=int, default=128)
    parser.add_argument("--resolution", default="1920x1080")
    parser.add_argument("--gpu", action="store_true", default=True)
    parser.add_argument("--cpu", dest="gpu", action="store_false")
    parser.add_argument("--frame-end", type=int, default=None)
    parser.add_argument("--render", action="store_true")
    parser.add_argument("--render-dir", default="renders")
    parser.add_argument("--print-default-spec", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    else:
        argv = argv[1:]
    args = parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    LOG.setLevel(logging.DEBUG if args.verbose else logging.INFO)

    if args.print_default_spec:
        print(json.dumps(DEFAULT_SPEC, indent=2))
        return 0

    if bpy is None:
        raise SystemExit(
            "This script must run inside Blender: "
            "blender -b -P scripts/02_build_blender_scene.py -- ..."
        )

    spec = DEFAULT_SPEC
    if args.spec:
        spec = json.loads(Path(args.spec).read_text())
    walls = [dict(w) for w in spec.get("walls", [])]
    if args.dxf:
        walls.extend(load_walls_from_dxf(args.dxf))
    walls_m = [
        {"start": [w["start"][0] * MM, w["start"][1] * MM],
         "end": [w["end"][0] * MM, w["end"][1] * MM],
         "height": w.get("height", 2700),
         "thickness": w.get("thickness", 150)}
        for w in walls
    ]

    reset_scene()
    materials = {
        "floor": make_material("Floor", (0.42, 0.33, 0.25), roughness=0.35),
        "ceiling": make_material("Ceiling", (0.92, 0.92, 0.90), roughness=0.8),
        "trim": make_material("Trim", (0.96, 0.96, 0.95), roughness=0.4),
        "cabinet": make_material("Cabinet", (0.80, 0.78, 0.74), roughness=0.55),
        "cabinet_door": make_material("CabinetDoor", (0.30, 0.32, 0.34), roughness=0.4),
        "counter": make_material("Counter", (0.20, 0.21, 0.22), roughness=0.25),
        "glass": make_material("Glass", (0.75, 0.88, 0.93), roughness=0.02,
                               transmission=1.0, alpha=0.35),
        "metal": make_material("Metal", (0.25, 0.25, 0.27), roughness=0.25,
                               metallic=1.0),
    }
    bpy.data.materials.new("Wall") if "Wall" not in bpy.data.materials else None
    make_material("Wall", (0.86, 0.85, 0.83), roughness=0.85)

    build_floor(spec, walls_m, materials)
    build_walls(walls_m)
    build_cove_ceiling(spec, walls_m, materials)
    build_cabinets(spec, materials)
    build_glass(spec, materials)
    build_camera(spec)

    if args.frame_end:
        bpy.context.scene.frame_end = args.frame_end
    configure_render(args)

    # Lighting: a simple sun + world so renders are readable.
    sun_data = bpy.data.lights.new("Sun", type="SUN")
    sun_data.energy = 3.0
    sun = bpy.data.objects.new("Sun", sun_data)
    sun.rotation_euler = (math.radians(55), 0, math.radians(35))
    bpy.context.scene.collection.objects.link(sun)
    world = bpy.context.scene.world
    if world is None:
        world = bpy.data.worlds.new("World")
        bpy.context.scene.world = world
    world.color = (0.05, 0.05, 0.06)

    args.out_blend.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(args.out_blend.resolve()))
    LOG.info("saved %s", args.out_blend)

    if args.ifc:
        args.ifc.parent.mkdir(parents=True, exist_ok=True)
        try:
            export_ifc(spec, walls_m, str(args.ifc))
        except Exception as exc:  # optional dependency / API drift
            LOG.warning("IFC export failed: %s", exc)

    if args.render:
        Path(args.render_dir).mkdir(parents=True, exist_ok=True)
        bpy.ops.render.render(animation=True)
        LOG.info("rendered frames to %s", args.render_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
