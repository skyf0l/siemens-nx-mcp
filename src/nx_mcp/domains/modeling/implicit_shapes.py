"""The shapes of an implicit body as plain math: their box and which points they hold.

``nx_create_implicit_body`` checks NX's result against them. ``estimate`` samples the
combined shape at a fixed low-discrepancy point set, so the same call always checks the
same way and a thin wall never falls between grid lines.
"""

from __future__ import annotations

import math

from nx_mcp.domains.modeling.implicit_common import frame
from nx_mcp.kit import geom

SAMPLES = 40_000  # points of an estimate; a shape with a body asks NX for each (fewer)
BODY_SAMPLES = 8_000
_G = 1.2207440846057596  # root of g^4 = g + 1: the 3D R-sequence
_STEP = (1 / _G % 1, 1 / _G**2 % 1, 1 / _G**3 % 1)


class Shape:
    """One shape of the chain in work-part units. ``place``: block corner; cylinder and cone
    base centre; sphere, torus and ellipsoid centre. ``held`` tells whether a point lies in
    the body of shape ``body``, whose box is ``box``."""

    def __init__(self, item, box=None, held=None):
        self.kind = item["shape"]
        self.origin = [float(v) for v in item.get("origin") or (0.0, 0.0, 0.0)]
        self.axes = frame(item.get("direction") or (0.0, 0.0, 1.0))
        self.size = [float(v) for v in item.get("size") or ()]
        self.radius = float(item.get("diameter") or 0.0) / 2.0
        self.height = float(item.get("height") or 0.0)
        self.held = held
        if self.kind == "cylinder":
            self.top = self.radius
        elif self.kind == "torus":  # the hole
            self.top = float(item["second_diameter"]) / 2.0
        else:
            self.top = float(item.get("second_diameter") or 0.0) / 2.0
        self.box = self._box() if box is None else box

    def _box(self):
        """``(low, high)``, absolute."""
        z = self.axes[2]

        def reach(r):  # half the box of a disc of radius r square to z
            return [r * math.sqrt(max(0.0, 1.0 - c * c)) for c in z]

        if self.kind == "block":
            sides = [geom.scale(a, s) for a, s in zip(self.axes, self.size, strict=True)]
            low = [self.origin[i] + sum(min(0.0, s[i]) for s in sides) for i in range(3)]
            high = [self.origin[i] + sum(max(0.0, s[i]) for s in sides) for i in range(3)]
            return low, high
        if self.kind in ("cylinder", "cone"):
            tip = geom.add(self.origin, geom.scale(z, self.height))
            base, end = reach(self.radius), reach(self.top)
            low = [min(self.origin[i] - base[i], tip[i] - end[i]) for i in range(3)]
            high = [max(self.origin[i] + base[i], tip[i] + end[i]) for i in range(3)]
            return low, high
        if self.kind == "ellipsoid":
            half = [
                math.sqrt(
                    sum((s / 2 * a[i]) ** 2 for a, s in zip(self.axes, self.size, strict=True))
                )
                for i in range(3)
            ]
        elif self.kind == "torus":
            tube = (self.radius - self.top) / 2.0
            half = [v + tube for v in reach((self.radius + self.top) / 2.0)]
        else:
            half = [self.radius] * 3
        return geom.sub(self.origin, half), geom.add(self.origin, half)

    def holds(self, p) -> bool:
        if self.held is not None:
            return self.held(p)
        d = [p[i] - self.origin[i] for i in range(3)]
        u, v, w = (geom.dot(d, a) for a in self.axes)
        if self.kind == "block":
            return all(0.0 <= c <= s for c, s in zip((u, v, w), self.size, strict=True))
        if self.kind == "ellipsoid":
            a, b, c = self.size
            return (2 * u / a) ** 2 + (2 * v / b) ** 2 + (2 * w / c) ** 2 <= 1.0
        if self.kind == "sphere":
            return u * u + v * v + w * w <= self.radius**2
        out = math.hypot(u, v)
        if self.kind == "torus":
            tube = (self.radius - self.top) / 2.0
            return (out - (self.radius + self.top) / 2.0) ** 2 + w * w <= tube * tube
        if not 0.0 <= w <= self.height:
            return False
        return out <= self.radius + (self.top - self.radius) * w / self.height


def chain_box(shapes, operations):
    """The box the combined shape lies in, or None when an intersect leaves nothing."""
    low, high = (list(v) for v in shapes[0].box)
    for shape, operation in zip(shapes[1:], operations[1:], strict=True):
        a, b = shape.box
        if operation == "unite":
            low = [min(p, q) for p, q in zip(low, a, strict=True)]
            high = [max(p, q) for p, q in zip(high, b, strict=True)]
        elif operation == "intersect":
            low = [max(p, q) for p, q in zip(low, a, strict=True)]
            high = [min(p, q) for p, q in zip(high, b, strict=True)]
            if any(p >= q for p, q in zip(low, high, strict=True)):
                return None
    return low, high


def held(shapes, operations, p) -> bool:
    """Whether the combined shape holds ``p``: each shape applied to all before it."""
    inside = shapes[0].holds(p)
    for shape, operation in zip(shapes[1:], operations[1:], strict=True):
        if operation == "unite":
            inside = inside or shape.holds(p)
        elif operation == "subtract":
            inside = inside and not shape.holds(p)
        else:
            inside = inside and shape.holds(p)
    return inside


def estimate(shapes, operations, box) -> dict:
    """``{volume, centroid, volume_error, centroid_error}`` of the combined shape; the
    errors are four standard deviations of a random sample. No point inside: volume 0."""
    low, high = box
    span = geom.sub(high, low)
    count = BODY_SAMPLES if any(s.held is not None for s in shapes) else SAMPLES
    total, hits = [0.0, 0.0, 0.0], 0
    for n in range(1, count + 1):
        p = [low[i] + span[i] * ((0.5 + n * _STEP[i]) % 1.0) for i in range(3)]
        if held(shapes, operations, p):
            hits += 1
            total = [t + c for t, c in zip(total, p, strict=True)]
    whole, share = math.prod(span), hits / count
    spread = 4.0 * math.sqrt(max(share * (1.0 - share), 1.0 / count) / count)
    return {
        "volume": whole * share,
        "centroid": [t / hits for t in total] if hits else None,
        "volume_error": whole * spread,
        "centroid_error": 4.0 * max(span) * 0.3 / math.sqrt(max(hits, 1)),
    }
