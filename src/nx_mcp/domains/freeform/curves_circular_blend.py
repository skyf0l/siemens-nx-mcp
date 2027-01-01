"""Circular Blend Curve: an arc of one radius tangent to two curves, in the plane or in 3D.

Measured on NX 2406:

- ``CreateCircularBlendCurveBuilder`` (``solid_modeling``) fills its own ``FirstCurve`` and
  ``SecondCurve`` sections. The curve lies on a cylinder: ``RadiusOption`` Value takes
  ``CylinderRadius``; ``DirectionOption`` is BestFit, or Vector with ``Vector`` as the
  cylinder's axis. ``ComplementArc()`` takes the other part of the circle.
- The default radius option is a point on the first curve with radius 0, so the option is
  always set.
- NX looks for the arc from each section's start: with both starts at the corner where the
  curves meet it finds none ("could not be found, with given constraints"). Each section
  starts at its curve's end farther from the other curve.
- Lines in one plane get an ``Arc``, skew ones a ``Spline``.

Read back: the ends lie on the two curves, tangent to them, and the radius measured across
the cylinder's axis (the given direction, or the normal of a planar result).
"""

from __future__ import annotations

import math
from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Direction, Doc, Length, Point3, RefTo
from nx_mcp.domains.freeform import curves_common as cc
from nx_mcp.domains.freeform import surface_loops
from nx_mcp.kit import (
    builders,
    expr,
    geom,
    measure,
    readback,
    result,
    select,
    units,
)
from nx_mcp.kit import (
    curve as kcurve,
)

StringRef = Annotated[str, RefTo("curve", "edge", doc="Curve or edge 'c:7'/'e:21'")]
ANGLE_TOL = 0.5  # degrees
RADIUS_REL = 1e-3  # NX fits the blend with a cubic: its radius varies a little
HINT = (
    "The radius must fit both curves: try a smaller one, or give direction, the axis the arc "
    "turns about"
)


class BlendCurveData(TypedDict):
    feature: result.Row
    curve: result.Row
    length: float
    start: Point3  # on the first curve
    end: Point3  # on the second curve
    start_angle: float  # degrees between the blend and the first curve
    end_angle: float
    radius: float | None  # measured; null for a skew blend without a direction


def _circumcentre(p, q, r):
    """Centre of the circle through three points, None when they lie on a line."""
    a, b = geom.sub(q, p), geom.sub(r, p)
    n = geom.cross(a, b)
    size = geom.dot(n, n)
    if size <= 1e-18 * max(geom.dot(a, a), geom.dot(b, b), 1e-30) ** 2:
        return None
    towards = geom.add(
        geom.scale(geom.cross(n, a), geom.dot(b, b)), geom.scale(geom.cross(b, n), geom.dot(a, a))
    )
    return geom.add(p, geom.scale(towards, 0.5 / size))


def _radii(points, axis) -> tuple[float, float] | None:
    """Smallest and largest distance of the points from the axis of their cylinder."""
    flat = [geom.sub(p, geom.scale(axis, geom.dot(p, axis))) for p in points]
    centre = _circumcentre(flat[0], flat[len(flat) // 2], flat[-1])
    if centre is None:
        return None
    distances = [geom.dist(p, centre) for p in flat]
    return min(distances), max(distances)


def _far_end(tx, obj, other):
    """The end of a curve farther from the other curve: where its section starts."""
    return max(kcurve.ends(tx, obj), key=lambda p: kcurve.point_distance(tx, other, p)[0])


def _axis(tx, points, given):
    """The cylinder's axis: the direction asked for, else a planar blend's normal."""
    if given is not None:
        return given
    _origin, normal, deviation = surface_loops.plane_fit(points)
    return normal if normal is not None and deviation <= cc.gap_tolerance(tx) else None


@tool(
    effect="model",
    label="Create circular blend curve",
    summary="Round {first} and {second}, radius {radius}",
    keywords=(
        "circular blend curve",
        "curve fillet",
        "3d fillet",
        "round corner of two lines",
        "wire bend radius",
        "arc between curves",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"first": "c:7", "second": "c:9", "radius": 10},
)
def nx_create_circular_blend_curve(
    tx: Tx,
    *,
    first: StringRef,
    second: StringRef,
    radius: Annotated[Length, Doc("> 0")],
    direction: Annotated[Direction, Doc("Axis the arc turns about; default NX's best fit")]
    | None = None,
    complement: Annotated[bool, Doc("The other part of the circle")] = False,
) -> BlendCurveData:
    """Create an associative arc tangent to two curves or edges, also skew ones in 3D. The
    curves stay whole: trim them with nx_create_trim_curve, then chain all three with
    nx_create_joined_curve. A free-form link: nx_create_bridge_curve."""
    if first == second:
        fail("NX_INVALID_ARGUMENT", "Select two different curves", field="/second")
    if not float(radius) > 0:
        fail("NX_INVALID_ARGUMENT", "radius must be positive", field="/radius")
    with tx.checks():
        objs = cc.strings(tx, [first, second], "/second")
        if int(objs[0].Tag) == int(objs[1].Tag):
            fail("NX_INVALID_ARGUMENT", "Select two different curves", field="/second")
        starts = [_far_end(tx, objs[0], objs[1]), _far_end(tx, objs[1], objs[0])]
        axis = None if direction is None else select.direction(tx, direction, "/direction")
    F = tx.nx.Features.CircularBlendCurveBuilder
    try:
        with (
            cc.licensed(tx),
            builders.build(tx, tx.part.Features.CreateCircularBlendCurveBuilder, None) as b,
        ):
            b.Associative = True
            b.DistanceTolerance = units.part_tolerance(tx)
            builders.curve_section(tx, objs[:1], starts[0], into=b.FirstCurve)
            builders.curve_section(tx, objs[1:], starts[1], into=b.SecondCurve)
            if axis is None:
                b.DirectionOption = F.CylinderDirectionOption.BestFit
            else:
                b.DirectionOption = F.CylinderDirectionOption.Vector
                b.Vector = builders.direction(tx, axis)
            b.RadiusOption = F.CylinderRadiusOption.Value
            expr.drive(b.CylinderRadius, radius)
            if complement:
                b.Evaluate()
                b.ComplementArc()
            feature = b.commit()
    except NXError as error:
        if error.code == "NX_BUILD_FAILED" and not error.hint:
            error.hint = HINT
        raise
    made = cc.output_curves(tx, feature)
    readback.expect(len(made) == 1, "curves", "NX built more than one curve", count=len(made))
    blend = made[0]
    with kcurve.evaluator(tx, blend) as e:
        ends = [e.at(0.0), e.at(1.0)]
        points = [e.at(i / 8)[0] for i in range(9)]
    feet = [[kcurve.closest(tx, o, p) for o in objs] for p, _t in ends]
    gaps = [[geom.dist(feet[i][k][0], ends[i][0]) for k in (0, 1)] for i in (0, 1)]
    if gaps[1][0] + gaps[0][1] < gaps[0][0] + gaps[1][1]:  # NX ran it from the second curve
        ends, feet, gaps = ends[::-1], feet[::-1], gaps[::-1]
    limit = cc.gap_tolerance(tx, *points)
    angles = []
    for i, name in enumerate(("start", "end")):
        readback.expect(gaps[i][i] <= limit, f"{name}_gap", f"The blend misses the {('first', 'second')[i]} "
                        "curve: no arc of this radius touches both between their ends",
                        gap=gaps[i][i])  # fmt: skip
        cosine = abs(geom.dot(geom.unit(ends[i][1]), geom.unit(feet[i][i][1])))
        angles.append(math.degrees(math.acos(min(1.0, cosine))))
        readback.expect(angles[i] <= ANGLE_TOL, f"{name}_angle",
                        "The blend is not tangent to a curve", angle=angles[i])  # fmt: skip
    around = _axis(tx, points, axis)
    measured = None if around is None else _radii(points, around)
    if measured is not None:
        for value in measured:
            readback.expect_close(value, float(radius), "radius",
                                  tol=max(limit, RADIUS_REL * float(radius)))  # fmt: skip
    return {
        "feature": tx.ref(feature, kind="feature"),
        "curve": tx.ref(blend, kind="curve"),
        "length": measure.length(tx, blend),
        "start": cc.clean(ends[0][0]),
        "end": cc.clean(ends[1][0]),
        "start_angle": angles[0],
        "end_angle": angles[1],
        "radius": None if measured is None else sum(measured) / 2,
    }
