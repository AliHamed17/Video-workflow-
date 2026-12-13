"""Runs INSIDE Blender:  blender -b --factory-startup -noaudio -P blender_job.py -- spec.json result.json

Builds one 3D-printable product from a parametric template (millimetres, base on z=0), checks it the way a
slicer would (watertight, outward normals, volume, fits the bed, flat base, wall and lettering sizes),
exports STL (binary, mm) and GLB (metres), and renders studio product shots plus a turntable with Cycles.

Standalone on purpose: only bpy / bmesh / mathutils and the standard library (Blender has its own Python).
Written for Blender 4.x; nothing here depends on APIs that changed between 4.0 and 4.2.
"""

import contextlib
import json
import math
import struct
import sys
import time
import traceback
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector

# ---- scene helpers ----------------------------------------------------------------------------


def reset():
    for obj in list(bpy.data.objects):          # the factory scene's cube, light and camera
        bpy.data.objects.remove(obj, do_unlink=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    return scene


def link(obj):
    bpy.context.scene.collection.objects.link(obj)
    return obj


def mesh_object(name, bm):
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    return link(bpy.data.objects.new(name, me))


def prism(name, outline, z0, z1):
    """A solid from a closed 2D outline [(x, y) ...] extruded from z0 to z1."""
    bm = bmesh.new()
    bottom = [bm.verts.new((x, y, z0)) for x, y in outline]
    top = [bm.verts.new((x, y, z1)) for x, y in outline]
    n = len(outline)
    bm.faces.new(list(reversed(bottom)))
    bm.faces.new(top)
    for i in range(n):
        j = (i + 1) % n
        bm.faces.new((bottom[i], bottom[j], top[j], top[i]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return mesh_object(name, bm)


def profile_prism(name, profile, x0, x1):
    """A solid from a closed profile [(y, z) ...] extruded along X from x0 to x1."""
    bm = bmesh.new()
    left = [bm.verts.new((x0, y, z)) for y, z in profile]
    right = [bm.verts.new((x1, y, z)) for y, z in profile]
    n = len(profile)
    bm.faces.new(list(reversed(left)))
    bm.faces.new(right)
    for i in range(n):
        j = (i + 1) % n
        bm.faces.new((left[i], left[j], right[j], right[i]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return mesh_object(name, bm)


def circle(cx, cy, r, segments=64, start=0.0):
    return [(cx + r * math.cos(start + 2 * math.pi * k / segments), cy + r * math.sin(start + 2 * math.pi * k / segments))
            for k in range(segments)]


def rounded_rect(w, h, r, cx=0.0, cy=0.0, seg=10):
    r = min(r, w / 2 - 0.01, h / 2 - 0.01)
    pts = []
    for (ox, oy), a0 in (((w / 2 - r, h / 2 - r), 0), ((-w / 2 + r, h / 2 - r), 90), ((-w / 2 + r, -h / 2 + r), 180),
                         ((w / 2 - r, -h / 2 + r), 270)):
        for k in range(seg + 1):
            a = math.radians(a0 + 90 * k / seg)
            pts.append((cx + ox + r * math.cos(a), cy + oy + r * math.sin(a)))
    return pts


def star(cx, cy, r_out, r_in, n=5):
    return [(cx + (r_out if k % 2 == 0 else r_in) * math.cos(math.pi / 2 + k * math.pi / n),
             cy + (r_out if k % 2 == 0 else r_in) * math.sin(math.pi / 2 + k * math.pi / n)) for k in range(2 * n)]


def faceted_star(name, cx, cy, r_out, r_in, z0, z1, apex, n=5):
    """A star with a ridge down each arm (ten sloped facets up to a centre point): unlike a flat star it
    catches the light from any side, so it reads in every photo. Walls from z0 to z1, the point at apex."""
    outline = star(cx, cy, r_out, r_in, n)
    bm = bmesh.new()
    bottom = [bm.verts.new((x, y, z0)) for x, y in outline]
    top = [bm.verts.new((x, y, z1)) for x, y in outline]
    peak = bm.verts.new((cx, cy, apex))
    bm.faces.new(list(reversed(bottom)))
    count = len(outline)
    for i in range(count):
        j = (i + 1) % count
        bm.faces.new((bottom[i], bottom[j], top[j], top[i]))
        bm.faces.new((top[i], top[j], peak))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return mesh_object(name, bm)


def ring_solid(name, r_out, r_in, z0, z1, segments=96):
    bm = bmesh.new()
    rings = []
    for r, z in ((r_out, z0), (r_out, z1), (r_in, z1), (r_in, z0)):
        rings.append([bm.verts.new((r * math.cos(2 * math.pi * k / segments), r * math.sin(2 * math.pi * k / segments), z))
                      for k in range(segments)])
    for a in range(4):
        b = (a + 1) % 4
        for k in range(segments):
            m = (k + 1) % segments
            bm.faces.new((rings[a][k], rings[a][m], rings[b][m], rings[b][k]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return mesh_object(name, bm)


def lathe(name, profile, segments=128):
    """A solid of revolution around Z from a closed profile [(r, z) ...] that starts and ends on the axis
    (r == 0): manifold by construction, so no booleans (and no coplanar-face trouble) are needed."""
    bm = bmesh.new()
    rings = []
    for r, z in profile:
        if r <= 1e-9:
            rings.append([bm.verts.new((0, 0, z))])
        else:
            rings.append([bm.verts.new((r * math.cos(2 * math.pi * k / segments), r * math.sin(2 * math.pi * k / segments), z))
                          for k in range(segments)])
    for a, b in zip(rings, rings[1:], strict=False):
        for k in range(segments):
            m = (k + 1) % segments
            if len(a) == 1:
                bm.faces.new((a[0], b[m], b[k]))
            elif len(b) == 1:
                bm.faces.new((a[k], a[m], b[0]))
            else:
                bm.faces.new((a[k], a[m], b[m], b[k]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return mesh_object(name, bm)


def boolean(target, other, op):
    mod = target.modifiers.new("bool", "BOOLEAN")
    mod.operation = op
    mod.solver = "EXACT"
    mod.object = other
    for flag in ("use_self", "use_hole_tolerant"):     # fonts overlap contours; tolerate it
        if hasattr(mod, flag):
            setattr(mod, flag, True)
    apply_modifiers(target)
    bpy.data.objects.remove(other, do_unlink=True)
    weld(target)
    return target


def weld(obj, dist=1e-4):
    """The exact solver can leave twin vertices a hair apart (0.0 vs -0.0) where faces met edge-on: weld them
    and drop the zero-area slivers, or a slicer sees open edges."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=dist)
    bmesh.ops.dissolve_degenerate(bm, edges=bm.edges, dist=dist)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def apply_modifiers(obj):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    mesh = bpy.data.meshes.new_from_object(evaluated)
    old = obj.data
    obj.modifiers.clear()
    obj.data = mesh
    bpy.data.meshes.remove(old)


def text_solid(body, font_path, depth):
    """Extruded lettering as a mesh object, 1 unit tall per em, centred on the origin, z from 0 to depth."""
    curve = bpy.data.curves.new("lettering", type="FONT")
    curve.body = body
    if font_path:
        with contextlib.suppress(Exception):     # a bad font file falls back to Blender's own
            curve.font = bpy.data.fonts.load(font_path, check_existing=True)
    curve.size = 1.0
    curve.extrude = depth / 2
    curve.align_x = "CENTER"
    curve.align_y = "CENTER"
    curve.resolution_u = 5
    holder = link(bpy.data.objects.new("lettering_curve", curve))
    depsgraph = bpy.context.evaluated_depsgraph_get()
    mesh = bpy.data.meshes.new_from_object(holder.evaluated_get(depsgraph))
    bpy.data.objects.remove(holder, do_unlink=True)
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    xs, ys = [v.co.x for v in bm.verts], [v.co.y for v in bm.verts]
    shift = Vector((-(min(xs) + max(xs)) / 2, -(min(ys) + max(ys)) / 2, depth / 2))
    bmesh.ops.translate(bm, vec=shift, verts=bm.verts)
    bm.to_mesh(mesh)
    bm.free()
    return link(bpy.data.objects.new("lettering", mesh))


def fit_text(obj, max_w, max_h):
    """Scale lettering (in X/Y only) to fit max_w x max_h; returns the letter height in mm."""
    w, h = obj.dimensions.x, obj.dimensions.y
    k = min(max_w / max(w, 1e-6), max_h / max(h, 1e-6))
    obj.scale = (k, k, 1.0)
    bpy.context.view_layer.update()
    apply_transform(obj)
    return obj.dimensions.y


def apply_transform(obj):
    obj.data.transform(obj.matrix_world)
    obj.matrix_world.identity()
    bpy.context.view_layer.update()


def place(obj, location=(0, 0, 0), rotation=(0, 0, 0)):
    obj.location = location
    obj.rotation_euler = rotation
    bpy.context.view_layer.update()
    apply_transform(obj)
    return obj


# ---- templates (all sizes in mm) ----------------------------------------------------------------

RAISE = 1.2       # raised lettering height
SINK = 0.25       # how far lettering sinks into the body so they fuse


def t_keychain(spec):
    length = max(35.0, min(float(spec["size_mm"]), 90.0))
    height, thick = length * 0.36, 3.2
    body = prism("keychain", rounded_rect(length, height, height * 0.32), 0, thick)
    hole_x = -length / 2 + height * 0.36
    boolean(body, prism("hole", circle(hole_x, 0, 2.6, 48), -1, thick + 1), "DIFFERENCE")
    info = {"wall_mm": round(height * 0.36 - 2.6, 2), "text_mm": 0, "solid_share": 0.85}
    if spec["text"]:
        txt = text_solid(spec["text"], spec["font"], RAISE + SINK)
        left = hole_x + 2.6 + 2.2
        right = length / 2 - 2.6
        info["text_mm"] = fit_text(txt, right - left, height * 0.56)
        place(txt, ((left + right) / 2, 0, thick - SINK))
        boolean(body, txt, "UNION")
    return body, info, {"elevation": 56, "azimuth": -8}


def t_ornament(spec):
    dia = max(50.0, min(float(spec["size_mm"]), 110.0))
    r, thick = dia / 2, 3.0
    # disc + raised rim in one piece (a lathe), then the hanging tab with its hole, then a raised star
    body = lathe("ornament", [(0, 0), (r, 0), (r, thick + 1.4), (r - 2.4, thick + 1.4), (r - 2.4, thick), (0, thick)])
    boolean(body, prism("tab", circle(0, r + 1.5, 5.5, 48), 0, thick + 1.4), "UNION")
    boolean(body, prism("hole", circle(0, r + 2.4, 2.1, 40), -1, thick + 3), "DIFFERENCE")
    boolean(body, faceted_star("star", 0, r * 0.5, r * 0.19, r * 0.085, thick - SINK, thick + 0.5, thick + 2.2), "UNION")
    info = {"wall_mm": 2.4, "text_mm": 0, "solid_share": 0.8}
    if spec["text"]:
        txt = text_solid(spec["text"], spec["font"], RAISE + SINK)
        info["text_mm"] = fit_text(txt, dia * 0.7, dia * 0.24)
        place(txt, (0, -r * 0.12, thick - SINK))
        boolean(body, txt, "UNION")
    return body, info, {"elevation": 58, "azimuth": -6}


def t_desk_sign(spec):
    length = max(80.0, min(float(spec["size_mm"]), 220.0))
    rise, angle = max(28.0, min(length * 0.26, 55.0)), math.radians(65)
    run = rise / math.tan(angle)
    depth = run + max(18.0, rise * 0.5)
    profile = [(0, 0), (depth, 0), (depth, 5), (run + 4, rise), (run, rise)]
    body = profile_prism("desk_sign", profile, -length / 2, length / 2)
    info = {"wall_mm": 4.0, "text_mm": 0, "solid_share": None}
    if spec["text"]:
        face = rise / math.sin(angle)
        txt = text_solid(spec["text"], spec["font"], RAISE + SINK)
        info["text_mm"] = fit_text(txt, length * 0.86, face * 0.6)
        normal = Vector((0, -math.sin(angle), math.cos(angle)))
        centre = Vector((0, run / 2, rise / 2)) - normal * SINK
        place(txt, tuple(centre), (angle, 0, 0))
        boolean(body, txt, "UNION")
    return body, info, {"elevation": 22, "azimuth": -22}


def _inset_triangle(a, b, c, d):
    """Triangle a-b-c shrunk by distance d (towards its incentre)."""
    la, lb, lc = (Vector(b) - Vector(c)).length, (Vector(a) - Vector(c)).length, (Vector(a) - Vector(b)).length
    p = la + lb + lc
    inc = (Vector(a) * la + Vector(b) * lb + Vector(c) * lc) / p
    s = p / 2
    area = math.sqrt(max(s * (s - la) * (s - lb) * (s - lc), 1e-9))
    r = area / s
    k = max(r - d, 0.1) / r
    return [tuple(inc + (Vector(v) - inc) * k) for v in (a, b, c)]


def t_phone_stand(spec):
    width = max(50.0, min(float(spec["size_mm"]), 120.0))
    base, lip, slot, slab, top_z, back = 5.0, 16.0, 13.0, 5.5, 90.0, 82.0
    angle = math.radians(65)
    foot = (5 + slot, base)
    tangent = Vector((math.cos(angle), math.sin(angle)))
    f_top = Vector(foot) + tangent * ((top_z - base) / math.sin(angle))
    b_top = f_top + Vector((math.sin(angle), -math.cos(angle))) * slab
    profile = [(0, 0), (back, 0), (back, base), tuple(b_top), tuple(f_top), foot, (5, base), (5, lip), (0, lip)]
    body = profile_prism("phone_stand", profile, -width / 2, width / 2)
    # a window through the side keeps it light: the triangle behind the backrest, inset by the wall
    back_foot = Vector((foot[0], base)) + Vector((slab / math.sin(angle), 0))
    tri = _inset_triangle(tuple(back_foot), (back, base), tuple(b_top), 5.5)
    tri = [(round(y, 3), round(z, 3)) for y, z in tri]
    boolean(body, profile_prism("window", tri, -width, width), "DIFFERENCE")
    info = {"wall_mm": 5.0, "text_mm": 0, "solid_share": None}
    if spec["text"]:
        txt = text_solid(spec["text"], spec["font"], 1.0 + SINK)
        info["text_mm"] = fit_text(txt, width * 0.8, lip * 0.5)
        place(txt, (0, SINK, lip * 0.5), (math.radians(90), 0, 0))
        boolean(body, txt, "UNION")
    return body, info, {"elevation": 16, "azimuth": -38}


def t_twist_vase(spec):
    height = max(60.0, min(float(spec["size_mm"]), 240.0))
    r0, wall, floor = height * 0.3, 2.0, 2.4
    lobes, twist, rings, segs = 7, math.radians(110), 120, 168

    def radius(t, theta):
        bulge = 0.78 + 0.3 * math.sin(math.pi * (0.12 + 0.86 * t)) + 0.12 * t ** 4
        return r0 * bulge * (1 + 0.085 * math.cos(lobes * theta))

    bm = bmesh.new()
    outer, inner = [], []
    for i in range(rings + 1):
        t = i / rings
        z = height * t
        zi = floor + (height - floor) * t
        ti = zi / height
        o_ring, i_ring = [], []
        for k in range(segs):
            th = 2 * math.pi * k / segs
            ro = radius(t, th)
            o_ring.append(bm.verts.new((ro * math.cos(th + twist * t), ro * math.sin(th + twist * t), z)))
            ri = radius(ti, th) - wall
            i_ring.append(bm.verts.new((ri * math.cos(th + twist * ti), ri * math.sin(th + twist * ti), zi)))
        outer.append(o_ring)
        inner.append(i_ring)
    for i in range(rings):
        for k in range(segs):
            m = (k + 1) % segs
            bm.faces.new((outer[i][k], outer[i][m], outer[i + 1][m], outer[i + 1][k]))
            bm.faces.new((inner[i][k], inner[i + 1][k], inner[i + 1][m], inner[i][m]))
    for k in range(segs):                                  # the rim joins the walls at the top
        m = (k + 1) % segs
        bm.faces.new((outer[rings][k], outer[rings][m], inner[rings][m], inner[rings][k]))
    bm.faces.new(list(reversed(outer[0])))                 # outside of the bottom
    bm.faces.new(inner[0])                                 # the floor inside
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    body = mesh_object("twist_vase", bm)
    for poly in body.data.polygons:                        # smooth sides, crisp rim and floor
        poly.use_smooth = abs(poly.normal.z) < 0.9
    return body, {"wall_mm": wall, "text_mm": 0, "solid_share": 0.95, "smooth": True}, \
        {"elevation": 14, "azimuth": -30}


TEMPLATES = {"keychain": t_keychain, "ornament": t_ornament, "desk_sign": t_desk_sign,
             "phone_stand": t_phone_stand, "twist_vase": t_twist_vase}


# ---- checks + exports --------------------------------------------------------------------------

def analyse(obj, spec, info):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.triangulate(bm, faces=bm.faces)
    bm.normal_update()
    non_manifold = sum(1 for e in bm.edges if not e.is_manifold)
    volume = bm.calc_volume(signed=True)
    zs = [v.co.z for v in bm.verts]
    min_z = min(zs)
    base_area = sum(f.calc_area() for f in bm.faces
                    if f.normal.z < -0.99 and all(abs(v.co.z - min_z) < 0.05 for v in f.verts))
    tris = len(bm.faces)
    bm.free()
    dims = [round(d, 2) for d in obj.dimensions]
    bed = sorted(float(b) for b in spec["bed_mm"])
    fits = all(d <= b for d, b in zip(sorted(dims), bed, strict=True))
    footprint = dims[0] * dims[1]
    checks = [
        {"name": "watertight", "ok": non_manifold == 0,
         "detail": "closed, manifold mesh" if non_manifold == 0 else f"{non_manifold} open / non-manifold edges"},
        {"name": "normals", "ok": volume > 0, "detail": "outward-facing surfaces" if volume > 0 else "inside-out mesh"},
        {"name": "fits_bed", "ok": fits, "detail": f"{dims[0]} x {dims[1]} x {dims[2]} mm in a "
                                                   f"{' x '.join(f'{b:g}' for b in spec['bed_mm'])} mm bed"},
        {"name": "flat_base", "ok": base_area >= min(80.0, footprint * 0.1),
         "detail": f"{base_area:.0f} mm² flat on the bed (no supports needed)"},
        {"name": "wall_thickness", "ok": info["wall_mm"] >= float(spec["min_wall_mm"]),
         "detail": f"thinnest designed wall {info['wall_mm']} mm (min {spec['min_wall_mm']} mm)"},
    ]
    if spec["text"]:
        checks.append({"name": "lettering", "ok": info["text_mm"] >= 4.5,
                       "detail": f"letters {info['text_mm']:.1f} mm tall, raised {RAISE} mm (≥ 4.5 mm reads well)"})
    return {"checks": checks, "dims_mm": dims, "volume_cm3": round(abs(volume) / 1000, 3), "triangles": tris,
            "base_area_mm2": round(base_area, 1), "solid_share": info.get("solid_share"),
            "text_mm": round(info["text_mm"], 2)}


def write_stl(obj, path):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    mesh = obj.evaluated_get(depsgraph).to_mesh()
    mesh.calc_loop_triangles()
    tris = mesh.loop_triangles
    with open(path, "wb") as fh:
        fh.write(b"video-workflow shop - binary STL - millimetres".ljust(80, b" "))
        fh.write(struct.pack("<I", len(tris)))
        for tri in tris:
            fh.write(struct.pack("<3f", *tri.normal))
            for idx in tri.vertices:
                fh.write(struct.pack("<3f", *mesh.vertices[idx].co))
            fh.write(b"\0\0")
    obj.evaluated_get(depsgraph).to_mesh_clear()


def write_glb(obj, path, filament):
    """A minimal binary glTF 2.0 file (one mesh, one PBR material), written by hand. Blender's own exporter
    needs numpy, which distro builds of Blender often lack, and when it fails half-way it leaves the scene
    unrenderable. glTF is Y-up and in metres; the model is Z-up in millimetres."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    mesh.calc_loop_triangles()
    pos, nrm = bytearray(), bytearray()
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    count = 0
    for tri in mesh.loop_triangles:
        smooth = mesh.polygons[tri.polygon_index].use_smooth
        for idx in tri.vertices:
            v = mesh.vertices[idx]
            p = (v.co.x * 0.001, v.co.z * 0.001, -v.co.y * 0.001)
            n = (v.normal if smooth else tri.normal).normalized()
            pos += struct.pack("<3f", *p)
            nrm += struct.pack("<3f", n.x, n.z, -n.y)
            lo = [min(a, b) for a, b in zip(lo, p, strict=True)]
            hi = [max(a, b) for a, b in zip(hi, p, strict=True)]
            count += 1
    evaluated.to_mesh_clear()
    blob = bytes(pos + nrm)
    doc = {
        "asset": {"version": "2.0", "generator": "video-workflow shop"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, "name": obj.name}],
        "meshes": [{"name": obj.name, "primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1},
                                                      "material": 0, "mode": 4}]}],
        "materials": [{"name": filament["name"], "doubleSided": False, "pbrMetallicRoughness": {
            "baseColorFactor": list(hex_linear(filament["hex"])),
            "metallicFactor": float(filament["metallic"]), "roughnessFactor": float(filament["roughness"])}}],
        "buffers": [{"byteLength": len(blob)}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(pos), "target": 34962},
                        {"buffer": 0, "byteOffset": len(pos), "byteLength": len(nrm), "target": 34962}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": count, "type": "VEC3", "min": lo, "max": hi},
                      {"bufferView": 1, "componentType": 5126, "count": count, "type": "VEC3"}],
    }
    text = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    text += b" " * (-len(text) % 4)
    blob += b"\0" * (-len(blob) % 4)
    total = 12 + 8 + len(text) + 8 + len(blob)
    with open(path, "wb") as fh:
        fh.write(struct.pack("<4sII", b"glTF", 2, total))
        fh.write(struct.pack("<II", len(text), 0x4E4F534A) + text)
        fh.write(struct.pack("<II", len(blob), 0x004E4942) + blob)


# ---- studio renders ----------------------------------------------------------------------------

def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_linear(hex_color):
    h = hex_color.lstrip("#")
    return tuple(srgb_to_linear(int(h[i:i + 2], 16) / 255) for i in (0, 2, 4)) + (1.0,)


def material(spec, max_mm):
    mat = bpy.data.materials.new("filament")
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    bsdf = nodes.get("Principled BSDF")
    fil = spec["filament"]
    bsdf.inputs["Base Color"].default_value = hex_linear(fil["hex"])
    bsdf.inputs["Roughness"].default_value = fil["roughness"]
    bsdf.inputs["Metallic"].default_value = fil["metallic"]
    if fil.get("marble"):
        # "marble" filament prints as an off-white with fine dark speckles (about a millimetre), not veins
        noise = nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 150.0
        noise.inputs["Detail"].default_value = 2.0
        ramp = nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[1].position = 0.61, 0.65
        ramp.color_ramp.elements[0].color = hex_linear("#ece9e3")
        ramp.color_ramp.elements[1].color = hex_linear("#45423e")
        links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
        links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    # Printed layer lines: a faint bump of bands every layer (skipped when they'd be finer than ~3 px).
    bands_per_unit = max_mm / float(spec.get("layer_mm", 0.2))
    if bands_per_unit <= 0.2 * spec["render_px"]:
        coord = nodes.new("ShaderNodeTexCoord")
        wave = nodes.new("ShaderNodeTexWave")
        wave.bands_direction = "Z"
        wave.inputs["Scale"].default_value = bands_per_unit / 3.183
        bump = nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 0.12
        bump.inputs["Distance"].default_value = 0.002
        links.new(coord.outputs["Object"], wave.inputs["Vector"])
        links.new(wave.outputs["Color"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def studio(spec, product, view):
    scene = bpy.context.scene
    max_mm = max(product.dimensions)
    k = 1.0 / max_mm
    product.scale = (k, k, k)
    bpy.context.view_layer.update()
    apply_transform(product)
    min_z = min((product.matrix_world @ v.co).z for v in product.data.vertices)
    xs = [v.co.x for v in product.data.vertices]
    ys = [v.co.y for v in product.data.vertices]
    product.location = (-(min(xs) + max(xs)) / 2, -(min(ys) + max(ys)) / 2, -min_z)
    bpy.context.view_layer.update()
    apply_transform(product)
    product.data.materials.append(material(spec, max_mm))
    # backdrop: a seamless studio sweep
    lum = sum(c for c in hex_linear(spec["filament"]["hex"])[:3]) / 3
    sweep_color = "#c3c8cf" if lum > 0.45 else "#ebe7e1"
    prof = [(-6.0, 0.0), (1.6, 0.0)] + [(1.6 + 1.6 * math.sin(math.radians(a)), 1.6 - 1.6 * math.cos(math.radians(a)))
                                         for a in range(10, 91, 10)] + [(3.2, 9.0)]
    bm = bmesh.new()
    left = [bm.verts.new((-9, y, z)) for y, z in prof]
    right = [bm.verts.new((9, y, z)) for y, z in prof]
    for i in range(len(prof) - 1):
        bm.faces.new((left[i], right[i], right[i + 1], left[i + 1]))
    sweep = mesh_object("sweep", bm)
    for poly in sweep.data.polygons:
        poly.use_smooth = True
    sweep_mat = bpy.data.materials.new("sweep")
    sweep_mat.use_nodes = True
    sb = sweep_mat.node_tree.nodes.get("Principled BSDF")
    sb.inputs["Base Color"].default_value = hex_linear(sweep_color)
    sb.inputs["Roughness"].default_value = 0.9
    sweep.data.materials.append(sweep_mat)
    # lights, placed by azimuth / elevation around the product (the cameras sit at the front, -Y):
    # a fairly hard key raking in from the back-left, so raised lettering and edges cast shadows the
    # camera can see; a big soft fill from the front-right that opens the faces towards the camera;
    # a rim from behind that outlines the silhouette against the backdrop
    for name, az, el, dist, size, power in (("key", -110, 32, 4.2, 1.2, 420), ("fill", 40, 22, 4.4, 3.4, 170),
                                            ("rim", 155, 38, 4.0, 1.6, 230)):
        light = bpy.data.lights.new(name, "AREA")
        light.size, light.energy = size, power
        obj = link(bpy.data.objects.new(name, light))
        a, e = math.radians(az), math.radians(el)
        loc = (dist * math.sin(a) * math.cos(e), -dist * math.cos(a) * math.cos(e), dist * math.sin(e))
        obj.location = loc
        direction = Vector((0, 0, 0.25)) - Vector(loc)
        obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    world = bpy.data.worlds.new("world")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Color"].default_value = hex_linear("#dfe3e8")
    world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.16
    scene.world = world
    # camera aimed at the product's centre
    target = link(bpy.data.objects.new("target", None))
    target.location = (0, 0, product.dimensions.z / 2)
    cam_data = bpy.data.cameras.new("camera")
    cam_data.lens = 70
    cam = link(bpy.data.objects.new("camera", cam_data))
    track = cam.constraints.new("TRACK_TO")
    track.target, track.track_axis, track.up_axis = target, "TRACK_NEGATIVE_Z", "UP_Y"
    scene.camera = cam
    radius = 0.5 * product.dimensions.length
    distance = radius / math.sin(math.atan(18 / 70)) * 1.12
    cycles(scene, spec)
    return cam, target, distance


def aim(cam, target, distance, azimuth, elevation):
    az, el = math.radians(azimuth), math.radians(elevation)
    cam.location = (target.location.x + distance * math.sin(az) * math.cos(el),
                    target.location.y - distance * math.cos(az) * math.cos(el),
                    target.location.z + distance * math.sin(el))
    bpy.context.view_layer.update()


def cycles(scene, spec):
    """Product-shot settings tuned for a CPU: an opaque object on a backdrop needs few bounces, and adaptive
    sampling stops early on the smooth backdrop."""
    c = scene.cycles
    scene.render.engine = "CYCLES"
    c.device = "CPU"
    c.use_adaptive_sampling = True
    c.adaptive_threshold = 0.035
    c.max_bounces = 4
    c.diffuse_bounces, c.glossy_bounces = 2, 2
    c.transmission_bounces = c.volume_bounces = 0
    c.transparent_max_bounces = 2
    c.caustics_reflective = c.caustics_refractive = False
    c.sample_clamp_indirect = 1.5
    c.blur_glossy = 1.0                              # tames glossy noise on silk / metal filaments
    c.use_denoising = bool(getattr(bpy.app.build_options, "openimagedenoise", False))
    scene.render.use_persistent_data = True          # the turntable re-renders one scene many times
    scene.render.resolution_x = scene.render.resolution_y = int(spec["render_px"])
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    try:
        scene.view_settings.view_transform = "AgX"
    except TypeError:
        scene.view_settings.view_transform = "Filmic"
    for look in ("AgX - Medium High Contrast", "Medium High Contrast"):   # 4.0-4.1 / 4.2+ names
        try:
            scene.view_settings.look = look
            break
        except TypeError:
            continue
    scene.view_settings.exposure = -0.2


def render_to(scene, path, samples, px):
    scene.cycles.samples = int(samples)
    scene.render.resolution_x = scene.render.resolution_y = int(px)
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)


# ---- main --------------------------------------------------------------------------------------

def main():
    argv = sys.argv[sys.argv.index("--") + 1:]
    spec_path, result_path = Path(argv[0]), Path(argv[1])
    spec = json.loads(spec_path.read_text("utf-8"))
    out = Path(spec["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    result = {"ok": False, "blender": bpy.app.version_string, "files": {}, "timings": {}}
    try:
        scene = reset()
        template = TEMPLATES.get(spec["template"], t_keychain)
        body, info, view = template(spec)
        if not info.get("smooth"):
            for poly in body.data.polygons:
                poly.use_smooth = False
        result.update(analyse(body, spec, info))
        result["view"] = view
        write_stl(body, out / "model.stl")
        result["files"]["stl"] = str(out / "model.stl")
        try:
            write_glb(body, out / "model.glb", spec["filament"])
            result["files"]["glb"] = str(out / "model.glb")
        except Exception as exc:  # noqa: BLE001 — the GLB is a bonus; the STL is what prints
            result["glb_error"] = str(exc)[:300]
        result["timings"]["model_s"] = round(time.time() - started, 2)
        if spec.get("render", True):
            cam, target, distance = studio(spec, body, view)
            # hero; a lower three-quarter view; a closer detail from the other side (lettering stays readable)
            shots = [("hero", view["azimuth"], view["elevation"], 1.0),
                     ("angle2", view["azimuth"] + 36, max(view["elevation"] - 22, 14), 1.0),
                     ("angle3", view["azimuth"] - 26, min(view["elevation"] + 10, 80), 0.74)]
            t0 = time.time()
            for name, az, el, zoom in shots[: int(spec.get("stills", 3))]:
                aim(cam, target, distance * zoom, az, el)
                render_to(scene, out / f"{name}.png", spec["samples"], spec["render_px"])
                result["files"][name] = str(out / f"{name}.png")
            result["timings"]["stills_s"] = round(time.time() - t0, 2)
            frames = int(spec.get("turntable_frames", 0))
            if frames:
                t0 = time.time()
                spin = out / "turntable"
                spin.mkdir(exist_ok=True)
                aim(cam, target, distance * 1.04, view["azimuth"], view["elevation"])
                for f in range(frames):
                    body.rotation_euler = (0, 0, 2 * math.pi * f / frames)
                    bpy.context.view_layer.update()
                    render_to(scene, spin / f"{f + 1:04d}.png", spec["turntable_samples"], spec["turntable_px"])
                result["files"]["turntable"] = str(spin)
                result["timings"]["turntable_s"] = round(time.time() - t0, 2)
        result["ok"] = True
    except Exception as exc:  # noqa: BLE001 — report every failure to the caller as JSON
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["trace"] = traceback.format_exc()[-2000:]
    result["timings"]["total_s"] = round(time.time() - started, 2)
    result_path.write_text(json.dumps(result, indent=1), "utf-8")


if __name__ == "__main__":
    main()
