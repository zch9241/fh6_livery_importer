"""Stock wheel dimensions. The offline snapshot and its provenance are in THIRD_PARTY_NOTICES.md."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

TABLE = Path(__file__).with_name("wheel_sizes.json")


@dataclass(frozen=True)
class Axle:
    width: float  # mm
    aspect: float  # percent of width
    rim: float  # inches, diameter
    track: float  # metres, outer edge to outer edge
    ride: float  # metres

    def __post_init__(self):
        for value, limit in ((self.width, 1000), (self.aspect, 200), (self.rim, 60),
                             (self.track, 6), (self.ride, 3)):
            if type(value) not in (int, float) or not 0 < value <= limit:
                raise ValueError("轮组规格无效。")
        if self.track < self.width / 1000:
            raise ValueError("轮组外宽小于胎宽。")

    @property
    def label(self):
        return f"{self.width:g}/{self.aspect:g} R{self.rim:g}"

    @property
    def dimensions(self):
        width = self.width / 1000
        rim_radius = self.rim * .0254 / 2
        return width, rim_radius, rim_radius + width * self.aspect / 100

    def center(self, corner, instance):
        width, _, radius = self.dimensions
        # A single wheel (e.g. a three-wheeler) has no room for a second tyre.
        offset = (self.track - width) / 2 if self.track >= 2 * width else 0
        pose = list(instance)
        pose[12] = -offset if corner.startswith("l") else offset
        pose[13] = radius - self.ride
        return pose


@dataclass(frozen=True)
class Wheels:
    front: Axle
    rear: Axle

    def axle(self, corner):
        # A tandem rear axle shares its tyre spec but retains its own longitudinal position.
        return self.front if corner.endswith("f") else self.rear


def wheel_corner(bone):
    if bone[:-2] in ("spindle", "hub") and bone[-2:] in ("lf", "rf", "lr", "rr", "lm", "rm"):
        return bone[-2:]
    return None


@lru_cache(maxsize=1)
def _catalogue(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    for name, row in data.items():
        if name.startswith("_"):
            continue  # In particular, never present upstream's _default as a real fit.
        key = name.casefold()
        if key in result:
            result[key] = None
            continue
        try:
            result[key] = Wheels(Axle(**row["front"]), Axle(**row["rear"]))
        except (KeyError, TypeError, ValueError):
            result[key] = None
    return result


def stock_wheels(code):
    return _catalogue(TABLE).get(code.casefold())
