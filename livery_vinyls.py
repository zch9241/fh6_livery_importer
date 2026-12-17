"""Read FH6 vinyl placements from C_livery and compare matching placements."""
from __future__ import annotations

import math
import struct
import zlib
from collections import Counter
from dataclasses import dataclass

from livery_generation import GenerationInput, Shape


MAX_LIVERY_BYTES = 16 * 1024 * 1024
FH6_ARTWORK_OFFSET = 0x33
FH6_SURFACE_COUNT = 11
AUTHOR_IDENTITY = slice(0x22, 0x2A)
PLACEMENT = struct.Struct("<H6f4sB")
FINGERPRINT = struct.Struct("<BH6f4s?")
GroupTransform = tuple[float, float, float, float]
# Preview coordinates are Y-up. Store the origin followed by the two rows
# of the linear transform, in the same order as the GPU layer record.
Affine = tuple[float, float, float, float, float, float]
IDENTITY_2D: Affine = (0., 0., 1., 0., 0., 1.)
PAINT_RECORD = struct.Struct("<QBB4sB4sII")

# The FH6 surface and bitmap layout follows forza-horizon-livery-inspector.
# See THIRD_PARTY_NOTICES.md for the MIT notice.


@dataclass(frozen=True, slots=True)
class Placement:
    surface: int
    shape: int
    transform: Affine
    bgra: bytes
    mask: bool


def render_transform(parent: Affine, x: float, y: float, sx: float, sy: float,
                     angle: float, skew: float = 0.) -> Affine:
    """Compose parent × translation × rotation × shear × scale for the preview."""
    px, py, a, b, c, d = parent
    radians = math.radians(angle)
    cos, sin = math.cos(radians), math.sin(radians)
    # Rotate both local axes in the parent's frame before applying shear.
    ux, uy = a * cos + b * sin, c * cos + d * sin
    vx, vy = b * cos - a * sin, d * cos - c * sin
    return (px + a * x + b * y, py + c * x + d * y,
            ux * sx, (vx + ux * skew) * sy, uy * sx, (vy + uy * skew) * sy)


@dataclass(frozen=True)
class Vinyls:
    counts: Counter[bytes]
    total: int
    groups: int = 0
    masks: int = 0
    logos: int = 0

    def statistics(self) -> dict:
        return {"tree_layers": self.total, "groups": self.groups, "masks": self.masks, "logos": self.logos}


@dataclass(frozen=True)
class LiveryPayload:
    data: bytes

    @property
    def author_identity(self) -> str:
        return self.data[AUTHOR_IDENTITY].hex().upper()

    def metadata(self) -> dict:
        """Read optional FH6 sections independently of the artwork fingerprint parser."""
        data = self.data
        version, state, _, car, category = struct.unpack_from("<5I", data, 4)
        info, = struct.unpack_from("<I", data, 30)
        result = {"version": version, "source_state": state, "carid": car, "category": category,
                  "info_version": info}
        if info != 19:
            return result
        end = FH6_ARTWORK_OFFSET + struct.unpack_from("<I", data, FH6_ARTWORK_OFFSET - 4)[0]
        if (data[FH6_ARTWORK_OFFSET:FH6_ARTWORK_OFFSET + 4] != b"gyvl" or end < FH6_ARTWORK_OFFSET + 4
                or end + 52 > len(data) or data[end:end + 4] != b"yrvl"):
            result["section_error"] = "无法读取正文分面计数。"
            return result
        *sections, contributors = struct.unpack_from("<12I", data, end + 4)
        result.update(sections=sections, stored_layers=sum(sections), contributors=contributors,
                      paint_error="车漆记录缺失或格式不受支持。")
        start = end + 56 + contributors * 8
        if data[end + 52:end + 56] != b"yrvl" or start + 10 > len(data):
            return result
        flag, kind, count = struct.unpack_from("<BBH", data, start)
        panels = start + 10 + count * 27
        if flag > 1 or kind != 2 or not 0 < count <= 256 or panels + 4 > len(data):
            return result
        panel_count, = struct.unpack_from("<I", data, panels)
        tail = panels + 4 + panel_count * 8
        if data[tail:tail + 4] != b"yrvl":
            return result
        del result["paint_error"]
        result.update(paint_records=count, panels=panel_count,
                      custom_paint=any(data[i + 9] or data[i + 14] for i in range(start + 10, panels, 27)))
        return result

    def paint_records(self) -> dict:
        info = self.metadata()
        if "paint_records" not in info:
            raise ValueError("车漆记录缺失或格式不受支持。")
        tree_size, = struct.unpack_from("<I", self.data, FH6_ARTWORK_OFFSET - 4)
        start = FH6_ARTWORK_OFFSET + tree_size + 66 + info["contributors"] * 8
        records = {}
        for i in range(info["paint_records"]):
            key, _, enabled, main, tinted, tint, manufacturer, finish = PAINT_RECORD.unpack_from(
                self.data, start + i * PAINT_RECORD.size)
            records[key] = (list(main[2::-1]) if enabled else None, list(tint[2::-1]) if tinted else None,
                            manufacturer, finish)
        return records

    def artwork_data(self) -> bytes:
        offset = FH6_ARTWORK_OFFSET
        data = self.data
        if data[offset:offset + 4] != b"gyvl":
            raise ValueError("C_livery 缺少受支持的 FH6 纹饰结构")
        end = offset + struct.unpack_from("<I", data, offset - 4)[0]
        if end < offset + 4 or data[end:end + 4] != b"yrvl":
            raise ValueError("C_livery 纹饰区长度无效")
        return self.data[offset + 4:end]

    def read_vinyls(self, generation: GenerationInput | None = None, *, fingerprints: bool = True) -> Vinyls:
        return ArtworkReader(self.artwork_data(), generation, fingerprints).read()

    def analyze(self, *, fingerprints: bool) -> tuple[Vinyls, dict]:
        generation = GenerationInput()
        vinyls = self.read_vinyls(generation, fingerprints=fingerprints)
        return vinyls, generation.analyze(vinyls.total)


def decode_livery_payload(data: bytes) -> LiveryPayload:
    """Decode a standalone body without a containing save entry."""
    if not 8 <= len(data) <= MAX_LIVERY_BYTES:
        raise ValueError("C_livery 文件大小无效")
    compressed, expanded = struct.unpack_from("<II", data)
    if compressed != len(data) - 8 or not 0 < expanded <= MAX_LIVERY_BYTES:
        raise ValueError("C_livery 压缩长度无效")
    inflater = zlib.decompressobj()
    try:
        payload = inflater.decompress(data[8:], expanded + 1)
    except zlib.error as error:
        raise ValueError("C_livery 的 zlib 数据损坏") from error
    if len(payload) != expanded or not inflater.eof or inflater.unused_data:
        raise ValueError("C_livery 解压长度无效")

    if (len(payload) < FH6_ARTWORK_OFFSET
            or payload[:8] != b"vlrc\x02\x00\x00\x00"
            or payload[0x1A:0x1E] != b"yrvl"):
        raise ValueError("C_livery 缺少受支持的 FH6 信息区")
    return LiveryPayload(payload)


def read_livery_payload(data: bytes, carid: int) -> LiveryPayload:
    payload = decode_livery_payload(data)
    if struct.unpack_from("<I", payload.data, 0x10)[0] != carid:
        raise ValueError("C_livery 车型 ID 与目录不一致")
    return payload


def with_livery_author(original: bytes, carid: int, identity: str) -> bytes:
    payload = read_livery_payload(original, carid)
    if payload.author_identity == identity:
        return original
    updated = bytearray(payload.data)
    updated[AUTHOR_IDENTITY] = bytes.fromhex(identity)
    compressed = zlib.compress(updated)
    return struct.pack("<II", len(compressed), len(updated)) + compressed


def verify_livery_author(original: bytes, updated: bytes, carid: int, identity: str) -> str:
    before, after = (read_livery_payload(data, carid) for data in (original, updated))
    if (after.author_identity != identity
            or before.data[:AUTHOR_IDENTITY.start] != after.data[:AUTHOR_IDENTITY.start]
            or before.data[AUTHOR_IDENTITY.stop:] != after.data[AUTHOR_IDENTITY.stop:]):
        raise ValueError("C_livery 的作者身份或其他内容校验失败。")
    return before.author_identity


class ArtworkReader:
    def __init__(self, data: bytes, generation: GenerationInput | None = None, fingerprints: bool = True,
                 ordered: bool = False):
        self.data = data
        self.generation = generation
        self.fingerprints = fingerprints
        self.ordered = ordered
        self.placements: list[Placement] = []
        self.total = 0
        self.layers: list[bytes] = []
        self.steps = len(data)
        self.groups = self.masks = self.logos = 0

    def read(self) -> Vinyls:
        offset = 0
        for surface in range(FH6_SURFACE_COUNT):
            bare = [] if self.generation is not None else None
            offset = self.group(offset, surface, (0.0, 0.0, 1.0, 1.0), 0, False, bare)
            if self.generation is not None and bare:
                self.generation.bare.append((surface, None, bare))
        if offset != len(self.data):
            raise ValueError("纹饰区包含未识别的尾部数据")
        return Vinyls(Counter(self.layers), self.total, self.groups, self.masks, self.logos)

    def group(self, start: int, surface: int, parent: GroupTransform, depth: int,
              masked: bool, shapes: list[Shape] | None, frame: Affine = IDENTITY_2D) -> int:
        self.steps -= 1
        if depth > 64 or self.steps < 0 or start + 23 > len(self.data):
            raise ValueError(f"纹饰分组长度无效，偏移 0x{start:X}")
        data = self.data
        x, y, sx, rotation = struct.unpack_from("<4f", data, start)
        flags = data[start + 16]
        if flags & ~0x71:
            raise ValueError(f"纹饰分组标记不受支持，偏移 0x{start:X}")
        cursor = start + 17
        sy = sx
        if flags & 0x10:
            sy, = struct.unpack_from("<f", data, cursor)
            cursor += 4
        if flags & 0x01:
            cursor += 8  # Group creator identity.
        if cursor + 6 > len(data):
            raise ValueError(f"纹饰分组头被截断，偏移 0x{start:X}")
        count, bitmap_size, _ = struct.unpack_from("<HHH", data, cursor)
        first_child = cursor + 6 + bitmap_size
        if count > 3000 or bitmap_size != (count + 7) // 8 or first_child > len(data):
            raise ValueError(f"纹饰子项位图无效，偏移 0x{start:X}")
        bitmap = data[cursor + 6:first_child]
        if (not all(map(math.isfinite, (x, y, rotation)))
                or not all(0.0001 <= abs(scale) <= 5000 for scale in (sx, sy))):
            raise ValueError(f"纹饰分组变换无效，偏移 0x{start:X}")

        px, py, psx, psy = parent
        # Preserve the historical matching and generation coordinates. Rendering
        # needs the full transform for every nested group. The surface root is
        # already oriented by the car's projection, so do not rotate it twice.
        transform = (px + x * psx, py + y * psy, sx * psx, sy * psy) if depth else parent
        if self.ordered and depth:
            frame = render_transform(frame, x, y, sx, sy, rotation)
        checkpoint = self.total
        shape_checkpoint = len(shapes) if shapes is not None else 0
        self.groups += int(depth > 0)
        masked = masked or bool(flags & 0x40)
        stats = self.groups, self.masks, self.logos
        leads = (0, 1) if depth and count and data[first_child:first_child + 1] in (b"\0", b"\1") else (0,)
        for lead in leads:
            cursor = first_child + lead
            try:
                for child in range(count):
                    if bitmap[child // 8] & (1 << (child % 8)):
                        # A root slot is indivisible for detection, even with nested subgroups.
                        if depth == 0 and self.generation is not None:
                            nested = []
                            cursor = self.group(cursor, surface, transform, depth + 1, masked, nested, frame)
                            if nested:
                                self.generation.groups.append((surface, child, nested))
                        else:
                            cursor = self.group(cursor, surface, transform, depth + 1, masked, shapes, frame)
                    else:
                        cursor = self.shape(cursor, surface, transform, masked, shapes, frame)
                return cursor
            except ValueError:
                self.total = checkpoint
                del self.layers[checkpoint:]
                del self.placements[checkpoint:]
                if shapes is not None:
                    del shapes[shape_checkpoint:]
                self.groups, self.masks, self.logos = stats
                if lead == leads[-1]:
                    raise
        raise AssertionError("No vinyl group frame attempted")

    def shape(self, offset: int, surface: int, parent: GroupTransform,
              masked: bool, shapes: list[Shape] | None, frame: Affine) -> int:
        self.steps -= 1
        end = offset + 1 + PLACEMENT.size
        if self.steps < 0 or end > len(self.data) or self.data[offset] != 2:
            raise ValueError(f"纹饰图层标记或长度无效，偏移 0x{offset:X}")
        shape, angle, x, y, sx, sy, skew, bgra, mask = PLACEMENT.unpack_from(self.data, offset + 1)
        if not all(map(math.isfinite, (angle, x, y, sx, sy, skew))):
            raise ValueError(f"纹饰图层变换无效，偏移 0x{offset:X}")
        if not self.ordered or self.fingerprints or shapes is not None:
            theta = math.radians(-angle % 360)
            cosine, sine = math.cos(theta), math.sin(theta)
            px, py, psx, psy = parent
            placement = (
                px + psx * x, py + psy * y,
                psx * sx * cosine, -psx * sy * (cosine * skew + sine),
                psy * sx * sine, psy * sy * (cosine - sine * skew),
            )
            if not all(-1e9 <= value <= 1e9 for value in placement):
                raise ValueError(f"纹饰图层坐标超出范围，偏移 0x{offset:X}")
            if self.fingerprints:
                rounded = (round(value, 4) or 0.0 for value in placement)
                self.layers.append(FINGERPRINT.pack(surface, shape, *rounded, bgra, bool(mask)))
            if shapes is not None and not (masked or mask) and GenerationInput.include(shape):
                shapes.append(Shape(shape, bgra, placement[0], placement[1]))
        if self.ordered:
            world = render_transform(frame, x, y, sx, sy, angle, skew)
            if not all(-1e9 <= value <= 1e9 for value in world):
                raise ValueError(f"纹饰图层坐标超出范围，偏移 0x{offset:X}")
            self.placements.append(Placement(surface, shape, world, bgra, masked or bool(mask)))
        self.total += 1
        self.masks += int(masked or bool(mask))
        self.logos += int(bool(shape & 0x8000))
        return end


def read_vinyls(data: bytes, carid: int) -> Vinyls:
    return read_livery_payload(data, carid).read_vinyls()


def compare_vinyls(left: Vinyls | None, right: Vinyls | None) -> dict | None:
    if left is None or right is None or left.total + right.total == 0:
        return None
    shared = sum((left.counts & right.counts).values())
    return {
        "score": 200 * shared / (left.total + right.total),
        "matching": shared,
        "candidate_layers": left.total,
        "comparison_layers": right.total,
    }
