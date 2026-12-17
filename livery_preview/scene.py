"""Build indexed, read-only render inputs. No save bytes or filesystem paths reach the GPU."""
from __future__ import annotations

import json
import math
import struct
from array import array
from collections import defaultdict
from itertools import chain

from livery_vinyls import LiveryPayload
from .artwork import artwork, read_placements
from .assets import MIB, Package, Reader, bundle, car_description, find_car, ordinal
from .models import CALIPER_PAINT, IDENTITY, car_parts, meshes, multiply, skeleton
from .wheels import stock_wheels, wheel_corner

BODY = 0xF7DBE8A7C839A675
GLASS = 0x9582FD1BA2FFF9A4
CALIPER = 0xA5495E0A43DF55B9
WHEEL_SLOTS = ("rim", "rim2", "inner_rim", "hub", "lug")
FRONT = (0xB8925E450764DE78, 0x15EDB6869EFC7F22, 0x2407D33BE191E83D, 0x564DF80BF320D318, 0x818BB1EF6C704F11)
REAR = (0x6613B1E8FA7AE743, 0x3A3CBDA8CF17E711, 0xC338EA21477FD950, 0x0F1580E714EA9063, 0x874E9585EAB6EF64)


class Packet:
    """Versioned UTF-8 JSON header with aligned ranges into one typed-array payload."""
    def __init__(self):
        self.data = bytearray()

    def add(self, value):
        start = len(self.data)
        self.data.extend(memoryview(value).cast("B"))
        size = len(self.data) - start
        if len(self.data) > 128 * MIB:
            raise ValueError("预览资源过大，请降低模型精度。")
        self.data.extend(bytes(-size % 4))
        return [start, size]

    def finish(self, header):
        meta = json.dumps(dict(version=1, **header), separators=(",", ":"), allow_nan=False).encode()
        meta += b" " * (-len(meta) % 4)
        return struct.pack("<I", len(meta)) + meta + self.data


def manufacturer_colors(data):
    """Default palette entries are linear RGB triples."""
    def rgb():
        values = r.get("3f")
        return [round(255 * max(0, min(1, v)) ** (1 / 2.2)) for v in values]

    colors = []
    for tag, version, _, block in bundle(data):
        if tag != b"MNCL" or version[0] != 2:
            continue
        r = Reader(block)
        for _ in r.count("B"):
            primary = None
            for i in r.count("B"):
                for _ in r.count(limit=256):
                    r.string("B")
                base = rgb()
                r.string("B")
                if not i:
                    primary = base
            if r.number("B"):
                primary = rgb()
            secondary = rgb() if r.number("B") else None
            if r.number("B"):
                rgb()
            colors.append((primary, secondary))
    return colors


def select_parts(kits, chosen):
    # A body conversion changes which bumpers, wings etc. fit.
    selected, options = {}, {}
    for kind in sorted(kits, key=lambda k: k != 2):
        choices = kits[kind]
        if 2 in selected and kind != 2:
            choices = [c for c in choices if c["parent"] in (-1, selected[2])]
        if not choices:
            continue
        choices = sorted(choices, key=lambda c: (not c["stock"], not c["factory"], c["level"], c["key"]))
        ids = [c["key"] for c in choices]
        request = chosen.get(str(kind))
        selected[kind] = request if request in ids else ids[0]
        if len(ids) > 1:
            options[kind] = choices
    return selected, options


def material(part, mesh, paints, palette, wheel):
    name = mesh.material.split("|")[0]
    key = part.bindings.get(mesh.material, part.bindings.get(name, 0))
    if name.startswith(("livery", "stripes", "manufacturer_livery")) or "blur" in name:
        return None
    if wheel:
        if name == "black":
            return None
        if name in WHEEL_SLOTS:
            hashes = FRONT if part.bone.endswith("f") else REAR
            key = hashes[WHEEL_SLOTS.index(name)]
        kind = "rim"
    elif name in CALIPER_PAINT or key == CALIPER:
        # An unbound factory slot can coexist with an unrelated generic paint record.
        paint = paints.get(key or CALIPER)
        if mesh.caliper_rgb is not None and (not key or not paint or paint[0] is None):
            return "metal", mesh.caliper_rgb, None, 1
        key = key or CALIPER
        kind = "metal"
    elif key == GLASS or name.startswith(("gls_window", "gls_wind", "gls_rearglass")):
        if "int_" in part.path.rsplit("/", 1)[-1] or "_interior" in name:
            return None
        kind = "glass"
    elif "carpaint" in name or name.startswith(("car_paint", "carbonfiber")) or key == BODY:
        kind = "paint"
        if not key and "secondary" not in name:
            key = BODY
    elif name.startswith(("gls_", "glass_")):
        kind = "lensRed" if "colored" in name and "secondarylights" in part.path else "lens"
    elif "light" in name or "bulb" in name:
        kind = "red" if "secondarylights" in part.path and "reverse" not in name else "lamp"
    elif "chrome" in name or "mirror" in name or "emblem" in name:
        kind = "chrome"
    elif "brake" in part.path or name.startswith(("metal", "alum", "steel")):
        kind = "metal"
    elif "rubber" in name or "grill" in name or "backfacing" in name:
        kind = "rubber"
    else:
        kind = "trim"
    main, tint, manufacturer, finish = paints.get(key, (None, None, -1, 0))
    if main is None and 0 <= manufacturer < len(palette) and kind == "paint":
        main, tint = palette[manufacturer]
    if kind == "paint" and main is None and ("secondary" in name or "carbon" in name):
        main = [32, 34, 38]
    return kind, main, tint, finish


def tire(width, rim, radius):
    # Round over the shoulder and form the inner bead. X runs across the axle.
    profile = [(.44, rim * .97), (.48, rim * 1.05), (.5, (radius + rim) * .5),
               (.49, radius * .94), (.465, radius * .985), (.41, radius)]
    profile += [(-x, y) for x, y in reversed(profile)]
    vertices, indices = [], []
    for j, (x, y) in enumerate(profile):
        lo = profile[max(0, j - 1)]
        hi = profile[min(j + 1, len(profile) - 1)]
        nx, nr = hi[1] - lo[1], (lo[0] - hi[0]) * width
        for k in range(80):
            angle = k * math.tau / 80
            c, s = math.cos(angle), math.sin(angle)
            vertices.append((x * width, y * c, y * s, nx, nr * c, nr * s, x, k / 80))
            if j:
                a, b = j * 80 + k, j * 80 + (k + 1) % 80
                indices.extend((a - 80, a, b, b, b - 80, a - 80))
    return vertices, indices


def estimate_wheel(instance, front, arch):
    x, y, z = instance[12:15]
    # Only used if the model or wheel position is absent from the stock catalogue.
    clearance = min((math.hypot(py - y, pz - z) for px, py, pz in arch
                     if abs(px) > abs(x) * .86 and py > y + .18 and abs(pz - z) < .17), default=.375)
    radius = min(.62, max(.26, clearance * .92))
    width = radius * (.67 if front else .74)
    rim = min(radius * .77, max(.17, radius * .71))
    return width, rim, radius


def align_brakes(centers, brakes, faces):
    # Seat the outer face of the disc on the wheel mounting plane. Move the
    # caliper by the same amount, preserving its offset relative to the disc.
    for corner, (x, original_x, dy) in centers.items():
        dx = x - faces.get(corner, original_x)
        for draw in brakes.get(corner, ()):
            matrix = list(draw["model"])
            matrix[12] += dx
            matrix[13] += dy
            draw["model"] = matrix


def geometry(package, paints, lod, chosen, packet, cancel):
    code, rig, parts, kits = car_parts(car_description(package))
    selected, options = select_parts(kits, chosen)
    wheels = stock_wheels(code)
    centers, brakes, faces = {}, defaultdict(list), {}
    fitted = set()
    estimated = False
    vertices, indices = array("f"), array("I")
    draws, missing, arch = [], set(), []
    seen = set()
    warnings = []
    try:
        colors = manufacturer_colors(package.read("ManufacturerColors.bin", MIB))
    except (FileNotFoundError, ValueError):
        colors = []
    prefix = "game:/media/cars/" + code + "/"
    bones = {}
    if rig.startswith(prefix):
        try:
            for tag, _, _, block in bundle(package.read(rig[len(prefix):])):
                if tag == b"Skel":
                    bones = dict(skeleton(block))
        except FileNotFoundError:
            warnings.append("缺少车辆骨架。")

    def append(points, elements, matrix, surface):
        if len(vertices) > 16_000_000 or len(indices) > 9_000_000:
            raise ValueError("模型过大，请降低模型精度。")
        offset = len(vertices) // 8
        draws.append(dict(first=len(indices), count=len(elements), model=matrix, material=surface))
        indices.extend(offset + i for i in elements)
        vertices.extend(chain.from_iterable(points))

    # The fallback needs the body envelope before fitting the normalized rims.
    active = [p for p in parts if not p.options or selected.get(p.kind) in p.options]
    need_arch = not wheels or any("/wheels/" in p.path and not wheel_corner(p.bone) for p in active)
    for part in sorted(active, key=lambda p: "/wheels/" in p.path):
        cancel()
        name = part.path.removeprefix(prefix)
        identity = (name, part.bone, part.transform)
        if identity in seen:
            continue
        seen.add(identity)
        if not name or not name.startswith("scene/"):
            missing.add(name.rsplit("/", 1)[-1])
            continue
        try:
            data = package.read(name)
        except FileNotFoundError:
            missing.add(name.rsplit("/", 1)[-1])
            continue
        instance = part.transform
        if not any(instance[12:15]) and part.bone in bones:
            instance = multiply(instance, bones[part.bone])
        wheel = "/wheels/" in name
        corner = wheel_corner(part.bone)
        if wheel:
            if wheels and corner:
                axle = wheels.axle(corner)
                width, rim, radius = axle.dimensions
                center = axle.center(corner, instance)
                centers[corner] = center[12], instance[12], center[13] - instance[13]
            else:
                estimated = True
                width, rim, radius = estimate_wheel(instance, part.bone.endswith("f"), arch)
                center = list(instance)
                center[12] -= math.copysign(width * .5, center[12])
            # Separate LOD files at a corner still share one tyre.
            position = corner or instance[12:15]
            if position not in fitted:
                fitted.add(position)
                points, triangles = tire(width, rim, radius)
                append(points, triangles, center, ("tire", None, None, 0))
            # Rim vertices span a unit width and use a 0.1397 m reference radius.
            scale = list(IDENTITY)
            scale[0] = width
            scale[5] = scale[10] = rim / .1397
            scale[12] = -width * .5
            instance = multiply(scale, center)
        for mesh in meshes(data, lod):
            surface = material(part, mesh, paints, colors, wheel)
            if surface is None:
                continue
            transform = multiply(mesh.bone, instance)
            if need_arch and surface[0] == "paint" and "fender" in name:
                points = list(mesh.vectors())
                arch.extend(p[:3] for p in points)
            else:
                points = mesh.vectors()
            if wheels and corner and "/rotors/" in name:
                points = list(points)
                outer = min if corner.startswith("l") else max
                a, b, c, tx = transform[::4]
                face = outer(a * points[i][0] + b * points[i][1] + c * points[i][2] + tx
                             for i in mesh.indices)
                faces[corner] = outer(face, faces.get(corner, face))
            append(points, mesh.indices, transform, surface)
            if wheels and corner and ("/rotors/" in name or "/calipers/" in name):
                brakes[corner].append(draws[-1])
    align_brakes(centers, brakes, faces)
    tires = None
    if estimated:
        warnings.append("缺少原厂轮组数据，已按轮拱估算相应的轮胎尺寸。")
    elif centers:
        tires = dict(front=wheels.front.label, rear=wheels.rear.label)
    if not indices or not any(d["material"][0] == "paint" for d in draws):
        raise ValueError("此精度下没有可预览的车身，请切换模型精度。")
    return dict(code=code, lod=lod, kits=options, selected=selected, tires=tires, draws=draws,
                vertices=packet.add(vertices), indices=packet.add(indices), missing=sorted(missing),
                warnings=warnings, triangles=len(indices) // 3)


def render_packet(media, payload: LiveryPayload, lod, chosen, cancel, title=""):
    carid = payload.metadata()["carid"]
    placements, warnings = read_placements(payload)
    cancel()
    path = find_car(media, carid, cancel)
    packet = Packet()
    with Package(path) as package:
        if ordinal(car_description(package)) != carid:
            raise ValueError("车辆资源已更改，请重启工具后重试。")
        art = artwork(media, package, placements, packet, cancel)
        try:
            paints = payload.paint_records()
        except ValueError:
            paints = {}
        model = geometry(package, paints, lod, chosen, packet, cancel)
        model["warnings"].extend(warnings)
        if not paints:
            model["warnings"].append("无法读取车漆记录，已使用默认材质。")
    cancel()
    return packet.finish(dict(art=art, model=model, title=title, carid=carid))
