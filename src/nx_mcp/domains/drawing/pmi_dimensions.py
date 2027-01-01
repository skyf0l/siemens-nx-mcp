"""PMI dimensions: 3D dimensions on model edges, checked against the model.

The same measuring rules as the drawing dimensions (``dimensions``, ``dimension_kinds``),
without a view: the annotation plane takes the view's place, its x axis is "horizontal".

API facts used here (NX 2406 reference; their scenarios pass on NX 2406):

- ``part.Dimensions.CreatePmi*DimensionBuilder(null)`` need the ``geometric_tol`` license.
  They derive from the same base builders as the drafting ones, plus ``AssociatedObjects``
  (the edges the dimension applies to).
- A linear dimension's text plane decides what it measures, so a point-to-point dimension
  is only offered in a plane parallel to its two points: its value is then the true
  distance.
- ``CreatePmiHoleCalloutDimensionBuilder`` is marked as an internal API and
  ``CreateOrdinateDimensionBuilder`` commits placeholders on 2406 (see ``dimensions``): the
  hole callout and ordinate PMI are not offered.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, NamedTuple, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, EdgeRef, Point3
from nx_mcp.domains.drawing import dimension_kinds as more
from nx_mcp.domains.drawing import dimension_text
from nx_mcp.domains.drawing import dimensions as dims
from nx_mcp.domains.drawing import pmi_common as pmi
from nx_mcp.domains.drawing.common import associated, edge_facts, update
from nx_mcp.domains.drawing.pmi_common import PmiPlane
from nx_mcp.kit import args, builders, drawing, geom, licenses, readback, result, select
from nx_mcp.kit import units as unit_kit

LICENSE = ("geometric_tol",)
Kind = Literal[
    "linear", "horizontal", "vertical", "radius", "diameter", "angle", "thickness", "arc_length"
]
LINEAR = {"linear": "PointToPoint", "horizontal": "Horizontal", "vertical": "Vertical"}
RADIAL = {"radius": "Radial", "diameter": "Diametral"}
PAIRS = ("angle", "thickness")
FACTORIES = {
    **dict.fromkeys(LINEAR, "CreatePmiLinearDimensionBuilder"),
    **dict.fromkeys(RADIAL, "CreatePmiRadialDimensionBuilder"),
    "angle": "CreatePmiMinorAngularDimensionBuilder",
    "thickness": "CreatePmiThicknessDimensionBuilder",
    "arc_length": "CreatePmiCurveLengthDimensionBuilder",
}


class PmiDimensionData(TypedDict, total=False):
    dimension: result.Row
    kind: str
    value: float
    expected: Annotated[float, Doc("The same measure of the model")]
    text: Annotated[str, Doc("The value as NX shows it")]
    position: list[float]
    plane_normal: list[float]
    objects: list[result.Row]
    units: str


class Pick(NamedTuple):
    edge: object
    point: list[float]
    snap: str


class Measure(NamedTuple):
    picks: list[Pick]
    expected: float
    frame: pmi.Frame


def _edge(tx, ref, field):
    return select.resolve(tx, ref, "edge", field=field, work_part=True)


def _in_plane(vector, frame, field, what):
    """Refuse a direction that is not parallel to the annotation plane."""
    if abs(geom.dot(geom.unit(vector), frame[2])) > pmi.PARALLEL_TOL:
        fail(
            "NX_INVALID_ARGUMENT",
            f"{what} not parallel to the annotation plane",
            field=field,
            hint="Pick the plane (xy, xz, yz or a planar face) the measured geometry lies in",
        )


def _frame_holding(vector):
    """The first principal annotation plane parallel to ``vector``, else one built on it."""
    z = geom.unit(vector)
    for frame in pmi.FRAMES.values():
        if abs(geom.dot(z, frame[2])) <= pmi.PARALLEL_TOL:
            return frame
    return pmi.frame_along(geom.cross([0.0, 0.0, 1.0], z))


def _frame_with(kind, span):
    """The first principal annotation plane (xy, xz, yz) in which ``span`` has a ``kind``
    distance; xy when none has."""
    axis = 0 if kind == "horizontal" else 1
    for frame in pmi.FRAMES.values():
        if abs(geom.dot(span, frame[axis])) > geom.tol(span):
            return frame
    return pmi.FRAMES["xy"]


def _linear(tx, kind, first, second, plane) -> Measure:
    a = _edge(tx, first, "/first")
    if second is None:
        pa, pb = dims._ends(a, "/first")[:2]
        picks = [Pick(a, pa, "Start"), Pick(a, pb, "End")]
    else:
        b = _edge(tx, second, "/second")
        picks = [
            Pick(e, *dims._measured_point(tx, e, f)) for e, f in ((a, "/first"), (b, "/second"))
        ]
        pa, pb = picks[0].point, picks[1].point
    span = geom.sub(pb, pa)
    if geom.norm(span) <= geom.tol(pa, pb):
        fail("NX_INVALID_ARGUMENT", "The two measured points coincide",
             field="/second" if second else "/first",
             hint="An edge counts at its start point, a full circle at its centre")  # fmt: skip
    if plane is not None:
        frame = pmi.frame_of(tx, plane)
    else:
        frame = _frame_holding(span) if kind == "linear" else _frame_with(kind, span)
    if kind == "linear":
        _in_plane(span, frame, "/plane", "The measured points are")
        return Measure(picks, geom.norm(span), frame)
    expected = abs(geom.dot(span, frame[0 if kind == "horizontal" else 1]))
    if expected <= geom.tol(pa, pb):
        fail("NX_INVALID_ARGUMENT", f"The measured points have no {kind} distance in this plane",
             field="/plane", hint="horizontal runs along the plane's text direction: x in xy "
             "and xz, y in yz; vertical along y in xy, z in xz and yz")  # fmt: skip
    return Measure(picks, expected, frame)


def _arc(tx, kind, first, plane) -> Measure:
    edge = _edge(tx, first, "/first")
    found = edge_facts(tx, edge, "/first", want="arc")
    frame = pmi.frame_along(found["normal"]) if plane is None else pmi.frame_of(tx, plane)
    if abs(abs(geom.dot(geom.unit(found["normal"]), frame[2])) - 1.0) > pmi.PARALLEL_TOL:
        fail("NX_INVALID_ARGUMENT", "The annotation plane must be parallel to the circle",
             field="/plane", hint="Omit plane: the circle's own plane is used")  # fmt: skip
    radius = found["radius"]
    expected = {
        "radius": radius,
        "diameter": 2.0 * radius,
        "arc_length": radius * more.arc_sweep(found),
    }[kind]
    return Measure([Pick(edge, found["samples"][0], "NotSet")], expected, frame)


def _two(tx, first, second):
    edges = [_edge(tx, first, "/first"), _edge(tx, second, "/second")]
    return edges, [edge_facts(tx, e, f) for e, f in zip(edges, ("/first", "/second"), strict=True)]


def _mid(found):
    return geom.scale(geom.add(found["start"], found["end"]), 0.5)


def _plane_or(tx, plane, normal) -> pmi.Frame:
    """The given annotation plane, which must be parallel to the geometry's (``normal``)."""
    if plane is None:
        return pmi.frame_along(normal)
    frame = pmi.frame_of(tx, plane)
    if abs(abs(geom.dot(geom.unit(normal), frame[2])) - 1.0) > pmi.PARALLEL_TOL:
        fail("NX_INVALID_ARGUMENT", "The annotation plane must be parallel to both edges",
             field="/plane", hint="Omit plane: the plane of the two edges is used")  # fmt: skip
    return frame


def _angle(tx, first, second, plane) -> Measure:
    edges, found = _two(tx, first, second)
    for f, field in zip(found, ("/first", "/second"), strict=True):
        if f["kind"] != "line":
            fail("NX_WRONG_GEOMETRY", "An angle needs two straight edges", field=field)
    a, b = (geom.unit(geom.sub(f["end"], f["start"])) for f in found)
    normal = geom.cross(a, b)
    if geom.norm(normal) <= pmi.PARALLEL_TOL:
        fail("NX_INVALID_ARGUMENT", "The edges are parallel: use thickness for their distance",
             field="/second")  # fmt: skip
    acute = math.degrees(math.acos(min(1.0, abs(geom.dot(a, b)))))
    picks = [Pick(e, _mid(f), "NotSet") for e, f in zip(edges, found, strict=True)]
    return Measure(picks, acute, _plane_or(tx, plane, normal))


def _thickness(tx, first, second, plane) -> Measure:
    edges, found = _two(tx, first, second)
    kinds = {f["kind"] for f in found}
    if kinds == {"line"}:
        a, b = (geom.unit(geom.sub(f["end"], f["start"])) for f in found)
        across = geom.sub(found[1]["start"], found[0]["start"])
        across = geom.sub(across, geom.scale(a, geom.dot(across, a)))
        if geom.norm(geom.cross(a, b)) > pmi.PARALLEL_TOL:
            fail("NX_UNSUPPORTED_GEOMETRY", "The edges are not parallel", field="/second")
        expected = geom.norm(across)
        picks = [Pick(e, _mid(f), "NotSet") for e, f in zip(edges, found, strict=True)]
        normal = geom.cross(a, across)
    elif kinds == {"arc"}:
        radius = found[0]["radius"]
        offset = geom.dist(found[0]["center"], found[1]["center"])
        if offset > more.CONCENTRIC_TOL * max(1.0, radius):
            fail("NX_UNSUPPORTED_GEOMETRY", "The arcs are not concentric", field="/second")
        expected = abs(radius - found[1]["radius"])
        picks = [Pick(e, f["samples"][0], "NotSet") for e, f in zip(edges, found, strict=True)]
        normal = found[0]["normal"]
    else:
        fail("NX_UNSUPPORTED_GEOMETRY", "A thickness needs two straight edges or two arcs",
             field="/second")  # fmt: skip
    if expected <= 1e-9:
        fail("NX_INVALID_ARGUMENT", "The edges coincide", field="/second")
    return Measure(picks, expected, _plane_or(tx, plane, normal))


def _measure(tx, kind, first, second, plane) -> Measure:
    if kind in LINEAR:
        return _linear(tx, kind, first, second, plane)
    if kind == "angle":
        return _angle(tx, first, second, plane)
    if kind == "thickness":
        return _thickness(tx, first, second, plane)
    return _arc(tx, kind, first, plane)


def _build(tx, kind, measure, position):
    factory = getattr(tx.part.Dimensions, FACTORIES[kind])
    with builders.build(tx, factory, None) as b:
        pmi.associate(b, {int(p.edge.Tag): p.edge for p in measure.picks}.values())
        view, snaps = pmi.work_view(tx), tx.nx.InferSnapType.SnapType
        empty = tx.nx.Point3d(0.0, 0.0, 0.0)
        for i, pick in enumerate(measure.picks):
            target = b.SecondAssociativity if i else b.FirstAssociativity
            point = tx.nx.Point3d(*map(float, pick.point))
            target.SetValue(getattr(snaps, pick.snap), pick.edge, view, point, None, None, empty)
        method = {**LINEAR, **RADIAL}.get(kind)
        if method is not None:
            b.Measurement.Method = getattr(b.Measurement.MeasurementMethod, method)
        pmi.place(tx, b.Origin, measure.frame, position)
        dimension = b.commit(validate=True)
    if dimension is None:
        fail("NX_BUILD_FAILED", "NX returned no PMI dimension")
    return dimension


def _verify(tx, kind, dimension, measure):
    """The value NX computed, checked against the model, and the edges it measures."""
    actual = result.measured(dimension.ComputedSize, "angle" if kind == "angle" else "length")
    if kind == "angle":
        ok = dims.angle_matches(actual, measure.expected)
        readback.expect(ok, "value", "NX's angle differs from the angle between the edges",
                        computed=actual, expected=measure.expected)  # fmt: skip
    else:
        dims._check_value(actual, measure.expected)
    bound = {int(o.Tag) for o in associated(dimension)}
    readback.expect(
        bound == {int(p.edge.Tag) for p in measure.picks},
        "objects",
        "NX measures other geometry than the requested edges",
        objects=dims.bound_objects(tx, dimension),
    )
    return actual


def _summary(a, say):
    kind = str(a.get("kind")).replace("_", " ")
    to = f" to {say('second')}" if a.get("second") else ""
    return f"PMI {kind} dimension on {say('first')}{to}"


@tool(
    effect="model",
    label="Create PMI dimension",
    summary=_summary,
    keywords=(
        "pmi dimension",
        "3d dimension",
        "model based definition",
        "mbd",
        "dimension on model",
        "pmi diameter",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="kind",
    required_by={"angle": ("second",), "thickness": ("second",)},
    cost="light",
    batchable=True,
    invalidates="deleted",
    example={"kind": "diameter", "first": "e:21", "position": [40, 60, 20]},
)
def nx_create_pmi_dimension(
    tx: Tx,
    *,
    kind: Kind,
    first: EdgeRef,
    second: EdgeRef | None = None,
    position: Annotated[Point3, Doc("Text point [x, y, z], absolute, part units")],
    plane: PmiPlane | None = None,
) -> PmiDimensionData:
    """Create an associative 3D (PMI) dimension on model edges, checked against the model.
    Linear kinds: one edge end to end (an arc's chord), or first to second (an edge counts at
    its start, a full circle at its centre). horizontal/vertical: along the plane's text
    direction or across it. The text lies at position, parallel to plane (default: one the
    measured distance lies in). Tolerance and format: nx_edit_dimension."""
    if kind in PAIRS:
        args.need(second=second)
    elif second is not None and kind not in LINEAR:
        fail("NX_INVALID_ARGUMENT", f"A {kind} dimension takes one edge", field="/second")
    if second is not None and second == first:
        fail("NX_INVALID_ARGUMENT", "first and second must differ", field="/second")
    with tx.checks():
        measure = _measure(tx, kind, first, second, plane)
    with drawing.in_modeling(tx), licenses.attempt(tx, LICENSE):
        dimension = _build(tx, kind, measure, position)
    update(tx)
    actual = _verify(tx, kind, dimension, measure)
    return {
        "dimension": tx.ref(dimension, "dimension"),
        "kind": kind,
        "value": actual,
        "expected": measure.expected,
        "text": dimension_text.plain(" ".join(str(t) for t in dimension.GetDimensionText()[0])),
        "position": pmi.check_placed(tx, dimension, measure.frame, position),
        "plane_normal": list(measure.frame[2]),
        "objects": dims.bound_objects(tx, dimension),
        "units": "deg" if kind == "angle" else unit_kit.part_units(tx),
    }
