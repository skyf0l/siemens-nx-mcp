"""Overhangs of a solid for additive manufacturing: which faces need support in a build
direction (NX's additive checks need the nx_additive_design licence).

Areas come from the body's facets: exact on planar faces. On a curved face a whole facet is
over or under ``max_angle``, so the border of its overhang is stepped (NX 2406, a 20 mm
sphere: 3 % over at 45 degrees, 9 % under at 60). A facet's overhang angle is measured from the build direction: 0 is a wall, 90 a
flat ceiling. Facets on the build plate (the body's lowest plane) need no support.
"""

from __future__ import annotations

import math
from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Angle, BodyRef, Direction, Doc, Items, Range
from nx_mcp.domains.inspection import common, mesh
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import geom, readback, result, select, units

ANGLE_SLACK = 1e-6  # degrees: a face exactly at max_angle supports itself
PLATE_ANGLE = 89.0  # facets this close to flat, at the lowest height, rest on the plate


class OverhangFace(TypedDict):
    face: result.Row
    area: float  # unsupported area
    angle: float  # worst, degrees from the build direction (90: flat ceiling)
    height: float  # lowest unsupported point above the plate
    point: list[float]  # there


class OverhangBody(TypedDict):
    body: result.Row
    passed: bool
    height: float  # along the build direction
    plate_area: float  # flat contact with the build plate
    overhang_area: float
    support_volume: float  # upper bound: straight down to the plate
    face_count: int
    faces: list[OverhangFace]  # largest area first


class OverhangData(TypedDict):
    passed: bool
    build_direction: list[float]
    max_angle: float
    bodies: list[OverhangBody]


def _body(tx, body, up, max_angle, limit) -> OverhangBody:
    faces = mesh.triangles(tx, body)
    heights = [geom.dot(p, up) for _f, tris in faces for t in tris for p in t]
    low, high = min(heights), max(heights)
    small = units.part_tolerance(tx)
    plate = total = volume = 0.0
    closure = [0.0, 0.0, 0.0]
    size = 0.0
    rows: list[OverhangFace] = []
    for face, tris in faces:
        area = worst = 0.0
        lowest: tuple[float, list[float]] | None = None
        for t in tris:
            a, n = mesh.area_normal(t)
            if not a:
                continue
            closure = geom.add(closure, geom.scale(n, a))
            size += a
            down = -geom.dot(n, up)
            angle = math.degrees(math.asin(max(-1.0, min(1.0, down))))
            levels = [geom.dot(p, up) - low for p in t]
            if angle >= PLATE_ANGLE and max(levels) <= small:
                plate += a
                continue
            if angle <= max_angle + ANGLE_SLACK:
                continue
            area += a
            worst = max(worst, angle)
            volume += a * down * sum(levels) / 3
            at = min(range(3), key=lambda i: levels[i])
            if lowest is None or levels[at] < lowest[0]:
                lowest = (levels[at], list(t[at]))
        if lowest is not None:
            total += area
            rows.append(
                {
                    "face": tx.ref(face, kind="face"),
                    "area": area,
                    "angle": worst,
                    "height": lowest[0],
                    "point": lowest[1],
                }
            )
    # The area vectors of a closed surface sum to zero: a missing or flipped facet shows.
    readback.expect(
        geom.norm(closure) <= 1e-3 * size,
        "facets_closed",
        "NX's facets do not close the body: its overhangs cannot be judged",
        open_area=geom.norm(closure),
    )
    rows.sort(key=lambda r: -r["area"])
    return {
        "body": tx.ref(body, kind="body"),
        "passed": not rows,
        "height": high - low,
        "plate_area": plate,
        "overhang_area": total,
        "support_volume": volume,
        "face_count": len(rows),
        "faces": rows[:limit],
    }


@tool(
    effect="read",
    label="Check overhangs",
    summary=lambda a, say: (
        "Overhangs of "
        + (common.count_text(a, "bodies", "solid") if a.get("bodies") else "the part's solids")
    ),
    keywords=(
        "3d printing",
        "additive manufacturing",
        "overhang",
        "support structures",
        "build orientation",
        "printable",
    ),
    requires=("work_part",),
    cost="heavy",
    example={"bodies": ["b:3"], "build_direction": "z", "max_angle": 45},
)
def nx_check_overhang(
    tx: Tx,
    *,
    bodies: Annotated[list[BodyRef], Items(1, 50), Doc("Default: every solid of the part")]
    | None = None,
    build_direction: Direction = "z",
    max_angle: Annotated[Angle, Doc("Steepest that prints unsupported: 0 wall, 90 ceiling")] = 45,
    limit: Annotated[int, Range(ge=1, le=100), Doc("Faces listed per body")] = 20,
) -> OverhangData:
    """Find the faces of solids that need support when 3D printed along build_direction.
    Each body stands on its lowest plane, whose contact area is free. Areas are exact on flat
    faces, within about 10 % on curved ones. support_volume is an upper bound (straight down
    to the plate)."""
    steepest = float(max_angle)
    if not 0 <= steepest < 90:
        fail("NX_INVALID_ARGUMENT", "max_angle must be 0 to under 90 degrees", field="/max_angle")
    if bodies is None:
        found = kbodies.require(
            [b for b in tx.part.Bodies if b.IsSolidBody and not kbodies.faceless(b)],
            field="/bodies",
        )
    else:
        found = kbodies.solids(select.bodies(tx, bodies), "/bodies", "solid bodies")
    up = select.direction(tx, build_direction, "/build_direction")
    tx.scale_budget(len(found))
    rows = []
    for i, body in enumerate(found):
        tx.checkpoint(i, len(found))
        rows.append(_body(tx, body, up, steepest, limit))
    return {
        "passed": all(r["passed"] for r in rows),
        "build_direction": up,
        "max_angle": steepest,
        "bodies": rows,
    }
