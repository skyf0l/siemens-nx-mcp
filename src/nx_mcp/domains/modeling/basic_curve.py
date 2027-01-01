"""Associative basic curves: a line, an arc through three points, a circle.

NX's Line and Arc/Circle features (``CreateAssociativeLineBuilder`` and
``CreateAssociativeArcBuilder`` of ``BaseFeatures``). A point given by a ref or as a
place on a curve goes in as a smart point, so the curve follows it; coordinates stay put.
The typed ``Null`` picks the factory overload that makes a feature.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Direction, Doc, Length, Percent, Point3, Range, RefTo, forbid_extra
from nx_mcp.domains.modeling import common
from nx_mcp.kit import args, builders, curve, expr, geom, modeling_curves, readback, result, select


class PlaceOnCurve(TypedDict):
    curve: Annotated[str, RefTo("curve", "edge")]
    percent: Annotated[Percent, Range(ge=0, le=100)]


forbid_extra(PlaceOnCurve)

Spot = Point3 | Annotated[str, RefTo("point")] | PlaceOnCurve


class BasicCurveData(TypedDict, total=False):
    feature: result.Row
    curve: result.Row
    length: float  # part units
    start: Point3
    end: Point3
    center: Point3  # arc and circle
    radius: float  # arc and circle, part units
    normal: Annotated[list[float], Doc("arc and circle: unit normal of their plane")]


FIELDS = {
    "line": ("start", "end"),
    "arc": ("start", "through", "end"),
    "circle": ("center", "radius", "normal"),
}


@tool(
    effect="model",
    label="Create basic curve",
    summary={
        "line": "Line from {start} to {end}",
        "arc": "Arc through {through}",
        "circle": "Circle r {radius}",
    },
    keywords=(
        "associative line",
        "3d line",
        "arc through three points",
        "circle in space",
        "line between points",
        "basic curve",
        "wireframe",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="shape",
    required_by={
        "line": ("start", "end"),
        "arc": ("start", "through", "end"),
        "circle": ("center", "radius"),
    },
    cost="light",
    previewable=True,
    invalidates="deleted",
    example={"shape": "line", "start": [0, 0, 0], "end": {"curve": "e:4", "percent": 50}},
)
def nx_create_basic_curve(
    tx: Tx,
    *,
    shape: Literal["line", "arc", "circle"],
    start: Annotated[Spot, Doc("[x, y, z], a point ref, or a place on a curve or edge")]
    | None = None,
    through: Annotated[Spot, Doc("arc: a point on it between start and end")] | None = None,
    end: Annotated[Spot, Doc("As start")] | None = None,
    center: Annotated[Spot, Doc("circle: as start")] | None = None,
    radius: Annotated[Length, Range(gt=0), Doc("circle radius")] | None = None,
    normal: Annotated[Direction, Doc("circle: normal of its plane (default z)")] | None = None,
) -> BasicCurveData:
    """Create one 3D line, arc or circle outside a sketch, as an associative curve feature.
    It follows the points and curves its places refer to; plain coordinates stay fixed.
    Use it for sweep paths, trim curves and axes; for a closed profile use a sketch, for a
    path through many points nx_create_spline (degree 1 gives a polyline)."""
    given = {"start": start, "through": through, "end": end, "center": center,
             "radius": radius, "normal": normal}  # fmt: skip
    for name, value in given.items():
        if value is not None and name not in FIELDS[shape]:
            fail("NX_INVALID_ARGUMENT", f"{name} does not apply to a {shape}", field=f"/{name}")
        if value is None and name in FIELDS[shape] and name != "normal":
            fail("NX_INVALID_ARGUMENT", f"A {shape} needs {name}", field=f"/{name}")
    with tx.checks():
        places = {k: _Place(tx, given[k], f"/{k}") for k in FIELDS[shape]
                  if k not in ("radius", "normal")}  # fmt: skip
        z = [0.0, 0.0, 1.0]
        if normal is not None:
            z = select.direction(tx, common.principal(normal), "/normal")
        at = {k: p.at for k, p in places.items()}
        if shape == "line":
            _apart(tx, at["start"], at["end"], "/end")
        elif shape == "arc":
            _apart(tx, at["start"], at["through"], "/through")
            _apart(tx, at["through"], at["end"], "/end")
            _apart(tx, at["start"], at["end"], "/end")
            geom.plane_through([at["start"], at["through"], at["end"]], "/through")
    if shape == "line":
        return _line(tx, places)
    if shape == "arc":
        return _arc(tx, places)
    return _circle(tx, places["center"], args.required(radius, "/radius"), z)


class _Place:
    """A curve's input point: where it is now, and the smart point NX gets."""

    def __init__(self, tx, value, field):
        self.tx, self.value = tx, value
        self.obj = None
        if isinstance(value, str):
            self.obj = select.one(tx, value, "point", field=field)
            self.at = geom.xyz(self.obj.Coordinates)
        elif isinstance(value, dict):
            self.obj = select.one(tx, value["curve"], "curve", "edge", field=f"{field}/curve")
            self.at = modeling_curves.at_percent(tx, self.obj, value["percent"])
        else:
            self.at = args.vec3(value, field)

    def smart(self):
        """The smart point: it follows the referenced point or curve."""
        tx, part = self.tx, self.tx.part
        if self.obj is None:
            return builders.point(tx, self.at)
        update = tx.nx.SmartObject.UpdateOption.WithinModeling
        if isinstance(self.value, str):
            return part.Points.CreatePoint(self.obj, tx.nx.Xform.Null, update)
        scalar = part.Scalars.CreateScalar(
            float(self.value["percent"]), tx.nx.Scalar.DimensionalityType.NotSet, update
        )
        where = tx.nx.PointCollection.PointOnCurveLocationOption.PercentArcLength
        return part.Points.CreatePoint(self.obj, scalar, where, None, update)


def _apart(tx, a, b, field) -> None:
    if geom.dist(a, b) <= modeling_curves.limit(tx, a, b):
        fail("NX_INVALID_ARGUMENT", "Two points of the curve coincide", field=field,
             details={"point": modeling_curves.clean(a)})  # fmt: skip


def _one(tx, feature):
    """The one curve of the committed feature."""
    found = modeling_curves.made(feature)
    readback.expect(len(found) == 1, "curves", f"NX built {len(found)} curves, not 1")
    return found[0]


def _data(tx, feature, obj, start, end) -> BasicCurveData:
    """The result row, its ends in the order asked for (NX may run the curve either way)."""
    row = modeling_curves.row(tx, obj)
    a, b = row["start"], row["end"]
    if geom.dist(a, end) + geom.dist(b, start) < geom.dist(a, start) + geom.dist(b, end):
        a, b = b, a
    limit = modeling_curves.limit(tx, a, b, start, end)
    readback.expect_close(a, start, "start", tol=limit)
    readback.expect_close(b, end, "end", tol=limit)
    return {
        "feature": tx.ref(feature, kind="feature"),
        "curve": row["curve"],
        "length": row["length"],
        "start": a,
        "end": b,
    }


def _line(tx, places) -> BasicCurveData:
    kinds = tx.nx.Features.AssociativeLineBuilder
    limits = tx.nx.GeometricUtilities.CurveExtendData.LimitOptions
    factory = tx.part.BaseFeatures.CreateAssociativeLineBuilder
    with builders.build(tx, factory, tx.nx.Features.AssociativeLine.Null) as b:
        b.Associative = True
        b.StartPointOptions = kinds.StartOption.Point
        b.StartPoint.Value = places["start"].smart()
        b.EndPointOptions = kinds.EndOption.Point
        b.EndPoint.Value = places["end"].smart()
        b.Limits.StartLimit.LimitOption = limits.AtPoint
        b.Limits.EndLimit.LimitOption = limits.AtPoint
        feature = b.commit()
    obj = _one(tx, feature)
    start, end = places["start"].at, places["end"].at
    data = _data(tx, feature, obj, start, end)
    readback.expect_close(
        data["length"], geom.dist(start, end), "length", tol=modeling_curves.limit(tx, start, end)
    )
    return data


def _arc(tx, places) -> BasicCurveData:
    kinds = tx.nx.Features.AssociativeArcBuilder
    factory = tx.part.BaseFeatures.CreateAssociativeArcBuilder
    with builders.build(tx, factory, tx.nx.Features.AssociativeArc.Null) as b:
        b.Associative = True
        b.Type = kinds.Types.ThreePointArc
        b.StartPointOptions = kinds.StartOption.Point
        b.StartPoint.Value = places["start"].smart()
        b.MidPointOptions = kinds.MidOption.Point
        b.MidPoint.Value = places["through"].smart()
        b.EndPointOptions = kinds.EndOption.Point
        b.EndPoint.Value = places["end"].smart()
        b.Limits.FullCircle = False
        feature = b.commit()
    obj = _one(tx, feature)
    start, through, end = (places[k].at for k in ("start", "through", "end"))
    center, radius, z = circle_through(start, through, end)
    data = _data(tx, feature, obj, start, end)
    limit = modeling_curves.limit(tx, center, start, end)
    gap = curve.point_distance(tx, obj, through)[0]
    readback.expect(gap <= limit, "through", "The arc misses its middle point", gap=gap)
    _round(tx, obj, center, radius, z, limit)
    x = geom.unit(geom.sub(start, center))
    out = geom.sub(end, center)
    angle = math.atan2(geom.dot(out, geom.cross(z, x)), geom.dot(out, x)) % (2 * math.pi)
    readback.expect_close(data["length"], radius * angle, "length", tol=2 * limit)
    return {**data, "center": modeling_curves.clean(center), "radius": radius,
            "normal": modeling_curves.clean(z)}  # fmt: skip


def _circle(tx, place, radius, z) -> BasicCurveData:
    kinds = tx.nx.Features.AssociativeArcBuilder
    lock = tx.nx.GeometricUtilities.SupportPlaneData.LockPlaneStatus
    factory = tx.part.BaseFeatures.CreateAssociativeArcBuilder
    with builders.build(tx, factory, tx.nx.Features.AssociativeArc.Null) as b:
        b.Associative = True
        b.Type = kinds.Types.ArcFromCenter
        b.CenterPoint.Value = place.smart()
        b.EndPointOptions = kinds.EndOption.Radius
        expr.drive(b.Radius, radius)
        b.SupportPlaneData.SupportPlaneLockStatus = lock.CenterPointDirection
        b.CenterRadiusLockedPlaneDirection = tx.nx.Vector3d(*(float(v) for v in z))
        b.Limits.FullCircle = True
        feature = b.commit()
    obj = _one(tx, feature)
    r = float(radius)
    limit = modeling_curves.limit(tx, place.at, [r])
    _round(tx, obj, place.at, r, z, limit)
    row = modeling_curves.row(tx, obj)
    readback.expect(row["closed"], "closed", "NX built an open arc")
    readback.expect_close(row["length"], 2 * math.pi * r, "length", tol=2 * math.pi * limit)
    return {
        "feature": tx.ref(feature, kind="feature"),
        "curve": row["curve"],
        "length": row["length"],
        "start": row["start"],
        "end": row["end"],
        "center": modeling_curves.clean(place.at),
        "radius": r,
        "normal": modeling_curves.clean(z),
    }


def _round(tx, obj, center, radius, z, limit) -> None:
    """Every sample point lies ``radius`` from ``center``, in the plane across ``z``."""
    spokes = [geom.sub(p, center) for p in modeling_curves.samples(tx, obj)]
    off = max(abs(geom.norm(s) - radius) for s in spokes)
    readback.expect(off <= limit, "radius", "The curve is not on the asked circle", off_by=off)
    lift = max(abs(geom.dot(s, z)) for s in spokes)
    readback.expect(lift <= limit, "plane", "The curve leaves its plane", off_by=lift)


def circle_through(a, b, c):
    """``(center, radius, unit normal)`` of the circle through three points; going from
    ``a`` through ``b`` to ``c`` turns right-handed about the normal."""
    u, v = geom.sub(b, a), geom.sub(c, a)
    w = geom.cross(u, v)
    span = geom.dot(w, w)
    to = geom.add(
        geom.scale(geom.cross(w, u), geom.dot(v, v)), geom.scale(geom.cross(v, w), geom.dot(u, u))
    )
    offset = geom.scale(to, 1.0 / (2.0 * span))
    return geom.add(a, offset), geom.norm(offset), geom.unit(w)
