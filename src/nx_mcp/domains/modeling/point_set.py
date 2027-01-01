"""Point Set: associative points along a curve or in a grid on a face.

``PointSet.GetPoints`` lists the points along the curve or in grid order; every one is
read back as a position and checked against the curve or face it belongs to.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Length, Percent, Point3, Range, RefTo
from nx_mcp.kit import (
    args,
    builders,
    curve,
    expr,
    geom,
    measure,
    modeling_curves,
    readback,
    result,
    select,
    units,
)

MAX_POINTS = 500
MAX_ROWS = 200
LENGTH_REL = 1e-6  # NX measures a 100 mm edge as 99.99999999
SPACING_REL = 2e-3  # of the curve's length: the arc-length table's error and NX's own
CURVE_METHODS = ("count", "spacing", "chord")


class PointRow(TypedDict):
    point: result.Row
    position: Point3


class PointSetData(TypedDict, total=False):
    feature: result.Row
    points: Annotated[list[PointRow], Doc("In order along the curve or grid; 200 at most")]
    count: int
    spacing: Annotated[float, Doc("count, spacing: arc length between points, part units")]


Grid = Annotated[tuple[int, int], Doc("grid: points along the face's U and V")]
Span = Annotated[
    list[Annotated[Percent, Range(ge=0, le=100)]],
    Items(2, 2),
]


@tool(
    effect="model",
    label="Create point set",
    summary={
        "count": "{count} points on {on}",
        "spacing": "Points on {on} every {spacing}",
        "chord": "Points on {on} by chord",
        "grid": "Point grid on {on}",
    },
    keywords=(
        "point set",
        "points along curve",
        "equally spaced points",
        "points on face",
        "point grid",
        "inspection points",
        "probe points",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="method",
    required_by={
        "count": ("count",),
        "spacing": ("spacing",),
        "chord": ("tolerance",),
        "grid": ("grid",),
    },
    cost="heavy",
    previewable=True,
    invalidates="deleted",
    example={"on": "e:4", "method": "count", "count": 5},
)
def nx_create_point_set(
    tx: Tx,
    *,
    on: Annotated[str, RefTo("curve", "edge", "face", doc="A curve or edge; grid: a face")],
    method: Annotated[
        Literal["count", "spacing", "chord", "grid"],
        Doc("count: equal arc lengths; chord: closer where the curve bends"),
    ] = "count",
    count: Annotated[
        int,
        Range(ge=2, le=MAX_POINTS),
        Doc("count: points, ends included (a closed curve: both on its start)"),
    ]
    | None = None,
    spacing: Annotated[Length, Range(gt=0), Doc("spacing: arc length from point to point")]
    | None = None,
    tolerance: Annotated[Length, Range(gt=0), Doc("chord: largest gap between chord and curve")]
    | None = None,
    span: Annotated[Span, Doc("count: [from, to] percent of the curve (default [0, 100])")]
    | None = None,
    grid: Grid | None = None,
    u_span: Annotated[Span, Doc("grid: [from, to] percent of U (default [0, 100])")] | None = None,
    v_span: Annotated[Span, Doc("grid: [from, to] percent of V (default [0, 100])")] | None = None,
) -> PointSetData:
    """Create associative points along a curve or edge, or in a grid on a face, as one feature.
    The points follow the geometry. Use the returned points as hole positions, spline points
    or inspection targets. spacing starts at the curve's start and leaves the rest at its end.
    For one point use nx_create_datum_point."""
    given = {
        "count": count, "spacing": spacing, "tolerance": tolerance, "span": span,
        "grid": grid, "u_span": u_span, "v_span": v_span,
    }  # fmt: skip
    allowed = {
        "count": ("count", "span"),
        "spacing": ("spacing",),
        "chord": ("tolerance",),
        "grid": ("grid", "u_span", "v_span"),
    }[method]
    for name, value in given.items():
        if value is not None and name not in allowed:
            fail("NX_INVALID_ARGUMENT", f"{name} does not apply to method {method}",
                 field=f"/{name}")  # fmt: skip
    for name in ("span", "u_span", "v_span"):
        _ordered(given[name], f"/{name}")
    if method == "grid":
        return _on_face(tx, on, args.required(grid, "/grid"), u_span, v_span)
    with tx.checks():
        obj = select.one(tx, on, "curve", "edge", field="/on")
        ends = curve.ends(tx, obj)
        total = measure.length(tx, obj)
        if method == "spacing":
            step: Any = args.required(spacing, "/spacing")
            _fits(float(step), total)
    closed = geom.dist(*ends) <= modeling_curves.limit(tx, *ends)
    kinds = tx.nx.Features.PointSetBuilder
    how = {
        "count": "EqualArcLength",
        "spacing": "IncrementalArcLength",
        "chord": "ChordalTolerance",
    }
    with builders.build(
        tx, tx.part.Features.CreatePointSetBuilder, tx.nx.Features.PointSet.Null
    ) as b:
        b.Type = kinds.Types.CurvePoints
        b.CurvePointsBy = getattr(kinds.CurvePointsType, how[method])
        b.Associative = True
        b.DistanceTolerance = units.part_tolerance(tx)
        b.AngleTolerance = 0.5
        builders.curve_section(tx, [obj], start=ends[0], into=b.SingleCurveOrEdgeCollector)
        if method == "count":
            low, high = span or (0.0, 100.0)
            expr.drive(b.NumberOfPointsExpression, count, integer=True)
            expr.drive(b.StartPercentage, float(low))
            expr.drive(b.EndPercentage, float(high))
        elif method == "spacing":
            expr.drive(b.ArcLength, spacing)
        else:
            expr.drive(b.ChordalTolerance, tolerance)
        feature = b.commit()
    data, places = _points(tx, feature)
    limit = modeling_curves.limit(tx, *places)
    worst = max(curve.point_distance(tx, obj, p)[0] for p in places)
    readback.expect(worst <= limit, "on_curve", "A point lies off the curve", gap=worst)
    if method == "chord":
        most_off: Any = args.required(tolerance, "/tolerance")
        _chords(tx, obj, places, float(most_off), limit)
        return data
    steps = _steps(tx, obj, places, total, closed)
    data["spacing"] = steps[0]
    band = max(limit, SPACING_REL * total)
    if method == "count":
        wanted = int(args.required(count, "/count"))
        readback.expect(len(places) == wanted, "count", f"NX made {len(places)} points",
                        expected=wanted)  # fmt: skip
        low, high = span or (0.0, 100.0)
        whole = closed and high - low >= 100.0
        goals = [total * (high - low) / 100.0 / (wanted - 1)]
        if whole:  # a closed curve: the last point may stop one step before the seam
            goals.append(total / wanted)
            if geom.dist(places[0], places[-1]) <= limit:
                tx.warn("NX_NOTE", f"The curve is closed: the first and last point coincide, so "
                        f"{wanted - 1} places are distinct; give count {wanted + 1} for "
                        f"{wanted}")  # fmt: skip
    else:
        goals = [float(step)]
        most = math.floor(total / goals[0] * (1.0 + LENGTH_REL)) + 1
        readback.expect(most - 1 <= len(places) <= most, "count", f"NX made {len(places)} points",
                        expected=most)  # fmt: skip
    readback.expect(
        any(all(abs(s - g) <= band for s in steps) for g in goals),
        "spacing",
        "The points are not evenly spaced as asked",
        spacings=steps[:20],
        expected=goals[0],
    )
    return data


def _on_face(tx, on, grid, u_span, v_span) -> PointSetData:
    """The ``grid`` method: a U by V pattern on one face."""
    sizes = [int(n) for n in grid]
    if min(sizes) < 1 or math.prod(sizes) > MAX_POINTS or math.prod(sizes) < 2:
        fail("NX_INVALID_ARGUMENT", f"A grid has 2 to {MAX_POINTS} points", field="/grid")
    with tx.checks():
        face = select.one(tx, on, "face", field="/on")
    kinds = tx.nx.Features.PointSetBuilder
    with builders.build(
        tx, tx.part.Features.CreatePointSetBuilder, tx.nx.Features.PointSet.Null
    ) as b:
        b.Type = kinds.Types.FacePoints
        b.FacePointsBy = kinds.FacePointsType.Pattern
        b.Associative = True
        b.SingleFaceObject.Value = face
        expr.drive(b.NumberOfPointsInUDirectionExpression, grid[0], integer=True)
        expr.drive(b.NumberOfPointsInVDirectionExpression, grid[1], integer=True)
        b.PatternLimitsBy = kinds.PatternLimitsType.Percentages
        for name, span in (("U", u_span), ("V", v_span)):
            low, high = span or (0.0, 100.0)
            expr.drive(getattr(b, f"PatternLimitsStarting{name}Value"), float(low))
            expr.drive(getattr(b, f"PatternLimitsEnding{name}Value"), float(high))
        feature = b.commit()
    data, places = _points(tx, feature)
    limit = modeling_curves.limit(tx, *places)
    off = [i for i, p in enumerate(places) if curve.point_distance(tx, face, p)[0] > limit]
    readback.expect(len(off) < len(places), "on_face", "No point lies on the face")
    readback.expect(
        len(places) <= math.prod(sizes), "count", f"NX made {len(places)} points", expected=sizes
    )
    if off:
        tx.warn("NX_NOTE", f"{len(off)} grid points lie outside the face's boundary (in a hole or "
                f"beyond a trimmed edge), the first is points[{off[0]}]")  # fmt: skip
    if len(places) < math.prod(sizes):
        tx.warn("NX_NOTE", f"NX left out {math.prod(sizes) - len(places)} grid points (outside "
                "the face, or on a closed face's seam)")  # fmt: skip
    return data


def _ordered(span, field) -> None:
    if span is not None and not float(span[0]) < float(span[1]):
        fail("NX_INVALID_ARGUMENT", "Give [from, to] with from below to", field=field)


def _fits(step: float, total: float) -> None:
    """Refuse a spacing longer than the curve, or one that gives too many points."""
    if step > total * (1.0 + LENGTH_REL):
        fail("NX_INVALID_ARGUMENT", f"The spacing is longer than the curve ({total:.6g})",
             field="/spacing", details={"length": total})  # fmt: skip
    if total / step + 1 > MAX_POINTS:
        fail("NX_INVALID_ARGUMENT", f"This spacing gives over {MAX_POINTS} points",
             field="/spacing", details={"length": total})  # fmt: skip


def _points(tx, feature) -> tuple[PointSetData, list[list[float]]]:
    points = list(feature.GetPoints())
    readback.expect(bool(points), "points", "NX made no point")
    places = [geom.xyz(p.Coordinates) for p in points]
    rows: list[PointRow] = [
        {"point": tx.ref(p, kind="point"), "position": modeling_curves.clean(at)}
        for p, at in zip(points[:MAX_ROWS], places, strict=False)
    ]
    if len(points) > MAX_ROWS:
        tx.warn("NX_NOTE", f"points lists the first {MAX_ROWS} of {len(points)}")
    return {
        "feature": tx.ref(feature, kind="feature"),
        "points": rows,
        "count": len(points),
    }, places


def _steps(tx, obj, places, total, closed) -> list[float]:
    """Arc lengths between neighbouring points, from a table along the curve."""
    with curve.evaluator(tx, obj) as e:
        table = modeling_curves.ArcTable(e)
        levels = [table.share(e.fraction(p)) * total for p in places]
    steps = [abs(b - a) for a, b in zip(levels, levels[1:], strict=False)]
    if closed:  # across the seam the short way round
        steps = [min(s, total - s) if len(places) > 2 else s for s in steps]
        steps = [total if s < 1e-9 * total and len(places) == 2 else s for s in steps]
    return steps or [0.0]


def _chords(tx, obj, places, tolerance, limit) -> None:
    """Between two neighbouring points the curve stays within ``tolerance`` of the chord."""
    readback.expect(len(places) >= 2, "count", "NX made one point")
    worst = 0.0
    with curve.evaluator(tx, obj) as e:
        parts = [e.fraction(p) for p in places]
        for i in range(len(places) - 1):
            tx.checkpoint()
            a, b = parts[i], parts[i + 1]
            if abs(b - a) > 0.5 and i == len(places) - 2 and abs(b) < 1e-6:
                b = 1.0  # a closed curve's last point sits on the seam
            chord = geom.sub(places[i + 1], places[i])
            size = geom.norm(chord)
            for k in range(1, 8):
                p = e.at(a + (b - a) * k / 8)[0]
                gap = geom.dist(p, places[i])
                if size > limit:
                    gap = geom.norm(geom.cross(geom.sub(p, places[i]), chord)) / size
                worst = max(worst, gap)
    readback.expect(worst <= 1.05 * tolerance + limit, "chord", "The curve leaves its chords by "
                    "more than the tolerance", worst=worst, tolerance=tolerance)  # fmt: skip
