"""Sampled point-to-geometry distances for the deviation and gap tools (this domain only).

    target = Target(tx, objects)           # faces, edges, curves; bodies are their faces
    hit = target.nearest(point)            # Hit(distance, foot, obj)
    normal = face_normal(tx, face, foot)   # unit normal where a point meets a face
    points = along_curves(tx, objects, n)  # [Sample(obj, point, tangent, None)]

A body is measured to its faces: UF gives a point inside a solid the distance 0. Boxes
(``AskBoundingBox``, conservative) prune the search, so the nearest object is exact.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from nx_mcp.core.errors import fail, native
from nx_mcp.domains.inspection import common
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import curve as kcurve
from nx_mcp.kit import geom, readback, units

MAX_POINTS = 2000
MAX_TARGETS = 5000
CURVES = ("edge", "curve")


class Sample(NamedTuple):
    obj: Any  # None: a point the caller gave
    point: list[float]
    tangent: list[float] | None
    normal: list[float] | None


class Hit(NamedTuple):
    distance: float
    foot: list[float]
    obj: Any


def _box(tx, obj):
    """The conservative box of ``obj``, or None where NX gives none (some curves)."""
    try:
        return [float(v) for v in tx.uf.ModlGeneral.AskBoundingBox(obj.Tag)]
    except Exception:  # no box: the object is always measured
        return None


class Target:
    """The geometry distances are measured to."""

    def __init__(self, tx, objects, field="/second"):
        self.tx = tx
        found: dict[int, Any] = {}
        for obj in objects:
            for part in obj.GetFaces() if kbodies.is_body(obj) else [obj]:
                found.setdefault(int(part.Tag), part)
        if len(found) > MAX_TARGETS:
            fail(
                "NX_TOO_MANY_OBJECTS",
                f"{len(found)} target faces and curves; at most {MAX_TARGETS} per call",
                field=field,
                hint="Pass the faces to compare with instead of the whole body",
            )
        self.items = [(obj, _box(tx, obj)) for obj in found.values()]
        self.limit = units.part_tolerance(tx)

    def nearest(self, point, skip=None) -> Hit:
        """The closest point of the target (without the object ``skip``); its distance is
        checked against its foot."""
        spot = [*point, *point]
        order = sorted(
            ((0.0 if box is None else common.box_gap(spot, box), i) for i, (_o, box) in
             enumerate(self.items))
        )  # fmt: skip
        best = None
        for gap, i in order:
            if best is not None and gap > best.distance:
                break
            obj = self.items[i][0]
            if obj is skip:
                continue
            distance, foot = kcurve.point_distance(self.tx, obj, point)
            if best is None or distance < best.distance:
                best = Hit(distance, foot, obj)
        if best is None:
            fail("NX_NOT_FOUND", "The target has no faces or curves", field="/second")
        readback.expect_close(geom.dist(point, best.foot), best.distance, "distance", self.limit)
        return best


def face_normal(tx, face, point) -> list[float] | None:
    """The unit normal of ``face`` at the face point closest to ``point`` (UF: the face
    sense, outward on a solid), or None at a singular point."""
    modeling = tx.uf.Modeling
    with native():
        uv = [float(v) for v in modeling.AskFaceParm(face.Tag, [float(v) for v in point])[0]]
        return common.unit_or_none(modeling.AskFaceProps(face.Tag, uv)[5])


def capped(count, field) -> None:
    if count > MAX_POINTS:
        fail(
            "NX_TOO_MANY_OBJECTS",
            f"{count} sample points; at most {MAX_POINTS} per call",
            field=field,
            hint="Lower samples or pass fewer objects",
        )


def along_curves(tx, objects, count, field="/samples") -> list[Sample]:
    """``count`` points spread evenly in parameter along each curve or edge, ends included."""
    capped(len(objects) * count, field)
    out = []
    for obj in objects:
        tx.checkpoint()
        with kcurve.evaluator(tx, obj) as e:
            for i in range(count):
                point, tangent = e.at(i / (count - 1))
                out.append(Sample(obj, point, tangent, None))
    return out


def statistics(values) -> dict:
    """min, max, mean and rms of signed values, and the largest magnitude."""
    n = len(values)
    return {
        "min": min(values),
        "max": max(values),
        "max_abs": max(abs(v) for v in values),
        "mean": sum(values) / n,
        "rms": (sum(v * v for v in values) / n) ** 0.5,
    }
