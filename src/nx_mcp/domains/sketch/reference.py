"""Outlines of bodies and piercing points of curves as associative sketch geometry.

``nx_create_sketch_projection`` brings edges, curves and face sections into a sketch. Two
things it cannot make: the outline (silhouette) of a body seen along the sketch normal,
whose round sides have no edge to project, and the point where an edge or curve passes
through the sketch plane (the point a section is tied to its path by).
"""

from __future__ import annotations

import itertools
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Point2, RefTo, SketchRef
from nx_mcp.domains.sketch import common, undo
from nx_mcp.domains.sketch.common import CurveRow
from nx_mcp.domains.sketch.operations import _project
from nx_mcp.kit import builders, geom, measure, model, readback, result, select, units
from nx_mcp.kit import curve as kcurve
from nx_mcp.kit import sketch as ksketch

SAMPLES = 16
STEPS = 200  # where a curve is looked at for a crossing of the plane

restorer("nx_create_sketch_reference")(undo.restore)


class ReferenceData(TypedDict, total=False):
    sketch: result.Row
    feature: result.Row
    shadow: Annotated[result.Row, Doc("outline: the hidden Shadow Curve feature it projects")]
    curves: Annotated[list[CurveRow], Doc("outline: its curves")]
    bounds: Annotated[list[Point2], Doc("outline: [low, high], sketch-local")]
    point: Annotated[result.Row, Doc("piercing_point: the sketch point")]
    at: Annotated[Point2, Doc("piercing_point: where it is")]


def _box(f, low, high) -> tuple[list, list]:
    """The sketch-local rectangle around an absolute box seen along the sketch normal."""
    corners = [ksketch.to_local(f, list(p)) for p in itertools.product(*zip(low, high, strict=True))]  # fmt: skip
    return [min(c[k] for c in corners) for k in (0, 1)], [max(c[k] for c in corners) for k in (0, 1)]  # fmt: skip


def _square_on(f) -> bool:
    """The sketch axes run along the absolute axes: the box's rectangle is then the extent of
    the outline itself, not only a limit on it."""
    return all(
        any(abs(abs(v) - 1.0) <= 1e-9 for v in f[name]) for name in ("x_axis", "y_axis", "normal")
    )


def _shadow(tx, sketch, body):
    """A hidden Shadow Curve feature before the sketch in the history: the body's outline on
    the sketch plane (module docstring). The sketch is left as active as it was."""
    part, nx = tx.part, tx.nx
    f = ksketch.frame(sketch)
    was = getattr(part, "CurrentFeature", None)
    active = ksketch.same(tx.session.ActiveSketch, sketch)
    if active:
        sketch.Deactivate(nx.Sketch.ViewReorient.FalseValue, nx.Sketch.UpdateLevel.Model)
    kinds = nx.Features.ShadowCurveBuilder
    factory = part.Features.CurveFeatureCollection.CreateShadowCurveBuilder
    with builders.build(tx, factory, nx.Features.ShadowCurve.Null) as b:
        b.LightSourceType = kinds.LightSourceTypes.Vector
        b.MaskType = kinds.MaskTypes.Bodies
        b.CurveLocationType = kinds.CurveLocationTypes.ShadowonPlane
        builders.fill(
            tx, b.MaskingBodies, [body], "Body", sheets=bool(getattr(body, "IsSheetBody", False))
        )
        along = builders.direction(tx, geom.scale(f["normal"], -1.0), f["origin"], "/sketch")
        b.RayDirection = along
        b.BeamDirection = along
        plane = part.Planes.CreatePlane(
            nx.Point3d(*f["origin"]),
            nx.Vector3d(*f["normal"]),
            nx.SmartObject.UpdateOption.WithinModeling,
        )
        plane.Evaluate()
        b.CurveLocationPlane = plane
        fit = b.CurveSettings.CurveFitData
        fit.Tolerance = units.part_tolerance(tx, 0.01)
        fit.AngleTolerance = 0.5
        with common.rejected_inputs("NX cannot outline this body on the sketch plane", field="/object"):  # fmt: skip
            shadow = b.CommitFeature()
    with common.rejected_inputs(
        "The body is newer than the sketch, which can only show what comes before it",
        code="NX_DEPENDENCY_ORDER",
        field="/object",
    ):
        part.Features.ReorderFeature(
            [shadow], sketch.Feature, nx.Features.FeatureCollection.ReorderType.Before
        )
    model.update(tx)
    now = getattr(part, "CurrentFeature", None)
    if was is not None and now is not None and int(now.Tag) != int(was.Tag):
        with native(default="NX_BUILD_FAILED"):  # the move made another feature current
            was.MakeCurrentFeature()
        model.update(tx)
    curves = list(shadow.GetEntities())
    readback.expect(bool(curves), "outline_created", "NX made no outline curves")
    tx.session.DisplayManager.BlankObjects(curves)  # they lie under the sketch's own
    if active:
        sketch.Activate(nx.Sketch.ViewReorient.FalseValue)
    return shadow


def _pierce(tx, sk, obj):
    with builders.build(
        tx,
        tx.part.Sketches.CreateIntersectionPointBuilder,
        tx.nx.SketchIntersectionPoint.Null,
    ) as b:
        builders.curve_section(tx, [obj], into=b.Rail)
        b.Associative = True
        with common.rejected_inputs("NX finds no crossing with the sketch plane", field="/object"):
            b.UpdateData()
            return b.CommitFeature()


def _crossings(tx, f, obj, tol) -> int:
    """How often a curve meets the sketch plane; 0 when it only stays on one side."""
    with kcurve.evaluator(tx, obj) as e:
        heights = [ksketch.height(f, e.at(k / STEPS)[0]) for k in range(STEPS + 1)]
    sides = [0 if abs(h) <= tol else (1 if h > 0 else -1) for h in heights]
    if not any(sides):
        fail("NX_INVALID_ARGUMENT", "The curve lies in the sketch plane", field="/object",
             hint="Project it instead (nx_create_sketch_projection)")  # fmt: skip
    touches = sum(1 for k, s in enumerate(sides) if s == 0 and (k == 0 or sides[k - 1] != 0))
    return touches + sum(1 for a, b in itertools.pairwise(sides) if a * b < 0)


def _outline_data(tx, sk, body, made, data) -> None:
    f = sk.frame
    curves = [c for c in made if isinstance(c, tx.nx.Curve)]
    readback.expect(bool(curves), "outline_created", "NX made no outline curves")
    points = [
        kcurve.point_at(tx, c, k / SAMPLES) for c in curves for k in range(SAMPLES + 1)
    ]  # fmt: skip
    tol = 10 * units.part_tolerance(tx, 0.01)
    readback.expect(
        max(abs(ksketch.height(f, p)) for p in points) <= tol, "outline_in_plane"
    )  # fmt: skip
    flat = [ksketch.to_local(f, p) for p in points]
    low, high = ([fn(p[k] for p in flat) for k in (0, 1)] for fn in (min, max))
    exact = measure.wcs_is_absolute(tx)  # else NX's box may be larger: a limit only
    box = _box(f, *measure.bounds(tx, [body], exact=exact))
    size = max(1.0, geom.dist(*box))
    inside = all(low[k] >= box[0][k] - tol and high[k] <= box[1][k] + tol for k in (0, 1))
    readback.expect(inside, "outline_within_body", low=low, high=high, body=box)
    if exact and _square_on(f):  # sampled extremes of a round outline fall short by a little
        slack = tol + 0.02 * size
        reaches = all(low[k] <= box[0][k] + slack and high[k] >= box[1][k] - slack for k in (0, 1))
        readback.expect(reaches, "outline_covers_body", low=low, high=high, body=box)
    data["curves"] = [common.curve_row(tx, f, c) for c in curves]
    data["bounds"] = [(low[0], low[1]), (high[0], high[1])]


def _point_data(tx, sk, obj, made, data) -> None:
    points = [p for p in made if hasattr(p, "Coordinates")]
    readback.expect(len(points) == 1, "point_created", points=len(points))
    where = geom.xyz(points[0].Coordinates)
    tol = 10 * units.part_tolerance(tx, 0.01)
    readback.expect(abs(ksketch.height(sk.frame, where)) <= tol, "point_in_plane")
    foot, _tangent = kcurve.closest(tx, obj, where)
    readback.expect(geom.dist(foot, where) <= tol, "point_on_curve", gap=geom.dist(foot, where))
    at = ksketch.to_local(sk.frame, where)
    data["point"], data["at"] = tx.ref(points[0], "point"), (at[0], at[1])


@tool(
    effect="model",
    label="Add outline or piercing point",
    summary={
        "outline": "Outline of {object} in sketch {sketch}",
        "piercing_point": "Point where {object} passes through sketch {sketch}",
    },
    keywords=(
        "silhouette",
        "outline",
        "contour",
        "intersection point",
        "piercing point",
        "sketch reference",
    ),
    requires=("work_part",),
    display_bound=True,  # activates the sketch: NX 2406 faults outside the shown part
    variants="kind",
    cost="light",
    batchable=True,
    previewable=True,
    invalidates="deleted",
    example={"sketch": "s:3", "kind": "outline", "object": "b:2"},
)
def nx_create_sketch_reference(
    tx: Tx,
    *,
    sketch: SketchRef,
    kind: Literal["outline", "piercing_point"],
    object: Annotated[
        str, RefTo("body", "edge", "curve", doc="outline: a body; piercing_point: an edge or curve")
    ],
) -> ReferenceData:
    """Add a body's outline, or the point where a curve passes through the sketch plane.
    The outline is the body seen along the sketch normal; the body must be older than the
    sketch. Both follow the model. A curve that crosses the plane more than once is refused.
    Edges, curves and face sections: nx_create_sketch_projection."""
    tx.frame = "sketch_local"
    with tx.checks():
        pre = ksketch.Editing(tx, ksketch.resolve(tx, sketch), False)
        if kind == "outline":
            obj = select.one(tx, object, "body", field="/object")
        else:
            obj = select.one(tx, object, "edge", "curve", field="/object")
            if int(obj.Tag) in ksketch.tags(pre):
                fail("NX_INVALID_ARGUMENT", "The curve belongs to this sketch", field="/object")
            count = _crossings(tx, pre.frame, obj, units.part_tolerance(tx))
            if count != 1:
                fail(
                    "NX_INVALID_ARGUMENT",
                    "The curve does not reach the sketch plane" if not count else
                    f"The curve meets the sketch plane {count} times: which point is not said",
                    field="/object",
                    hint="Use a curve or edge that crosses the plane once",
                    details={"crossings": count},
                )  # fmt: skip
        ksketch.require_room(tx, pre, 1, "/sketch")
    shadow = None
    if kind == "outline":
        with ksketch.editing(tx, sketch):  # refuses beside another open sketch
            pass
        shadow = _shadow(tx, pre.sketch, obj)
    with ksketch.editing(tx, sketch) as sk:
        kept = undo.capture(tx, sk)
        before = ksketch.tags(sk)
        if shadow is not None:
            feature = _project(tx, sk, list(shadow.GetEntities()), "/object")
        else:
            feature = _pierce(tx, sk, obj)
        with native(default="NX_UPDATE_FAILED"):
            sk.sketch.Update()
        made = ksketch.new_geometry(sk, before)
        undo.note(tx, sk, kept, features=[feature], helpers=[shadow] if shadow else [])
        data: ReferenceData = {"sketch": tx.ref(sk.sketch, "sketch")}
        if feature is not None:
            data["feature"] = tx.ref(feature, "feature")
        if shadow is not None:
            data["shadow"] = tx.ref(shadow, "feature")
            ksketch.require_room(tx, sk, 0, "/object")
            _outline_data(tx, sk, obj, made, data)
        else:
            _point_data(tx, sk, obj, made, data)
        return data
