"""``nx_create_flexible_cable``: a flat flexible cable (FFC/FPC) from straight and bent segments.

Found on NX 2406:

- ``FlexibleCableBuilder`` needs ``nx_flexible_pcb``. It starts with 5 conductors of 2 mm at
  1 mm spacing (inch parts: 0.2 and 0.1), which do not fit a narrow cable, so the conductor
  layout is checked before NX is asked.
- ``CreatePlanarSegment(length, index)`` and ``CreateBendSegment(angle, radius, path
  adjustment angle, direction, path direction, index)`` take expression texts; segments a
  new builder may hold are deleted first.
- ``NormalDirection`` bends away from the thickness direction and ``ReverseNormalDirection``
  towards it (measured: normal +Z, the flange of the first went to -Z).
- The path adjustment angle turns the bend line in the cable's plane, so the cable leaves the
  bend in another direction (a folded corner).
- ``BendRadius`` is the inner radius: 30 + 90 degrees R2 + 15, 20 wide and 0.3 thick, has the
  volume 290.263 of its developed length. The start point is the middle of the width.
- A skewed bend adds the material of the folded corner (40 + 180 degrees R1 skewed 45 + 40:
  630.3 instead of 501.7), which the developed length does not count: a note says so.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Length, Point3, Range, Vec3, forbid_extra
from nx_mcp.domains.sheet_metal import building, common
from nx_mcp.kit import builders, expr, geom, licenses, measure, model, readback, result
from nx_mcp.kit import units as kunits

LICENSE = ("nx_flexible_pcb",)
Size = Annotated[Length, Range(gt=0)]


class Segment(TypedDict, total=False):
    length: Size
    angle: Annotated[float, Range(gt=0, le=180)]
    radius: Size
    side: Annotated[Literal["up", "down"], Doc("up (default): towards normal")]
    skew: Annotated[float, Range(gt=-90, lt=90), Doc("Bend line turned left, deg")]


class Conductors(TypedDict, total=False):
    count: Annotated[int, Range(ge=1, le=500)]
    width: Size
    spacing: Size


forbid_extra(Segment)
forbid_extra(Conductors)


class CableData(TypedDict):
    feature: result.Row
    body: result.Row
    volume: float
    developed_length: Annotated[float, Doc("Along the middle of the thickness")]
    expected_volume: Annotated[float, Doc("width x thickness x developed_length")]
    segment_count: int
    bend_count: int


def _segments(segments) -> int:
    """Check each segment is straight or a bend; returns the number of bends."""
    bent = 0
    for i, s in enumerate(segments):
        where = f"/segments/{i}"
        if "length" in s:
            for name in ("angle", "radius", "side", "skew"):
                if name in s:
                    fail("NX_INVALID_ARGUMENT", f"A segment with length has no {name}",
                         field=f"{where}/{name}")  # fmt: skip
            continue
        for name in ("angle", "radius"):
            if name not in s:
                fail("NX_INVALID_ARGUMENT", "A segment has length, or angle and radius",
                     field=f"{where}/{name}")  # fmt: skip
        bent += 1
    return bent


def _part_length(tx, expression) -> float | None:
    """A builder length in part units; None when NX gives no number."""
    number = expr.value_or_none(tx, expression)
    if number is None:
        return None
    per = kunits.MM_PER
    unit = expr.units(expression)
    return (
        float(number) * per.get(unit, 1.0) / per[kunits.part_units(tx)] if unit in per else number
    )


def _fits(tx, b, width, given) -> None:
    """The conductors the builder holds (the given ones, NX's own values for the others)
    fit the cable's width; NX decides when it does not tell them."""
    count = given.get("count", getattr(b, "ConductorCount", None))
    wide = given.get("width", _part_length(tx, b.ConductorWidth))
    gap = given.get("spacing", _part_length(tx, b.ConductorSpacing))
    if count is None or wide is None or gap is None:
        return
    count, wide, gap = int(count), float(wide), float(gap)
    needs = count * wide + (count - 1) * gap
    if needs > float(width) + geom.tol([needs]):
        fail("NX_INVALID_ARGUMENT",
             f"{count} conductors of {wide:g} at {gap:g} spacing need {needs:g}, more than the "
             f"width {float(width):g}", field="/conductors" if given else "/width",
             hint="Give conductors with a count, width and spacing that fit")  # fmt: skip


def developed(segments, thickness) -> float:
    """The length along the middle of the thickness (bend radii taken as inner radii)."""
    return sum(
        float(s["length"])
        if "length" in s
        else math.radians(float(s["angle"])) * (float(s["radius"]) + float(thickness) / 2.0)
        for s in segments
    )


@tool(
    effect="model",
    label="Create flexible cable",
    summary=lambda a, say: f"Flexible cable of {len(a['segments'])} segment(s)",
    keywords=(
        "flexible cable",
        "ffc",
        "fpc",
        "ribbon cable",
        "flat flex",
        "flexible printed circuit",
    ),
    requires=("work_part", "no_active_sketch", "application:sheet_metal"),
    cost="heavy",
    previewable=True,
    example={
        "start": [0, 0, 0],
        "direction": [1, 0, 0],
        "normal": [0, 0, 1],
        "width": 20,
        "thickness": 0.3,
        "segments": [{"length": 30}, {"angle": 90, "radius": 2}, {"length": 15}],
    },
)
def nx_create_flexible_cable(
    tx: Tx,
    *,
    start: Point3,
    direction: Vec3,
    normal: Annotated[Vec3, Doc("Thickness side")],
    width: Size,
    thickness: Size,
    segments: Annotated[list[Segment], Items(1, 100), Doc("length, or angle and radius")],
    conductors: Annotated[Conductors, Doc("Default 5 of 2 mm, 1 mm apart; inch part: 0.2, 0.1 in")]
    | None = None,
) -> CableData:
    """Create a flat flexible cable as a solid, from straight and bent segments in order.
    A folded corner is a 180 degree bend with a skew. Needs the flexible printed circuit
    license."""
    bent = _segments(segments)
    with tx.checks():
        along = geom.unit(direction, "/direction")
        across = geom.unit(normal, "/normal")
        if abs(geom.dot(along, across)) > 1e-6:
            fail("NX_INVALID_ARGUMENT", "normal must be square to direction", field="/normal")
        manager = common.manager(tx)
    known = {int(b.Tag) for b in tx.part.Bodies}
    given: dict[str, Any] = dict(conductors or {})
    with (
        licenses.attempt(tx, LICENSE),
        builders.build(tx, manager.CreateFlexibleCableBuilder, None) as b,
    ):
        b.StartPoint = builders.point(tx, start)
        b.CableDirection = builders.direction(tx, along, start)
        b.ThicknessDirection = builders.direction(tx, across, start)
        expr.drive(b.CrossSectionWidth, width)
        expr.drive(b.Thickness, thickness)
        if "count" in given:
            b.ConductorCount = int(given["count"])
        for name, member in (
            ("width", "ConductorWidth"),
            ("spacing", "ConductorSpacing"),
        ):
            if name in given:
                expr.drive(getattr(b, member), given[name])
        _fits(tx, b, width, given)
        b.DeleteAllSegments()
        for i, s in enumerate(segments):
            if "length" in s:
                b.CreatePlanarSegment(expr.rhs(s["length"]), i)
                continue
            skew = s.get("skew", 0.0)
            b.CreateBendSegment(
                expr.rhs(s["angle"]),
                expr.rhs(s["radius"]),
                expr.rhs(abs(skew)),
                building.enum(
                    tx,
                    "FlexibleCableBuilderBendAngleDirectionOptions",
                    "NormalDirection" if s.get("side") == "down" else "ReverseNormalDirection",
                ),
                building.enum(
                    tx,
                    "FlexibleCableBuilderPathAdjustmentAngleDirectionOptions",
                    "LeftDirection" if skew >= 0 else "RightDirection",
                ),
                i,
            )
        count = int(b.GetSegmentCount())
        if count != len(segments):
            fail("NX_BUILD_FAILED", f"NX holds {count} cable segments, not {len(segments)}",
                 field="/segments")  # fmt: skip
        feature = b.commit(validate=True)
    model.update(tx)
    made = [body for body in feature.GetBodies() if int(body.Tag) not in known]
    readback.expect(len(made) == 1, "body", f"NX built {len(made)} cable bodies, not 1")
    body = made[0]
    with (
        licenses.attempt(tx, LICENSE),
        builders.build(tx, manager.CreateFlexibleCableBuilder, feature) as b,
    ):
        held = {
            "segments": int(b.GetSegmentCount()),
            "width": expr.value(tx, b.CrossSectionWidth),
            "thickness": expr.value(tx, b.Thickness),
        }
    readback.expect(held["segments"] == len(segments), "segments", segments=held["segments"])
    readback.expect_close(held["width"], float(width), "width")
    readback.expect_close(held["thickness"], float(thickness), "thickness")
    length = developed(segments, thickness)
    expected = float(width) * float(thickness) * length
    volume = measure.volume(tx, body)
    readback.expect(volume > 0, "volume", "The cable has no volume")
    if not bent:  # a straight cable is as long as its segments, whatever its section
        low, high = building.span(building.corners([body]), geom.unit(along))
        readback.expect_close(high - low, length, "length", tol=10 * kunits.part_tolerance(tx))
    if abs(volume - expected) > 1e-3 * expected:
        why = "NX shapes the cable differently"
        if any(seg.get("skew") for seg in segments):
            why = "a skewed bend adds the material of its folded corner"
        tx.warn("NX_NOTE", f"The volume is {volume:.6g}, not the {expected:.6g} of the developed "
                f"length: {why}")  # fmt: skip
    return {
        "feature": tx.ref(feature, "feature"),
        "body": tx.ref(body, "body"),
        "volume": volume,
        "developed_length": length,
        "expected_volume": expected,
        "segment_count": len(segments),
        "bend_count": bent,
    }
