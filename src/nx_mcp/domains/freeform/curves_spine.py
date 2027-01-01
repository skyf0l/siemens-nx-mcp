"""Spine Curve: a curve square to a list of planes (the spine of a sweep, station normals).

Measured on NX 2406:

- ``FreeformCurveCollection.CreateSpineCurveBuilder`` (``solid_modeling``). Each plane is a
  ``Part.CreateEmptySpinePlaneBuilder()`` whose ``Plane`` is set, appended to
  ``ThroughPlanesList``; ``StartPoint`` lies on the first plane. The curve leaves it along
  the plane's normal, against it with ``ReverseStartDirection`` (ignored when the next plane
  is parallel: the line runs to it).
- ``Associative`` is false by default and is set. ``ArcSegmentsType`` Simple joins the planes
  with arcs (straight between parallel planes), Smooth with a smoother curve.

Read back: the curve starts at the start point and crosses every plane square to it.
"""

from __future__ import annotations

import math
from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Plane, Point3
from nx_mcp.domains.freeform import curves_common as cc
from nx_mcp.kit import builders, geom, readback, select
from nx_mcp.kit import curve as kcurve

SAMPLES = 200  # per curve, to find where it crosses a plane
ANGLE_TOL = 0.5  # degrees


class Crossing(TypedDict):
    plane: int  # index in planes
    point: Point3
    angle: float  # degrees between the curve and the plane's normal


class SpineData(cc.CurvesData):
    crossings: list[Crossing]


def _crossings(tx, curves, origin, normal, limit) -> list[tuple[float, list[float]]]:
    """``(angle, point)`` wherever the curves meet a plane."""
    found = []

    def add(point, tangent):
        cosine = min(1.0, abs(geom.dot(geom.unit(tangent), normal)))
        found.append((math.degrees(math.acos(cosine)), point))

    for c in curves:
        tx.checkpoint()
        with kcurve.evaluator(tx, c) as e:

            def side(t, e=e):
                return geom.dot(geom.sub(e.at(t)[0], origin), normal)

            values = [side(i / SAMPLES) for i in range(SAMPLES + 1)]
            for t, value in ((0.0, values[0]), (1.0, values[-1])):
                if abs(value) <= limit:
                    add(*e.at(t))
            for i in range(SAMPLES):
                if values[i] == 0 and i:  # a sample exactly on the plane: no change of sign
                    add(*e.at(i / SAMPLES))
                if values[i] * values[i + 1] >= 0:
                    continue
                low, high = i / SAMPLES, (i + 1) / SAMPLES
                for _ in range(50):
                    middle = (low + high) / 2
                    if side(middle) * values[i] > 0:
                        low = middle
                    else:
                        high = middle
                add(*e.at((low + high) / 2))
    return found


def _is_closed(rows, limit) -> bool:
    """Every end of the curves meets another end (a closed curve meets itself)."""
    ends = [p for r in rows for p in (r["start"], r["end"])]
    return all(sum(geom.dist(p, q) <= limit for q in ends) >= 2 for p in ends)


@tool(
    effect="model",
    label="Create spine curve",
    summary=lambda a, say: f"Spine curve through {len(a['planes'])} planes",
    keywords=(
        "spine curve",
        "sweep spine",
        "curve normal to planes",
        "station spine",
        "perpendicular to planes",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"planes": ["yz", {"origin": [100, 0, 0], "normal": [1, 0, 0]}], "start": [0, 0, 0]},
)
def nx_create_spine_curve(
    tx: Tx,
    *,
    planes: Annotated[list[Plane], Items(2, 100), Doc("Planes to cross, in order")],
    start: Annotated[Point3, Doc("Start of the curve, on the first plane")],
    reverse: Annotated[bool, Doc("Leave the first plane against its normal")] = False,
    smooth: Annotated[bool, Doc("Smooth curve instead of arcs and lines")] = False,
    closed: Annotated[
        bool,
        Doc("Close the curve; NX refuses planes that cannot, or leaves it open with a warning"),
    ] = False,
) -> SpineData:
    """Create an associative curve that crosses every plane at a right angle. It starts at a
    point on the first plane: the spine of a sweep or loft over tilted stations. Between two
    planes it is an arc about their common line (the shorter way), or a straight line when
    they are parallel. The planes are copied when the call runs (a later datum move does not
    follow). Returns where it crosses each plane and the angle to its normal."""
    with tx.checks():
        frames = [select.plane(tx, p, f"/planes/{i}")[1:] for i, p in enumerate(planes)]
        limit = cc.gap_tolerance(tx, start, *(f[0] for f in frames))
        for i, (a, b) in enumerate(zip(frames, frames[1:], strict=False), start=1):
            if geom.parallel(a[1], b[1]) and geom.on_plane(b[0], a[0], a[1], limit):
                fail("NX_INVALID_ARGUMENT", f"Planes {i - 1} and {i} are the same plane",
                     field=f"/planes/{i}")  # fmt: skip
        (at, normal), (to, other) = frames[:2]
        if reverse and geom.parallel(normal, other) and geom.dot(geom.sub(to, at), normal) > 0:
            fail("NX_INVALID_ARGUMENT", "Plane 1 is parallel to plane 0 and lies on its normal's "
                 "side: the line between them cannot leave against the normal",
                 field="/reverse", hint="Omit reverse")  # fmt: skip
        off = geom.dot(geom.sub(list(start), frames[0][0]), frames[0][1])
        if abs(off) > limit:
            fail(
                "NX_INVALID_ARGUMENT",
                f"start lies {abs(off):.4g} off the first plane",
                field="/start",
                details={
                    "distance": abs(off),
                    "nearest": cc.clean(geom.sub(list(start), geom.scale(frames[0][1], off))),
                },
            )
    kinds = tx.nx.Features.SpineCurveBuilder.ArcSegmentsTypes
    owner = tx.part.Features.FreeformCurveCollection
    with (
        cc.licensed(tx),
        builders.build(tx, owner.CreateSpineCurveBuilder, None) as b,
    ):
        b.Associative = True
        b.ArcSegmentsType = kinds.Smooth if smooth else kinds.Simple
        b.Closed = bool(closed)
        for origin, normal in frames:
            item = tx.part.CreateEmptySpinePlaneBuilder()
            b.ThroughPlanesList.Append(item)  # at once: an unused item could block Part.Close
            item.Plane = cc.plane_object(tx, origin, normal)
        b.StartPoint = builders.point(tx, start)
        b.ReverseStartDirection = bool(reverse)
        feature = b.commit()
    made = cc.output_curves(tx, feature)
    out = cc.describe(tx, feature, made)
    gap = min(geom.dist(list(start), p) for r in out["curves"] for p in (r["start"], r["end"]))
    readback.expect(gap <= limit, "start", "The spine does not start at the start point", gap=gap)
    crossings: list[Crossing] = []
    for i, (origin, normal) in enumerate(frames):
        hits = _crossings(tx, made, origin, normal, limit)
        readback.expect(bool(hits), f"plane[{i}]", f"The spine misses plane {i}")
        angle, point = min(hits, key=lambda h: h[0])
        readback.expect(angle <= ANGLE_TOL, f"plane[{i}]",
                        f"The spine is not square to plane {i}", angle=angle)  # fmt: skip
        crossings.append({"plane": i, "point": cc.clean(point), "angle": angle})
    if closed and not _is_closed(out["curves"], limit):
        tx.warn("NX_NOTE", "NX could not close the spine: it is open")
    return {**out, "crossings": crossings}
