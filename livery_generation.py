"""Experimental, offline detection of procedural structure in placed vinyls."""
from __future__ import annotations

from itertools import chain, groupby, pairwise
from math import dist, sqrt
from statistics import median_high
from typing import NamedTuple


# Bump independently for changes to the placement reader and to the rules.
PARSER_VERSION = 1
ALGORITHM_VERSION = 10
SIMPLE = {101, 102, 103, 104, 228, 317, 2103, 2127}
TEXT = {100 * k + n for k in (13, 15, 17, 19, 25, 27, 29, 31, 33, 35, 37) for n in range(1, 141)}
MIN_SHAPES = 300


def version() -> tuple[int, int]:
    return PARSER_VERSION, ALGORITHM_VERSION


class Shape(NamedTuple):
    kind: int
    bgra: bytes
    x: float
    y: float


def result(status: str, reason: str, **evidence) -> dict:
    return {"status": status, "reason": reason, "version": ALGORITHM_VERSION,
            "parser_version": PARSER_VERSION, **evidence}


def unavailable(error: str) -> dict:
    return result("unknown", "unreadable", error=error)


def color_steps(shapes: list[Shape]) -> tuple[int, float]:
    """Measure jumps between consecutive RGB runs in unrounded world coordinates."""
    centers = []
    for _, run in groupby(shapes, key=lambda shape: shape.bgra[:3]):
        x = y = 0.0
        for count, shape in enumerate(run, 1):
            x += shape.x
            y += shape.y
        centers.append((x / count, y / count))
    if len(centers) < 20:
        return len(centers), 0.0
    xs = [shape.x for shape in shapes]
    ys = [shape.y for shape in shapes]
    scale = sqrt(max(1e-9, (max(xs) - min(xs)) * (max(ys) - min(ys))))
    return len(centers), median_high(dist(a, b) for a, b in pairwise(centers)) / scale


class GenerationInput:
    """Keep root groups in encounter order and pool ungrouped shapes by surface."""

    def __init__(self):
        self.groups: list[tuple[int, int, list[Shape]]] = []
        self.bare: list[tuple[int, None, list[Shape]]] = []

    @staticmethod
    def include(kind: int) -> bool:
        return not (kind & 0x8000 or kind in TEXT)

    def analyze(self, total: int) -> dict:
        if not total:
            return result("clear", "no_layers", total=0, eligible=0)
        largest = max((shapes for _, _, shapes in self.groups), key=len, default=None)
        eligible = 0
        best = None
        for surface, slot, shapes in chain(self.groups, self.bare):
            count = len(shapes)
            eligible += count
            if count < MIN_SHAPES:
                continue
            simple = sum(shape.kind in SIMPLE for shape in shapes)
            colors = len({shape.bgra for shape in shapes})
            mosaic = simple * 20 >= count * 19 and colors * 5 >= count
            if not mosaic and shapes is not largest:
                continue
            runs, step = color_steps(shapes)
            scattered = shapes is largest and runs * 4 >= count and step >= 0.1
            if not (mosaic or scattered):
                continue
            rank = mosaic, colors / count
            if best is None or rank > best[0]:
                best = rank, result(
                    "possible", "mosaic" if mosaic else "scattered_order", total=total,
                    surface=surface, slot=slot, count=count, simple=simple, colors=colors,
                    simple_ratio=simple / count, color_ratio=colors / count, runs=runs,
                    mean_run=count / runs, step=step, scattered=scattered,
                )
        if best:
            return dict(best[1], eligible=eligible)
        return result("clear", "no_match", total=total, eligible=eligible)
