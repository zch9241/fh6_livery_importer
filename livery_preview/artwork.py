"""Prepare the ordered 2D draw list and the vehicle's UV ownership map."""
from __future__ import annotations

import math
import struct
from array import array
from contextlib import ExitStack
from itertools import chain
from xml.etree import ElementTree

from PIL import Image, ImageChops

from livery_vinyls import ArtworkReader, LiveryPayload
from .assets import MIB, Package, package_path, swatch
from .models import meshes

SIDES = ("front", "back", "top", "left", "right", "wing",
         "glass_front", "glass_back", "glass_top", "glass_left", "glass_right")
LAYER = struct.Struct("<HH6f4B")


def read_placements(payload: LiveryPayload):
    reader = ArtworkReader(payload.artwork_data(), fingerprints=False, ordered=True)
    try:
        reader.read()
        return reader.placements, []
    except ValueError:
        # Some empty side-window frames carry extra flags and a final state
        # byte. Only accept the complete empty pair with an independent tally
        # for every surface. Matching, detection and writing keep strict parsing.
        frames = struct.Struct("<4fB3H4fB3HB")
        tail = reader.data[-frames.size:]
        sections = payload.metadata().get("sections")
        if len(tail) != frames.size or not sections or any(sections[9:]):
            raise
        values = frames.unpack(tail)
        if (values[4:8] != (0x80, 0, 0, 0) or values[12:] != (0xA0, 0, 0, 0, 1)
                or not all(map(math.isfinite, values[:4] + values[8:12]))):
            raise
        prefix = ArtworkReader(reader.data[:-frames.size], fingerprints=False, ordered=True)
        cursor = 0
        for surface in range(9):
            start = prefix.total
            cursor = prefix.group(cursor, surface, (0., 0., 1., 1.), 0, False, None)
            if prefix.total - start != sections[surface]:
                raise
        if cursor != len(prefix.data):
            raise
        return prefix.placements, ["两侧车窗没有纹饰，已跳过未识别的车窗标记。"]


def shape_name(key):
    if key & 0x8000:
        return f"decal{key & 0x7fff:03}"
    # Legacy lower-case 'a' IDs still occur in imported lettering. See the
    # FH2 catalogue in ForzaLiveryStudio. Preserve wire IDs for matching.
    if key in (2000, 3000):
        key += 1
    group, number = divmod(key, 100)
    if not 1 <= number <= 40:
        return None
    if 1 <= group <= 21:
        prefix = chr(64 + group)
    elif group in (22, 23, 24):
        prefix = "U" if group == 22 else "V"
        number += {22: 40, 23: 0, 24: 50}[group]
    elif 25 <= group <= 38:
        prefix = chr(50 + group) * 2
    else:
        return None
    return f"{prefix}_{number:02}"


def projections(package, cancel):
    xml = ElementTree.fromstring(package.read("LiveryMasks/Masks.xml", MIB))
    panels = {node.tag.lower(): node for node in xml}
    owner = None
    frames = {}
    for index, name in enumerate(SIDES):
        cancel()
        node = panels.get(name)
        if node is None or node.get("valid", "").lower() != "true":
            continue
        try:
            mask = swatch(package.read(f"LiveryMasks/{name}.swatchbin"), mask=True)
        except FileNotFoundError:
            continue
        if owner is None:
            owner = Image.new("L", mask.size)
        if owner.size != mask.size:
            raise ValueError("各投影面的遮罩尺寸不一致。")
        # Low nibble is the first covering face. Bits 4 and 5 separately gate
        # paint and glass at sampling time, including overlaps at UV seams.
        covered = mask.point([0] * 128 + [255] * 128)
        empty = owner.point([255] + [0] * 255)
        owner.paste(index + 1, (0, 0, *mask.size), ImageChops.darker(empty, covered))
        bit = 16 if index < 6 else 32
        owner.paste(owner.point([v | bit for v in range(256)]), mask=covered)
        angle = math.radians(float(node.get("rotation", 0)))
        x, y = float(node.attrib["xorigin"]), float(node.attrib["yorigin"])
        if not all(map(math.isfinite, (x, y, angle))):
            raise ValueError("涂装投影面坐标无效。")
        frames[index] = (x, y, math.cos(angle), math.sin(angle))
    if not frames:
        raise ValueError("此车型缺少可用的涂装投影面。")
    return frames, owner


def transform_layer(item, frame):
    ox, oy, cos, sin = frame
    x, y, a, b, c, d = item.transform
    # All nested transforms are already in model coordinates. Apply only
    # the vehicle's panel orientation and origin here.
    return (ox + x * cos - y * sin, oy + x * sin + y * cos,
            a * cos - c * sin, b * cos - d * sin, a * sin + c * cos, b * sin + d * cos)


def artwork(media, package, placements, packet, cancel):
    if len(placements) > 33000:
        raise ValueError("纹饰超过 11 个投影面的图层上限。")
    frames, owner = projections(package, cancel)
    shapes = {}
    vertices, indices, layers = array("f"), array("I"), bytearray()
    missing = set()
    absent = set()
    with ExitStack() as stack:
        libraries = {}
        for item in placements:
            key = item.shape
            if key in missing:
                continue
            if item.surface not in frames:
                absent.add(SIDES[item.surface])
                continue
            if key not in shapes:
                cancel()
                label = shape_name(key)
                if not label:
                    missing.add(key)
                    continue
                raster = bool(key & 0x8000)
                pack = "Decals" if raster else "Vinyls"
                try:
                    if pack not in libraries:
                        libraries[pack] = stack.enter_context(Package(package_path(media / "Livery" / pack)))
                    source = libraries[pack]
                    model = source.read(label + ".modelbin")
                    if raster:
                        decal = swatch(source.read(f"Textures/{label}.swatchbin"))
                except FileNotFoundError:
                    missing.add(key)
                    continue
                shape = dict(start=len(indices))
                if raster:
                    shape["image"] = packet.add(decal.tobytes())
                    shape["size"] = decal.size
                for mesh in meshes(model, 0, vinyl=True):
                    first = len(vertices) // 3
                    vertices.extend(chain.from_iterable(mesh.vectors(True)))
                    indices.extend(first + i for i in mesh.indices)
                    if len(vertices) + len(indices) > 12_000_000:
                        raise ValueError("纹饰模型超过预览容量。")
                shape["count"] = len(indices) - shape["start"]
                if not shape["count"]:
                    missing.add(key)
                    continue
                shapes[key] = shape
            blue, green, red, alpha = item.bgra
            layers.extend(LAYER.pack(key, item.surface + 1 + 16 * item.mask,
                                     *transform_layer(item, frames[item.surface]), red, green, blue, alpha))
    return dict(shapes=shapes, vertices=packet.add(vertices), indices=packet.add(indices), layers=packet.add(layers),
                ownership=packet.add(owner.tobytes()), size=owner.size, total=len(placements),
                drawn=len(layers) // LAYER.size, missing=sorted(missing), absent=sorted(absent))
