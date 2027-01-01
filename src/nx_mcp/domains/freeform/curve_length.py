"""Curve Length: lengthen or shorten a curve at its ends, by an amount or to a total length.

Measured on NX 2406:

- ``CreateCurvelengthBuilder`` (``solid_modeling``) takes a new section in ``Section``; the
  section starts at the curve's own start, so ``StartDistance`` acts there.
- ``CurvelengthData``: ``ExtensionMethod`` Incremental reads ``StartDistance`` and
  ``EndDistance`` (``ExtensionSide`` StartEnd), Total reads ``TotalLength`` (``ExtensionSide``
  Start, End or Symmetric).
- The API documentation words ``ExtensionDirection.Linear`` as circular and ``Circular`` as
  linear, so the shape is checked on the result: the new end of a linear extension lies its
  whole length away from the old end, that of a circular one a chord of the end's circle.

Read back: the length, each end NX must leave alone, and each end it moved.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Length, RefTo
from nx_mcp.domains.freeform import curves_common as cc
from nx_mcp.kit import builders, expr, geom, measure, readback, select, units
from nx_mcp.kit import curve as kcurve

StringRef = Annotated[str, RefTo("curve", "edge", doc="Curve or edge 'c:7'/'e:21'")]
SHAPES = {"natural": "Natural", "linear": "Linear", "circular": "Circular"}
SIDES = {"start": "Start", "end": "End", "both": "Symmetric"}


class CurveLengthData(cc.CurvesData):
    source_length: float
    start_change: float  # length added at the curve's start (negative: cut off)
    end_change: float


def _changes(method, source, start, end, total, side) -> tuple[float, float]:
    if method == "increment":
        return float(start or 0.0), float(end or 0.0)
    delta = float(total) - source
    if side == "both":
        return delta / 2, delta / 2
    return (delta, 0.0) if side == "start" else (0.0, delta)


def _check(tx, method, source, changes) -> None:
    """The change is real and leaves a curve."""
    limit = cc.gap_tolerance(tx)
    field = "/total" if method == "total" else ("/start" if changes[0] else "/end")
    if max(abs(c) for c in changes) <= limit:
        fail("NX_INVALID_ARGUMENT", f"The curve would keep its length {source:.6g}",
             field=field)  # fmt: skip
    if source + sum(changes) <= limit or min(changes) <= limit - source:
        fail(
            "NX_INVALID_ARGUMENT",
            f"The curve is only {source:.6g} long: nothing would be left",
            field=field,
            details={"source_length": source},
        )


def _free_ends(rows, limit) -> list:
    """The ends of the built pieces that meet no other piece."""
    points = [(i, p) for i, r in enumerate(rows) for p in (r["start"], r["end"])]
    return [p for i, p in points if not any(i != j and geom.dist(p, q) <= limit for j, q in points)]


def _reach(tx, obj, at_end: bool, change: float, shape: str) -> float | None:
    """How far the new end must lie from the old one; None for a natural extension."""
    if shape != "circular":
        return change if shape == "linear" else None
    with kcurve.evaluator(tx, obj) as e:
        a, b, c = (e.at(1 - t if at_end else t)[0] for t in (0.0, 0.005, 0.01))
    turn = geom.norm(geom.cross(geom.sub(b, a), geom.sub(c, a)))
    if turn <= 1e-9 * geom.dist(a, c) ** 2:
        return change  # straight there: its circle is a line
    radius = geom.dist(a, b) * geom.dist(b, c) * geom.dist(a, c) / (2 * turn)
    return abs(2 * radius * math.sin(change / (2 * radius)))


def _verify(tx, obj, made, rows, ends, changes, shape) -> None:
    limit = cc.gap_tolerance(tx, *ends)
    free = _free_ends(rows, limit)
    readback.expect(bool(free), "open", "NX closed the curve: it has no free end left")
    for name, p, change in zip(("start", "end"), ends, changes, strict=True):
        moved = min(geom.dist(p, q) for q in free)
        if abs(change) <= limit:
            readback.expect(moved <= limit, f"{name}_fixed", f"NX moved the curve's {name}",
                            distance=moved)  # fmt: skip
            continue
        readback.expect(moved > limit, f"{name}_moved", f"NX left the curve's {name} in place",
                        distance=moved)  # fmt: skip
        on = min(kcurve.point_distance(tx, c, p)[0] for c in made)
        if change > 0:
            readback.expect(on <= limit, f"{name}_kept", f"The longer curve misses its old {name}",
                            gap=on)  # fmt: skip
        reach = _reach(tx, obj, name == "end", change, shape) if change > 0 else None
        if reach is not None:  # a tenth of the sagitta allows for a curve that is no circle
            readback.expect_close(moved, reach, f"{name}_shape", tol=limit + (change - reach) / 10)


@tool(
    effect="model",
    label="Create curve length",
    summary={
        "increment": "Change the length of {curve}",
        "total": "Make {curve} {total} long",
    },
    keywords=(
        "curve length",
        "extend curve",
        "lengthen curve",
        "shorten curve",
        "curve to total length",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="method",
    required_by={"total": ("total",)},
    cost="heavy",
    previewable=True,
    example={"curve": "c:7", "method": "increment", "end": 15},
)
def nx_create_curve_length(
    tx: Tx,
    *,
    curve: StringRef,
    method: Literal["increment", "total"] = "increment",
    start: Annotated[Length, Doc("increment: added at the start; negative cuts off")] | None = None,
    end: Annotated[Length, Doc("increment: added at the end; negative cuts off")] | None = None,
    total: Annotated[Length, Doc("total: the new curve's whole length")] | None = None,
    side: Annotated[
        Literal["start", "end", "both"], Doc("total: where to change; both: half at each end")
    ]
    | None = None,
    shape: Annotated[
        Literal["natural", "linear", "circular"], Doc("How an extension continues the curve")
    ] = "natural",
) -> CurveLengthData:
    """Make a longer or shorter associative copy of an open curve or edge; the input stays.
    increment: start and/or end, the length added at that end (negative shortens); total: the
    whole length, changed at side (default end). start and end are the curve's own ends (its
    start and end points in other results). To cut at a plane or point: nx_create_trim_curve."""
    if method == "increment":
        for name, value in (("total", total), ("side", side)):
            if value is not None:
                fail("NX_INVALID_ARGUMENT", f"{name} applies to method total", field=f"/{name}")
        if start is None and end is None:
            fail("NX_INVALID_ARGUMENT", "increment needs start, end or both", field="/end")
    else:
        for name, value in (("start", start), ("end", end)):
            if value is not None:
                fail("NX_INVALID_ARGUMENT", f"{name} applies to method increment",
                     field=f"/{name}")  # fmt: skip
        if total is None or not float(total) > 0:
            fail("NX_INVALID_ARGUMENT", "method total needs a positive total", field="/total")
    side = side or "end"
    with tx.checks():
        obj = select.one(tx, curve, "curve", "edge", field="/curve")
        ends = kcurve.ends(tx, obj)
        if geom.dist(*ends) <= cc.gap_tolerance(tx, *ends):
            fail("NX_WRONG_GEOMETRY", "The curve is closed: it has no end to move",
                 field="/curve")  # fmt: skip
        source = measure.length(tx, obj)
        changes = _changes(method, source, start, end, total, side)
        _check(tx, method, source, changes)
    G = tx.nx.GeometricUtilities
    with (
        cc.licensed(tx),
        builders.build(tx, tx.part.Features.CreateCurvelengthBuilder, None) as b,
    ):
        b.Section = builders.curve_section(tx, [obj], start=ends[0])
        b.DistanceTolerance = units.part_tolerance(tx)
        b.CurveOptions.Associative = True
        b.CurveOptions.InputCurveOption = G.CurveOptions.InputCurve.Retain
        data = b.CurvelengthData
        data.ExtensionDirection = getattr(G.ExtensionDirection, SHAPES[shape])
        if method == "increment":
            data.ExtensionMethod = G.ExtensionMethod.Incremental
            data.ExtensionSide = G.ExtensionSide.StartEnd
            expr.drive(data.StartDistance, 0.0 if start is None else start)
            expr.drive(data.EndDistance, 0.0 if end is None else end)
        else:
            data.ExtensionMethod = G.ExtensionMethod.Total
            data.ExtensionSide = getattr(G.ExtensionSide, SIDES[side])
            expr.drive(data.TotalLength, total)
        feature = b.commit()
    made = cc.output_curves(tx, feature)
    out = cc.describe(tx, feature, made)
    wanted = source + sum(changes)
    readback.expect_close(out["length"], wanted, "length",
                          tol=max(cc.gap_tolerance(tx), 1e-5 * wanted))  # fmt: skip
    _verify(tx, obj, made, out["curves"], ends, changes, shape)
    return {**out, "source_length": source, "start_change": changes[0], "end_change": changes[1]}
