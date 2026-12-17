"""FH6 model bundles and car scenes. Only the render records needed by the preview are read."""
from __future__ import annotations

import math
import struct
from collections import defaultdict
from dataclasses import dataclass

from .assets import Reader, bundle

IDENTITY = (1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.)
FORMATS = {2: 16, 6: 12, 10: 8, 11: 8, 13: 8, 16: 8, 24: 4, 28: 4, 34: 4, 35: 4, 37: 4}
CALIPER_PAINT = {"caliper_paint_front", "caliper_paint_rear", "caliper_paint_mid",
                 "caliper_paint_rear1", "caliperpaint", "caliperpaint_a", "caliperpaint_02", "paint_caliper"}


def multiply(a, b):
    # Row-vector convention in the files. The same bytes are column-major for WebGL.
    return tuple(sum(a[i + k] * b[4 * k + j] for k in range(4)) for i in range(0, 16, 4) for j in range(4))


def skeleton(data):
    r = Reader(data)
    bones = []
    for index in r.count("H"):
        name = r.string()
        parent, _, _, *matrix = r.get("3h16f")
        if 0 <= parent < index:
            matrix = multiply(matrix, bones[parent][1])
        bones.append((name, matrix))
    return bones


@dataclass
class Part:
    path: str
    transform: tuple
    bone: str
    bindings: dict
    kind: int
    options: tuple


def part(r, kind, options=()):
    if r.number("H") != 21:
        raise ValueError("不支持此车型的部件版本。")
    path = r.string()
    matrix = r.get("16f")
    r.take(2)
    bone = r.string()
    r.take(7)
    for _ in r.count():  # Material overrides
        r.string()
        r.take(r.number())
    bindings = {r.string(): r.number("Q") for _ in r.count()}
    if r.number("B"):
        r.take(8)
    r.take(4)
    for _ in r.count():  # Baked ambient occlusion references
        version = r.number("H")
        r.string()
        r.take(9 + (16 if version >= 2 else 3) + (2 if version >= 3 else 0))
    r.take(19)
    r.string()
    r.take(40)
    r.take(16 * r.number())
    r.take(9)
    r.string()
    return Part(path, matrix, bone, bindings, kind, options)


def car_parts(data):
    r = Reader(data, 23)
    code = r.string()
    rig = r.string()
    r.take(2)
    parts = []
    kits = {}
    for _ in r.count():
        _, version, kind = r.get("BHI")
        parts.extend(part(r, kind) for _ in r.count())
        if version >= 2:
            r.take(32)
    for _ in r.count():
        version, kind = r.get("HI")
        if version < 3:
            raise ValueError("不支持此车型的套件版本。")
        choices = []
        for _ in r.count():
            upgrade, level, stock, key, parent, factory = r.get("HBBiiB")
            if upgrade < 3:
                raise ValueError("不支持此车型的升级版本。")
            choices.append(dict(key=key, level=level, stock=bool(stock), parent=parent, factory=bool(factory)))
            r.take(32)
        kits[kind] = choices
        for _ in r.count():
            ids = tuple(r.number("i") for _ in r.count())
            parts.append(part(r, kind, ids))
    return code, rig, parts, kits


def layout(data):
    r = Reader(data)
    names = [r.string() for _ in r.count("H", 64)]
    offsets = defaultdict(int)
    elements = {}
    for _ in r.count("H", 64):
        name, index, slot, _, fmt, offset, _ = r.get("4h3i")
        if not 0 <= name < len(names) or fmt not in FORMATS:
            raise ValueError("顶点布局不受支持。")
        if offset == -1:
            offset = offsets[slot]
        offsets[slot] = offset + FORMATS[fmt]
        elements[names[name], index] = (slot, offset, fmt)
    return elements


def _srgb(value):
    if not math.isfinite(value):
        raise ValueError("材质颜色无效。")
    value = min(1., max(0., value))
    return round(255 * (12.92 * value if value <= .0031308 else 1.055 * value ** (1 / 2.4) - .055))


def caliper_color(data):
    """Read the painted-metal base colour only. Unsupported parameters leave the slot unset."""
    try:
        for tag, version, _, block in bundle(data):
            if tag != b"MTPR" or version not in ((2, 0), (2, 1)):
                continue
            r = Reader(block)
            for _ in r.count("B" if version == (2, 0) else "H", limit=1024):
                major, minor, key = r.get("BBI")
                if major != 3 or minor > 4:
                    return None
                if minor >= 1 and r.number("B"):
                    r.take(4)  # optional alias hash
                kind = r.number("B")
                r.take(16)  # parameter GUID
                if kind in (0, 1):  # vector or colour
                    rgba = r.get("4f")
                    if key == 0x53A946B6:
                        return [_srgb(v) for v in rgba[:3]]
                elif kind in (2, 3, 4):  # float, bool, int
                    r.take(4)
                else:
                    return None
    except ValueError:
        return None
    return None


@dataclass
class Mesh:
    name: str
    material: str
    bone: tuple
    indices: list
    attributes: dict
    scale: tuple
    origin: tuple
    uv: tuple
    caliper_rgb: list | None = None

    def channel(self, key, index, expected, required=True):
        attribute = self.attributes.get((key, index))
        if not attribute and not required:
            return None
        if not attribute or attribute[3] != expected:
            raise ValueError(f"不支持的顶点格式（{key}）。")
        return attribute[:3]

    def vectors(self, vinyl=False):
        p, start, stride = self.channel("position", 0, 13)
        x, y, z = (s / 32767 for s in self.scale)
        tx, ty, tz = self.origin
        count = max(self.indices) + 1
        pos = struct.Struct("<4h").unpack_from
        if vinyl:
            alpha = self.channel("color", 0, 28, False)
            for i in range(count):
                a, b, _, _ = pos(p, start + i * stride)
                opacity = alpha[0][alpha[1] + i * alpha[2] + 3] if alpha else 255
                yield ((a * x + tx) * 256, (b * y + ty) * 256, opacity / 255)
        else:
            n, ns, step = self.channel("normal", 0, 37)
            tex = self.channel("texcoord", 3, 35, False)
            u, su, v, sv = self.uv
            normal = struct.Struct("<hh").unpack_from
            coord = struct.Struct("<HH").unpack_from
            for i in range(count):
                a, b, c, nx = pos(p, start + i * stride)
                ny, nz = normal(n, ns + i * step)
                s, t = coord(tex[0], tex[1] + i * tex[2]) if tex else (0, 0)
                yield (a * x + tx, b * y + ty, c * z + tz, nx / 32767, ny / 32767, nz / 32767,
                       u + s * su / 65535, v + t * sv / 65535)


def meshes(data, lod, *, vinyl=False):
    blobs = defaultdict(dict)
    mesh_records = []
    bones = []
    for tag, version, meta, block in bundle(data):
        key = int.from_bytes(meta.get(b"Id  ", b""), "little")
        name = meta.get(b"Name", b"").decode("latin1").lower()
        if tag == b"Mesh" and name != "shadow":
            if version != (1, 12):
                raise ValueError("不支持此车型的网格版本。")
            mesh_records.append((name, block))
        elif tag == b"VLay":
            blobs[tag][key] = layout(block)
        elif tag in (b"IndB", b"VerB"):
            blobs[tag][key] = block[16:]
        elif tag == b"MatI":
            color = caliper_color(block) if name.split("|")[0] in CALIPER_PAINT else None
            blobs[tag][key] = name, color
        elif tag == b"Skel":
            bones = skeleton(block)
    for name, block in mesh_records:
        r = Reader(block)
        _, material, _, _, bone, flags, minimum = r.get("5hHB")
        visible = (flags & (3 if lod == 0 else 2 << lod)) if flags else minimum == lod
        if not visible and not vinyl:
            continue
        r.take(10)
        wide, topology, ib, offset, first, base, count = r.get("BH5i")
        if topology != 4 or count == 0:
            continue
        if count < 0 or count > 3_000_000 or count % 3:
            raise ValueError("三角形索引数无效。")
        r.take(12)
        r.take(4 * r.number())
        elements = blobs[b"VLay"][r.number()]
        streams = {}
        for _ in r.count(limit=32):
            key, slot, stride, start, _ = r.get("5I")
            streams[slot] = (blobs[b"VerB"][key], start, stride)
        if ("normal", 0) not in elements and not vinyl:
            continue  # Depth-only proxy
        r.take(8)
        r.take(4 * r.number() + 4)
        transforms = r.get("20f")
        scale = r.get("4f")[:3]
        origin = r.get("4f")[:3]
        if not all(map(math.isfinite, scale + origin + transforms)):
            raise ValueError("网格变换无效。")
        size = 4 if wide else 2
        start = offset + first * size
        indices = blobs[b"IndB"][ib]
        if start < 0 or start + count * size > len(indices):
            raise ValueError("网格索引越界。")
        items = indices[start:start + count * size].cast("I" if wide else "H")
        low, high = min(items), max(items)
        attrs = {}
        for field, (slot, shift, fmt) in elements.items():
            buffer, position, stride = streams[slot]
            addr = position + (base + low) * stride + shift
            if (addr < 0 or not 0 < stride <= 1024 or high - low > 500000
                    or addr + (high - low) * stride + FORMATS[fmt] > len(buffer)):
                raise ValueError("网格顶点越界。")
            attrs[field] = buffer, addr, stride, fmt
        matrix = bones[bone][1] if 0 <= bone < len(bones) else IDENTITY
        slot, color = blobs[b"MatI"].get(material, ("", None))
        yield Mesh(name, slot, matrix, [i - low for i in items],
                   attrs, scale, origin, transforms[12:16], color)
