"""Fit Surface: a plane, cylinder, cone, sphere or freeform sheet fitted through points.

Measured on NX 2406:

- ``CreateFitSurfaceBuilder`` needs ``solid_modeling`` and its option setters the advanced
  freeform license (``nx_freeform_2``); the degree and patch setters of ``Parameterization``
  ask for ``studio_free_form`` too, so they are only used when asked for.
- ``TargetObjects`` takes a point set feature or a group of points, not loose points: point
  refs are first put in a new group (``BasePart.CreateGatewayGroupBuilder``, ``ActionType``
  0). ``TargetOption`` Object fits the whole target.
- ``IsRadius`` with ``RadiusValue`` fixes a cylinder's or sphere's radius,
  ``IsConstrained`` with ``VectorConstraint`` a plane's normal or an axis. ``IsClosed`` is
  true by default (a whole cylinder or sphere).

Read back: the face's type and size, the constraints, and every point's distance to it (NX
reports no deviation).
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Direction, Doc, FeatureRef, Items, Length, Point3, Range, RefTo, Vec3
from nx_mcp.domains.freeform import common, surface_loops
from nx_mcp.domains.freeform import curves_common as cc
from nx_mcp.kit import args, builders, curve, expr, geom, licenses, readback, select, units

PointRef = Annotated[str, RefTo("point", doc="Point 'pt:5'")]
Shape = Literal["freeform", "plane", "cylinder", "cone", "sphere"]
TYPES = {"freeform": "Fitfreeform", "plane": "Fitplane", "cylinder": "Fitcylinder",
         "cone": "Fitcone", "sphere": "Fitsphere"}  # fmt: skip
CODES = {"plane": readback.PLANE, "cylinder": readback.CYLINDER, "cone": readback.CONE,
         "sphere": readback.SPHERE}  # fmt: skip
MIN_POINTS = {"plane": 3, "sphere": 4, "cylinder": 5, "cone": 6}
DEGREE, PATCHES = 5, 1  # NX's default parameterization, in u and v
MAX_POINTS = 5000
GROUP_NAME = "FIT_SURFACE_POINTS"
CLOSED = ("cylinder", "cone", "sphere")


class FitSurfaceData(common.SheetData):
    shape: str
    points: int  # points fitted
    max_deviation: float  # largest distance of a point from the surface
    mean_deviation: float


class FitSurfaceFacts(FitSurfaceData, total=False):
    normal: Vec3  # plane
    axis: Vec3  # cylinder, cone
    center: Point3  # sphere; cylinder, cone: a point on the axis
    radius: float  # cylinder, sphere


def _check(shape, radius, direction, closed, degree, patches) -> None:
    for name, value, shapes in (
        ("radius", radius, ("cylinder", "sphere")),
        ("direction", direction, ("plane", "cylinder", "cone")),
        ("closed", closed, CLOSED),
        ("degree", degree, ("freeform",)),
        ("patches", patches, ("freeform",)),
    ):
        if value is not None and shape not in shapes:
            fail("NX_INVALID_ARGUMENT", f"{name} applies to {', '.join(shapes)}",
                 field=f"/{name}")  # fmt: skip
    if radius is not None and not float(radius) > 0:
        fail("NX_INVALID_ARGUMENT", "radius must be positive", field="/radius")


def _spread(tx, shape, coords, field) -> None:
    """The points can carry the shape: enough of them, off one line (and one plane)."""
    count = len(coords)
    need = MIN_POINTS.get(shape, 0)
    if count < need:
        fail("NX_INVALID_ARGUMENT", f"A {shape} needs at least {need} points, got {count}",
             field=field)  # fmt: skip
    _origin, normal, deviation = surface_loops.plane_fit(coords)
    if normal is None:
        fail("NX_INVALID_ARGUMENT", "The points lie on one line: no surface fits them",
             field=field)  # fmt: skip
    if shape in CLOSED and deviation <= units.part_tolerance(tx):
        fail("NX_INVALID_ARGUMENT", f"The points lie in one plane: no {shape} fits them",
             field=field, hint='Send shape "plane", or points spread over the surface')  # fmt: skip


def _group(tx, points):
    with builders.build(tx, tx.part.CreateGatewayGroupBuilder, None) as g:
        g.ActionType = 0  # create a new group
        g.GroupName = GROUP_NAME
        g.UniqueMembershipOption = False  # the points may already be in an imported group
        g.ObjectsInGroup.Add(points)
        group = g.commit()
    readback.expect(group is not None, "group", "NX made no group of the points")
    return group


def _facts(tx, shape, faces, radius, axis) -> dict:
    """The fitted face's own data; its type and the asked constraints are checked."""
    if shape == "freeform":
        return {}
    frame = readback.face_frame(tx, faces[0]) or {"type": None}
    readback.expect(frame["type"] == CODES[shape], "shape", f"NX built no {shape}",
                    type=frame["type"])  # fmt: skip
    if axis is not None:
        readback.expect_parallel(frame["dir"], axis, "direction", tol=1e-4)
    if shape == "plane":
        return {"normal": cc.clean(frame["dir"])}
    out = {"center": cc.clean(frame["point"])}
    if shape != "sphere":
        out["axis"] = cc.clean(frame["dir"])
    if shape != "cone":
        out["radius"] = frame["radius"]
        if radius is not None:
            readback.expect_close(frame["radius"], float(radius), "radius",
                                  tol=cc.gap_tolerance(tx))  # fmt: skip
    return out


@tool(
    effect="model",
    label="Create fit surface",
    summary="Fit a {shape} surface through points",
    keywords=(
        "fit surface",
        "surface from points",
        "point cloud to surface",
        "reverse engineering",
        "best fit plane",
        "best fit cylinder",
        "scan points",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"shape": "cylinder", "point_set": "f:12"},
)
def nx_create_fit_surface(
    tx: Tx,
    *,
    shape: Shape,
    points: Annotated[list[PointRef], Items(3, MAX_POINTS), Doc("Points to fit; or point_set")]
    | None = None,
    point_set: Annotated[FeatureRef, Doc("A feature of nx_create_point_set; or points")]
    | None = None,
    radius: Annotated[Length, Doc("cylinder, sphere: fix the radius")] | None = None,
    direction: Annotated[Direction, Doc("Fix the plane's normal, or the axis")] | None = None,
    closed: Annotated[
        bool,
        Doc("cylinder, cone, sphere: whole (default), else a patch past the points"),
    ]
    | None = None,
    degree: Annotated[int, Range(ge=1, le=24), Doc("freeform: u and v degree; default 5")]
    | None = None,
    patches: Annotated[int, Range(ge=1, le=100), Doc("freeform: u and v patches; default 1")]
    | None = None,
) -> FitSurfaceFacts:
    """Fit a sheet through measured points by least squares: a plane, cylinder, cone, sphere
    or freeform surface. Give point refs (e.g. of nx_import_points; put in a new group) or
    a point set feature. A freeform fit needs (degree + patches) squared points or
    more. Check max/mean_deviation (point to surface): a best fit always
    succeeds. A curve through points: nx_create_fit_curve."""
    source = args.exactly_one(points=points, point_set=point_set)
    _check(shape, radius, direction, closed, degree, patches)
    with tx.checks():
        if source == "points":
            refs = args.distinct("/points", points or [], "points")
            found = [select.one(tx, r, "point", field=f"/points/{i}") for i, r in enumerate(refs)]
            target = None
        else:
            target = select.one(tx, point_set, "feature", field="/point_set")
            if not hasattr(target, "GetPoints"):
                fail("NX_WRONG_KIND", "point_set must be a point set feature", field="/point_set",
                     hint="Make one with nx_create_point_set, or give points")  # fmt: skip
            with native(default="NX_ERROR"):
                found = list(target.GetPoints())
        with native(default="NX_ERROR"):
            coords = [geom.xyz(p.Coordinates) for p in found]
        if shape == "freeform":
            poles = ((degree or DEGREE) + (patches or PATCHES)) ** 2
            if len(coords) < poles:
                fail("NX_INVALID_ARGUMENT", f"A freeform fit of degree {degree or DEGREE} needs "
                     f"at least {poles} points, got {len(coords)}", field=f"/{source}",
                     hint="Send a lower degree, fewer patches or more points")  # fmt: skip
        _spread(tx, shape, coords, f"/{source}")
        axis = None if direction is None else select.direction(tx, direction, "/direction")
    if target is None:
        target = _group(tx, found)
    F = tx.nx.Features.FitSurfaceBuilder
    needed = ["solid_modeling", "nx_freeform_2"]
    if degree is not None or patches is not None:
        needed.append("studio_free_form")
    with (
        licenses.attempt(tx, needed, every=True),
        builders.build(tx, tx.part.Features.CreateFitSurfaceBuilder, None) as b,
    ):
        b.Type = getattr(F.Types, TYPES[shape])
        b.TargetOption = F.TargetType.Object
        b.TargetObjects.Add(target)
        b.BodyTypePreference = F.BodyType.Sheet
        if shape in CLOSED:
            b.IsClosed = closed is not False
        if radius is not None:
            b.IsRadius = True
            expr.drive(b.RadiusValue, radius)
        if axis is not None:
            b.IsConstrained = True
            b.VectorConstraint = builders.direction(tx, axis)
        if degree is not None:
            b.Parameterization.UDegree = b.Parameterization.VDegree = int(degree)
        if patches is not None:
            b.Parameterization.UPatches = b.Parameterization.VPatches = int(patches)
        feature = b.commit()
    bodies = common.feature_bodies(feature)
    out = common.result_of(tx, feature, bodies)
    readback.expect(out["sheet"], "sheet", "NX built a solid, not a sheet")
    known = _facts(tx, shape, [f for x in bodies for f in x.GetFaces()], radius, axis)
    gaps = []
    for i, p in enumerate(coords):
        if i % 100 == 0:
            tx.checkpoint()
        gaps.append(min(curve.point_distance(tx, x, p)[0] for x in bodies))
    return {**out, "shape": shape, "points": len(coords), "max_deviation": max(gaps),
            "mean_deviation": sum(gaps) / len(gaps), **known}  # fmt: skip
