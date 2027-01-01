"""Enlarge: a face's surface grown or shrunk past its own boundary, by percentages of u and v.

Measured on NX 2406:

- ``CreateEnlargeBuilder`` needs the advanced freeform license (``nx_freeform_2``); NX's
  refusal is reported naming it. It takes one ``Face``, ``IsCopy`` (a separate sheet) and
  ``ExtensionType`` (Natural follows the curvature, Linear only extends straight).
- Without ``IsCopy`` NX resizes the sheet inside its own feature (no Enlarge feature), and
  only a B-surface face: on a planar or swept one the commit fails ("Invalid face").
- ``ResizeParameters`` holds four on-path dimensions, ``UStart`` to ``VEnd``. An unchanged
  surface reads 0 at all four: they are amounts, written as ``grow``. Another build could
  count positions, 0 to 100 (``-grow`` and ``100 + grow``), so the values NX starts with
  decide, and any other start is refused.

Read back: a surface that only grows gets larger and still passes through the input face, and a
rectangular planar face's area is compared with the exact one. Another face that only shrinks
and is not smaller after it is a warning: a trimmed face may be smaller than what is left of its
untrimmed surface. Growing some sides and shrinking others is not checked on such a face.
"""

from __future__ import annotations

from typing import Annotated, Literal

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Percent, Range
from nx_mcp.domains.freeform import common
from nx_mcp.domains.freeform import curves_common as cc
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import builders, curve, expr, facts, geom, measure, readback, select

ADVANCED = "nx_freeform_2"
FACE_BSURFACE = 43  # UF face type
MEMBERS = {"u_start": "UStart", "u_end": "UEnd", "v_start": "VStart", "v_end": "VEnd"}
Side = Annotated[Percent, Range(ge=-90, le=1000)]


class EnlargeData(common.SheetData):
    area_before: float  # the input face's area
    expected_area: float | None  # exact, for a rectangular planar face only
    percentages: dict[str, float]  # u_start, u_end, v_start, v_end as applied


def _rectangle(tx, face, area) -> bool:
    """Whether a planar face is a plain rectangle (its area is then its sides' product)."""
    if select.face_data(tx, face)[0] != select.FACE_PLANE:
        return False
    edges = list(face.GetEdges())
    if len(edges) != 4:
        return False
    sides = []
    for e in edges:
        a, b = curve.ends(tx, e)
        middle = curve.point_at(tx, e, 0.5)
        if geom.dist(middle, geom.scale(geom.add(a, b), 0.5)) > cc.gap_tolerance(tx, a, b):
            return False
        sides.append(geom.dist(a, b))
    sides.sort()
    return (
        geom.close(sides[0], sides[1])
        and geom.close(sides[2], sides[3])
        and abs(sides[0] * sides[2] - area) <= 1e-4 * area
    )


def _values(start: dict[str, float], grow: dict[str, float]) -> dict[str, float]:
    """The dimension values for ``grow``, in the sense NX's own starting values show."""
    ends = [start["u_end"], start["v_end"]]
    zero = all(abs(start[n]) <= 1e-6 for n in ("u_start", "v_start"))
    if zero and all(abs(v - 100.0) <= 1e-6 for v in ends):
        return {n: 100.0 + g if n.endswith("end") else -g for n, g in grow.items()}
    if zero and all(abs(v) <= 1e-6 for v in ends):
        return dict(grow)
    fail(
        "NX_BUILD_FAILED",
        "NX starts Enlarge at percentages the tool does not know; nothing was built",
        hint="Tell the engineer: this NX build words Enlarge differently",
        details={"start": start},
    )


@tool(
    effect="model",
    label="Enlarge surface",
    summary="Enlarge the surface of {face}",
    keywords=(
        "enlarge",
        "enlarge surface",
        "grow face past boundary",
        "extend untrimmed surface",
        "oversize sheet",
        "resize surface",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    previewable=True,
    example={"face": "fc:7", "percent": 10},
)
def nx_create_enlarge(
    tx: Tx,
    *,
    face: Annotated[FaceRef, Doc("Face whose surface to use")],
    percent: Annotated[
        Side,
        Doc("Growth at each side not given; negative shrinks: two opposite sides total over -100"),
    ]
    | None = None,
    u_start: Side | None = None,
    u_end: Side | None = None,
    v_start: Side | None = None,
    v_end: Side | None = None,
    extension: Annotated[
        Literal["natural", "linear"], Doc("natural follows the curvature (may also shrink)")
    ] = "natural",
    copy: Annotated[bool, Doc("false: resize the sheet itself, if free-form")] = True,
) -> EnlargeData:
    """Make a face's whole surface larger or smaller, each side by a percentage of its u or v
    size. 10 at both ends: 1.2 times as long. The untrimmed surface is used, so holes and
    trims disappear. u and v are the face's own directions (nx_create_isoparametric_curves
    shows them). Needs the advanced freeform license. By a length or up to a face:
    nx_create_sheet_extension."""
    given = {"u_start": u_start, "u_end": u_end, "v_start": v_start, "v_end": v_end}
    grow = {n: float(percent or 0.0) if v is None else float(v) for n, v in given.items()}
    if not any(grow.values()):
        fail("NX_INVALID_ARGUMENT", "Give percent or a side, not zero", field="/percent")
    if extension == "linear" and min(grow.values()) < 0:
        fail("NX_INVALID_ARGUMENT", "A linear extension only grows: use natural to shrink",
             field="/extension")  # fmt: skip
    for k in ("u", "v"):
        if grow[f"{k}_start"] + grow[f"{k}_end"] <= -100:
            fail("NX_INVALID_ARGUMENT", f"Nothing would be left along {k}", field=f"/{k}_end"
                 if given[f"{k}_end"] is not None else "/percent")  # fmt: skip
    with tx.checks():
        target = select.one(tx, face, "face", field="/face")
        if not copy and not common.is_sheet(target.GetBody()):
            fail(
                "NX_WRONG_GEOMETRY",
                "Only a sheet can be resized itself; this face bounds a solid",
                field="/copy",
                hint="Send copy true for a new sheet from the face",
            )
        if not copy and select.face_data(tx, target)[0] != FACE_BSURFACE:
            fail(
                "NX_WRONG_GEOMETRY",
                "NX resizes only a free-form (B-surface) sheet itself, not a planar or swept one",
                field="/copy",
                hint="Send copy true for a new, larger sheet",
            )
        area_before = measure.area(tx, [target])
        inside = facts.face_point(tx, target)
        rectangle = _rectangle(tx, target, area_before)
    F = tx.nx.Features.EnlargeBuilder
    with (
        common.licensed(tx, ADVANCED),
        builders.build(tx, tx.part.Features.CreateEnlargeBuilder, None) as b,
    ):
        b.Face.Value = target
        b.IsCopy = bool(copy)
        b.ExtensionType = getattr(F.ExtensionTypes, extension.capitalize())
        sides = {n: getattr(b.ResizeParameters, m) for n, m in MEMBERS.items()}
        for side in sides.values():
            side.IsPercentUsed = True
        start = {n: float(expr.value(tx, side.Expression)) for n, side in sides.items()}
        for n, value in _values(start, grow).items():
            expr.drive(sides[n].Expression, value)
        feature = b.commit()
    bodies = common.feature_bodies(feature)
    out = common.result_of(tx, feature, bodies)
    kbodies.expect_sound(tx, bodies)
    readback.expect(out["sheet"], "sheet", "NX built a solid, not a sheet")
    limit = cc.gap_tolerance(tx, inside)
    if min(grow.values()) >= 0:
        readback.expect(out["area"] > area_before * (1 + 1e-9), "area", "The surface did not grow",
                        area=out["area"], area_before=area_before)  # fmt: skip
        gap = min(curve.point_distance(tx, x, inside)[0] for x in bodies)
        readback.expect(gap <= limit, "surface", "The result leaves the face's surface", gap=gap)
    expected = None
    if rectangle:
        expected = area_before
        for k in ("u", "v"):
            expected *= 1 + (grow[f"{k}_start"] + grow[f"{k}_end"]) / 100
        if max(grow.values()) <= 0:
            readback.expect(out["area"] < area_before, "area", "The surface did not shrink",
                            area=out["area"], area_before=area_before)  # fmt: skip
        if abs(out["area"] - expected) > 0.01 * expected:
            tx.warn("NX_NOTE", f"The area is {out['area']:.6g}, not the {expected:.6g} of the "
                    "face's own sides: NX resized the untrimmed plane, or the plane's u and v "
                    "do not run along the sides")  # fmt: skip
    elif max(grow.values()) <= 0 and out["area"] >= area_before * (1 - 1e-9):
        tx.warn("NX_NOTE", f"The area is {out['area']:.6g}, not below the face's "
                f"{area_before:.6g}: the face is trimmed and NX resized its whole surface, or NX "
                "changed nothing")  # fmt: skip
    return {**out, "area_before": area_before, "expected_area": expected, "percentages": grow}
