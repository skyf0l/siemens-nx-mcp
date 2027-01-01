"""Ready-made sketch shapes at any angle: slots, curved slots, rectangles and conics.

``nx_create_sketch_curves`` draws its slot and rectangle along the sketch axes. The shapes
here are laid out by plain geometry and made of the same lines and arcs through its
``add_curves`` (created, joined and read back there); a conic is one curve of NX's own
sketch conic builder, checked at its ends, its shoulder and its end tangents. NX 2406 runs
every conic counterclockwise about the sketch normal, whichever end is given first.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import restorer, tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, Doc, Length, Point2, Range, SketchRef
from nx_mcp.domains.sketch import common, undo
from nx_mcp.domains.sketch import curves as sketch_curves
from nx_mcp.domains.sketch.common import CurveRow
from nx_mcp.kit import args, builders, geom, readback, result, units
from nx_mcp.kit import curve as kcurve
from nx_mcp.kit import sketch as ksketch

FIELDS = {
    "slot": ("start", "end", "width"),
    "arc_slot": ("center", "radius", "start_angle", "end_angle", "width"),
    "rectangle": ("center", "length", "width", "rotation"),
    "conic": ("start", "end", "control", "rho"),
}
OPTIONAL = ("rotation", "rho")

restorer("nx_create_sketch_shape")(undo.restore)


class ShapeData(TypedDict, total=False):
    sketch: result.Row
    curves: Annotated[
        list[CurveRow],
        Doc("In order around the shape; a conic runs counterclockwise, so its start may be end"),
    ]
    closed: bool
    shoulder: Annotated[Point2, Doc("conic: its point rho of the way from mid-chord to control")]


def _heading(a, b) -> float:
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def _polar(c, r, angle) -> list:
    t = math.radians(angle)
    return [c[0] + r * math.cos(t), c[1] + r * math.sin(t)]


def _arc(c, r, start, sweep):
    start %= 360.0
    return ("arc", list(c), r, start, start + sweep)


def slot(start, end, width) -> list:
    """Two lines and two end arcs around the centre line ``start`` -> ``end``."""
    r, way = width / 2.0, _heading(start, end)
    left, right = way + 90.0, way - 90.0
    return [
        ("line", _polar(start, r, right), _polar(end, r, right)),
        _arc(end, r, right, 180.0),
        ("line", _polar(end, r, left), _polar(start, r, left)),
        _arc(start, r, left, 180.0),
    ]


def arc_slot(center, radius, start, end, width) -> list:
    """An outer arc, the cap at ``end``, the inner arc and the cap at ``start``."""
    r, sweep = width / 2.0, end - start
    return [
        _arc(center, radius + r, start, sweep),
        _arc(_polar(center, radius, end), r, end, 180.0),
        _arc(center, radius - r, start, sweep),
        _arc(_polar(center, radius, start), r, start + 180.0, 180.0),
    ]


def rectangle(center, length, width, rotation) -> list:
    """Four lines around ``center``, the first along ``rotation`` at the bottom."""
    c, s = math.cos(math.radians(rotation)), math.sin(math.radians(rotation))
    corners = [
        [center[0] + x * c - y * s, center[1] + x * s + y * c]
        for x, y in (
            (-length / 2, -width / 2),
            (length / 2, -width / 2),
            (length / 2, width / 2),
            (-length / 2, width / 2),
        )
    ]
    return [("line", corners[k], corners[(k + 1) % 4]) for k in range(4)]


def _check(shape, p) -> None:
    """The rules between the fields (pure; raises invalid_argument)."""
    if shape in ("slot", "conic"):
        a, b = p["start"], p["end"]
        if geom.dist(a, b) <= geom.tol(a, b):
            fail("NX_INVALID_ARGUMENT", "start and end must differ", field="/end")
    if shape == "arc_slot":
        sweep = float(p["end_angle"]) - float(p["start_angle"])
        if not 0 < sweep < 360:
            fail("NX_INVALID_ARGUMENT", "Require 0 < end_angle - start_angle < 360",
                 field="/end_angle")  # fmt: skip
        r, width = float(p["radius"]), float(p["width"])
        if width >= 2 * r * (1 - 1e-9):
            fail("NX_INVALID_ARGUMENT", f"width must be below 2 * radius ({2 * r:g})", field="/width")  # fmt: skip
        gap = 2 * r * math.sin(math.radians(360.0 - sweep) / 2)
        if sweep > 180 and gap <= width * (1 + 1e-9):
            fail(
                "NX_INVALID_ARGUMENT",
                f"The two ends of the slot overlap: {gap:.6g} between their centres, width {width:g}",
                field="/end_angle",
            )
    if shape == "conic":
        a, b, c = p["start"], p["end"], p["control"]
        chord = geom.sub(b, a)
        if abs(geom.cross2(chord, geom.sub(c, a))) <= 1e-6 * geom.dot(chord, chord):
            fail("NX_INVALID_ARGUMENT", "control must lie off the line from start to end",
                 field="/control")  # fmt: skip


def _conic(tx, sketch, p) -> ShapeData:
    """One conic arc: tangent at its ends to the lines to ``control``."""
    a, b, c = (list(p[k]) for k in ("start", "end", "control"))
    middle = geom.scale(geom.add(a, b), 0.5)
    shoulder = geom.add(middle, geom.scale(geom.sub(c, middle), float(p["rho"])))
    with ksketch.editing(tx, sketch) as sk:
        ksketch.require_room(tx, sk, 1, "/sketch")
        kept = undo.capture(tx, sk)
        before = ksketch.tags(sk)
        factory = tx.part.Sketches.CreateSketchConicBuilder  # NX wants a typed null, not None
        with builders.build(tx, factory, tx.nx.NXObject.Null) as builder:
            builder.StartPoint = builders.point(tx, sk.to_part(a))
            builder.EndPoint = builders.point(tx, sk.to_part(b))
            builder.ControlPoint = builders.point(tx, sk.to_part(c))
            builder.Rho = float(p["rho"])
            builder.commit()
        sk.sketch.Update()
        made = [x for x in ksketch.new_geometry(sk, before) if isinstance(x, tx.nx.Curve)]
        readback.expect(len(made) == 1, "conic_count", count=len(made))
        row = common.curve_row(tx, sk.frame, made[0])
        tol = max(units.part_tolerance(tx), geom.tol(a, b, c))
        flipped = geom.dist(row["start"], b) < geom.dist(row["start"], a)
        ends = [b, a] if flipped else [a, b]
        readback.expect_close(row["start"], ends[0], "conic_start", tol)
        readback.expect_close(row["end"], ends[1], "conic_end", tol)
        with kcurve.evaluator(tx, made[0]) as e:
            target = sk.to_part(shoulder)
            readback.expect_close(e.closest(target)[0], target, "conic_shoulder", tol)
            for t, at in zip((0.0, 1.0), ends, strict=True):
                want = ksketch.to_part_direction(sk.frame, geom.sub(c, at))
                readback.expect_parallel(e.at(t)[1], want, "conic_end_tangent", 1e-4)
        undo.note(tx, sk, kept)
        return {"sketch": tx.ref(sk.sketch, "sketch"), "curves": [row], "closed": False,
                "shoulder": (shoulder[0], shoulder[1])}  # fmt: skip


@tool(
    effect="model",
    label="Create sketch shape",
    summary={
        "slot": "Slot {width} wide from {start} to {end} in sketch {sketch}",
        "arc_slot": "Curved slot R{radius}, {width} wide, in sketch {sketch}",
        "rectangle": "Rectangle {length} x {width} at {rotation} deg in sketch {sketch}",
        "conic": "Conic from {start} to {end} in sketch {sketch}",
    },
    keywords=(
        "slot",
        "curved slot",
        "arc slot",
        "obround",
        "angled rectangle",
        "conic",
        "sketch shape",
    ),
    requires=("work_part",),
    display_bound=True,  # activates the sketch: NX 2406 faults outside the shown part
    variants="shape",
    required_by={
        name: tuple(f for f in fields if f not in OPTIONAL) for name, fields in FIELDS.items()
    },
    cost="light",
    batchable=True,
    previewable=True,
    invalidates="deleted",
    example={"sketch": "s:3", "shape": "slot", "start": [0, 0], "end": [30, 40], "width": 10},
)
def nx_create_sketch_shape(
    tx: Tx,
    *,
    sketch: SketchRef,
    shape: Literal["slot", "arc_slot", "rectangle", "conic"],
    start: Annotated[Point2, Doc("slot: first arc centre; conic: end point")] | None = None,
    end: Point2 | None = None,
    width: Annotated[Length, Range(gt=0)] | None = None,
    center: Point2 | None = None,
    radius: Annotated[Length, Range(gt=0), Doc("arc_slot: of its centre line")] | None = None,
    start_angle: Annotated[Angle, Doc("arc_slot: at the first cap, counterclockwise")]
    | None = None,
    end_angle: Annotated[Angle, Doc("Over start_angle, by less than 360")] | None = None,
    length: Annotated[Length, Range(gt=0)] | None = None,
    rotation: Annotated[Angle, Doc("rectangle: of its length (default 0)")] | None = None,
    control: Annotated[Point2, Doc("conic: where its end tangents meet")] | None = None,
    rho: Annotated[float, Range(gt=0, lt=1), Doc("conic: 0.5 parabola (default), more: sharper")]
    | None = None,
) -> ShapeData:
    """Draw a slot at any angle, a slot along an arc, a rotated rectangle or a conic arc.
    The curves are joined, not dimensioned. Slots and rectangles along the sketch axes and
    polygons: nx_create_sketch_curves."""
    p = {"start": start, "end": end, "width": width, "center": center, "radius": radius,
         "start_angle": start_angle, "end_angle": end_angle, "length": length,
         "rotation": rotation, "control": control, "rho": rho}  # fmt: skip
    for name, value in p.items():
        if value is not None and name not in FIELDS[shape]:
            fail("NX_INVALID_ARGUMENT", f"{name} does not apply to shape {shape}", field=f"/{name}")
    args.need(**{name: p[name] for name in FIELDS[shape] if name not in OPTIONAL})
    p["rotation"], p["rho"] = rotation or 0.0, 0.5 if rho is None else rho
    _check(shape, p)
    tx.frame = "sketch_local"
    with tx.checks():
        ksketch.require_room(tx, ksketch.resolve(tx, sketch), 1 if shape == "conic" else 4, "/sketch")  # fmt: skip
    if shape == "conic":
        return _conic(tx, sketch, p)
    plain = {k: float(v) if isinstance(v, (int, float)) else v for k, v in p.items()}
    if shape == "slot":
        prims = slot(plain["start"], plain["end"], plain["width"])
    elif shape == "arc_slot":
        prims = arc_slot(*(plain[k] for k in FIELDS["arc_slot"]))
    else:
        prims = rectangle(*(plain[k] for k in FIELDS["rectangle"]))
    # one plan per curve, joined where ends coincide: the inner arc of a curved slot runs
    # against the loop, so its curves do not join end to start
    made = sketch_curves.add_curves(tx, sketch, [([x], None) for x in prims], connect=True, keep=True)  # fmt: skip
    readback.expect(made.get("connected") == 4, "joints", joints=made.get("connected"))
    rows = [{k: v for k, v in row.items() if k != "item"} for row in made["curves"]]
    return {"sketch": made["sketch"], "curves": rows, "closed": True}  # type: ignore[typeddict-item]
