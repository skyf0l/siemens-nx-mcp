"""``nx_get_flat_pattern`` and ``nx_edit_flat_pattern``: what a Flat Pattern holds (blank size,
area, cut length, piercings, bend lines) and how its curves are treated.

Found on NX 2406:

- ``FlatPattern.GetExteriorCurves``, ``GetInteriorCutoutCurves``, ``GetHoleFeatureCurves``...
  return ``ObjectDataEdge``/``ObjectDataFace`` rows whose ``FlatPatternObject`` is the curve;
  bend centre lines also name the bend face (``FormedBodyObject``). All cutout curves come in
  one list ("loops for separate interior cutouts are not distinguished"), so the loops are
  chained here by their end points; open chains are no cut. These getters need ``nx_sheet_metal``.
- The curves lie in absolute coordinates with the X-axis edge along X (found live, see
  ``features._flat_extents``).
- ``FlatPatternBuilder`` keeps an inner and an outer corner treatment and a hole treatment,
  each with ``UseGlobal`` (the part's flat pattern preferences): a given treatment turns it
  off. ``BendDirectionUpText`` applies at creation only, so it is not offered.
- An edit must not set the application context ("Application context of a feature cannot be
  modified during edit").
- The builder commits with no drawing sheet shown, as a new Flat Pattern does.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Length, Offset, PageLimit, Range, RefTo, forbid_extra
from nx_mcp.domains.sheet_metal import building, common, features
from nx_mcp.domains.sheet_metal.export import flat_pattern_feature
from nx_mcp.kit import (
    builders,
    curve,
    drawing,
    expr,
    geom,
    licenses,
    measure,
    model,
    parts,
    readback,
    result,
    units,
)

KINDS = {
    "exterior": "GetExteriorCurves",
    "cutout": "GetInteriorCutoutCurves",
    "hole_feature": "GetHoleFeatureCurves",
    "interior_feature": "GetInteriorFeatureCurves",
    "bend_up": "GetBendUpCenterLines",
    "bend_down": "GetBendDownCenterLines",
    "bend_tangent": "GetBendTangentLines",
    "inner_mold": "GetInnerMoldLines",
    "outer_mold": "GetOuterMoldLines",
}
FlatPatternArg = Annotated[str, RefTo("feature", doc="Ref f:N: Flat Pattern")]


class BendLine(TypedDict):
    curve: result.Row
    face: result.Row | None
    direction: str
    start: list[float]
    end: list[float]
    length: float


class FlatPatternData(TypedDict):
    flat_pattern: result.Row
    formed_body: result.Row | None
    size: Annotated[list[float], Doc("Blank [along the X-axis edge, across]")]
    area: Annotated[float | None, Doc("One side of the blank, cutouts taken off")]
    thickness: float | None
    exterior_length: float
    cutout_length: float
    cut_length: Annotated[float, Doc("Exterior plus cutouts")]
    cutouts: Annotated[int, Doc("Closed cutout loops")]
    pierces: Annotated[int, Doc("Closed loops to cut, the exterior included")]
    curve_counts: dict[str, int]
    items: list[BendLine]
    page: dict[str, Any]


def rows_of(feature, kind) -> list:
    """The rows of one kind whose curve NX still has."""
    rows = getattr(feature, KINDS[kind])()
    return [r for r in rows or () if getattr(r, "FlatPatternObject", None) is not None]


def curves_of(feature, *kinds) -> list:
    """The distinct curves of ``kinds`` (a hole may be listed as a cutout too)."""
    found: dict[int, Any] = {}
    for kind in kinds:
        for row in rows_of(feature, kind):
            found.setdefault(int(row.FlatPatternObject.Tag), row.FlatPatternObject)
    return list(found.values())


def chains(ends, limit) -> list[tuple[list[int], bool]]:
    """``[(indices, closed)]``: the connected chains ``[(start, end)]`` make when ends within
    ``limit`` meet; closed when every end meets another one."""
    parent = list(range(len(ends)))
    met: set[tuple[int, int]] = set()  # (curve, its end 0 or 1)

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    cell = 10.0 * limit
    grid: dict[tuple[int, int, int], list[tuple[int, int, list[float]]]] = {}
    for i, pair in enumerate(ends):
        for side, p in enumerate(pair):
            x, y, z = (int(v // cell) for v in p)
            for key in (
                (a, b, c) for a in (x - 1, x, x + 1) for b in (y - 1, y, y + 1)
                for c in (z - 1, z, z + 1)
            ):  # fmt: skip
                for j, other, q in grid.get(key, ()):
                    if geom.dist(p, q) <= limit:
                        parent[root(i)] = root(j)
                        met |= {(i, side), (j, other)}
            grid.setdefault((x, y, z), []).append((i, side, p))
    groups: dict[int, list[int]] = {}
    for i in range(len(ends)):
        groups.setdefault(root(i), []).append(i)
    return [(g, all((i, side) in met for i in g for side in (0, 1))) for g in groups.values()]


def flat_body(tx, feature):
    """One of the two flat bodies of a Flat Pattern feature, or None."""
    for body in tx.part.Bodies:
        if common.is_sheet_metal(tx, body) and common.is_flat_pattern(body):
            owner = common.flat_pattern_of(tx, body)
            if owner is not None and int(owner.Tag) == int(feature.Tag):
                return body
    return None


@tool(
    switch="work",  # like the other sheet-metal reads: NX answers in the work part's units
    effect="read",
    label="Get flat pattern",
    summary="Flat pattern data of {flat_pattern}",
    keywords=(
        "blank size",
        "cut length",
        "laser cutting time",
        "piercings",
        "bend lines",
        "developed size",
        "sheet metal quote",
    ),  # fmt: skip
    requires=("work_part",),
    cost="heavy",
    example={"flat_pattern": "f:12"},
)
def nx_get_flat_pattern(
    tx: Tx,
    *,
    flat_pattern: FlatPatternArg,
    offset: Offset = 0,
    limit: PageLimit = 50,
) -> FlatPatternData:
    """Read the blank of a Flat Pattern: size, area, cut length, pierce count and bend lines.
    items: the up and down bend centre lines (tangent ones only in curve_counts), bend face and ends in the flat
    pattern's coordinates. Angles, radii and allowances: nx_get_bend_list; the outline as a
    file: nx_export_flat_pattern."""
    with tx.checks():
        feature = flat_pattern_feature(tx, flat_pattern)
    with licenses.attempt(tx, building.SHEET_METAL):
        counts = {kind: len(rows_of(feature, kind)) for kind in KINDS}
        exterior = curves_of(feature, "exterior")
        inside = curves_of(feature, "cutout", "hole_feature")
        lines = [(side, r) for side in ("up", "down") for r in rows_of(feature, f"bend_{side}")]
    if not exterior:
        fail("NX_INCOMPLETE_RESULT", "NX lists no exterior curves of this Flat Pattern",
             hint="Update the part (nx_check_model) and try again")  # fmt: skip
    size = features._flat_extents(tx, exterior, None)[:2]
    near = 10.0 * units.part_tolerance(tx)
    outline = len(chains([curve.ends(tx, c) for c in exterior], near))
    found = chains([curve.ends(tx, c) for c in inside], near)
    cutouts = [group for group, closed in found if closed]
    if len(cutouts) < len(found):  # a center mark is two crossing lines, not a cut
        tx.warn("NX_NOTE", f"{len(found) - len(cutouts)} open chain(s) inside the blank, such as "
                "center marks, are not counted as cutouts, pierces or cut length")  # fmt: skip
        inside = [inside[i] for group in cutouts for i in group]
    tx.checkpoint()
    outer, inner = measure.length(tx, exterior), measure.length(tx, inside)
    flat = flat_body(tx, feature)
    thickness = common.thickness(tx, flat) if flat is not None else None
    area = measure.volume(tx, flat) / thickness if thickness else None
    formed = common.formed_body(feature)
    selected, page = result.page(lines, offset, limit)
    items: list[BendLine] = []
    for side, row in selected:
        line = row.FlatPatternObject
        start, end = curve.ends(tx, line)
        face = getattr(row, "FormedBodyObject", None)
        items.append(
            {
                "curve": tx.ref(line, "curve"),
                "face": tx.ref(face, "face") if face is not None else None,
                "direction": side,
                "start": result.denoise(start, max(size)),
                "end": result.denoise(end, max(size)),
                "length": geom.dist(start, end),
            }
        )
    return {
        "flat_pattern": tx.ref(feature, "feature"),
        "formed_body": tx.ref(formed, "body") if formed is not None else None,
        "size": size,
        "area": area,
        "thickness": thickness,
        "exterior_length": outer,
        "cutout_length": inner,
        "cut_length": outer + inner,
        "cutouts": len(cutouts),
        "pierces": outline + len(cutouts),
        "curve_counts": counts,
        "items": items,
        "page": page,
    }


# ---------------------------------------------------------------------------
# Edit

CORNERS = {"none": "None", "chamfer": "Chamfer", "radius": "Radius"}
HOLES = {"none": "None", "center_mark": "Centermark", "hole_and_center_mark": "HoleAndCentermark"}


Size = Annotated[Length, Range(gt=0)]


class _Corner(TypedDict):
    type: Literal["none", "chamfer", "radius"]


class Corner(_Corner, total=False):
    size: Size


class _Hole(TypedDict):
    type: Literal["none", "center_mark", "hole_and_center_mark"]


class Hole(_Hole, total=False):
    diameter: Size


forbid_extra(Corner)
forbid_extra(Hole)


class EditData(TypedDict):
    feature: result.Row
    outer_corners: dict[str, Any]
    inner_corners: dict[str, Any]
    holes: dict[str, Any]
    interior_features: bool
    exterior_length_before: float
    exterior_length: float


def _checked(value, name, size):
    """A treatment with a type and the size that type needs."""
    if value is None:
        return
    if value["type"] == "none" and size in value:
        fail("NX_INVALID_ARGUMENT", f"{name} type none has no {size}", field=f"/{name}/{size}")
    if value["type"] != "none" and size not in value:
        fail("NX_INVALID_ARGUMENT", f"{name} type {value['type']} needs {size}",
             field=f"/{name}/{size}")  # fmt: skip


def _corner(tx, treatment, value):
    treatment.UseGlobal = False
    treatment.TreatmentType = building.enum(
        tx, "CornerTreatmentBuilderCornerTreatmentType", CORNERS[value["type"]]
    )
    if "size" in value:
        expr.drive(treatment.Value, value["size"])


def _named(tx, value, enum_type, names) -> str:
    """The tool's name of a native treatment type."""
    for name, member in names.items():
        if value == building.enum(tx, enum_type, member):
            return name
    return str(value)


def settings(tx, feature) -> dict[str, Any]:
    """The treatments a Flat Pattern feature has now, read through its builder."""
    with builders.build(tx, common.manager(tx).CreateFlatPatternBuilder, feature) as b:
        out: dict[str, Any] = {}
        for name, node in (
            ("outer_corners", b.OuterCornerTreatment),
            ("inner_corners", b.InnerCornerTreatment),
        ):
            kind = _named(tx, node.TreatmentType, "CornerTreatmentBuilderCornerTreatmentType",
                          CORNERS)  # fmt: skip
            out[name] = {
                "type": kind,
                "size": expr.value_or_none(tx, node.Value) if kind != "none" else None,
                "from_preferences": bool(node.UseGlobal),
            }
        hole = b.HoleTreatment
        kind = _named(tx, hole.Treatment, "HoleTreatmentBuilderTreatmentType", HOLES)
        out["holes"] = {
            "type": kind,
            "diameter": expr.value_or_none(tx, hole.Diameter) if kind != "none" else None,
            "from_preferences": bool(hole.UseGlobal),
        }
        out["interior_features"] = bool(b.ShowInteriorFeatureCurves)
    return out


@tool(
    effect="model",
    label="Edit flat pattern",
    summary="Edit {flat_pattern}",
    keywords=(
        "corner treatment",
        "flat pattern corners",
        "hole treatment",
        "center mark",
        "interior feature curves",
        "laser corner radius",
    ),
    requires=("work_part", "no_active_sketch", "application:sheet_metal"),
    cost="heavy",
    example={"flat_pattern": "f:12", "outer_corners": {"type": "radius", "size": 0.5}},
)
def nx_edit_flat_pattern(
    tx: Tx,
    *,
    flat_pattern: FlatPatternArg,
    outer_corners: Annotated[Corner, Doc("Convex")] | None = None,
    inner_corners: Annotated[Corner, Doc("Concave")] | None = None,
    holes: Annotated[Hole, Doc("Hole marks")] | None = None,
    interior_features: Annotated[bool, Doc("Dimples, louvers, beads")] | None = None,
) -> EditData:
    """Change how a Flat Pattern draws corners, small holes and interior features.
    Only the flat pattern's curves and its DXF change, not the part."""
    _checked(outer_corners, "outer_corners", "size")
    _checked(inner_corners, "inner_corners", "size")
    _checked(holes, "holes", "diameter")
    if all(v is None for v in (outer_corners, inner_corners, holes, interior_features)):
        fail("NX_INVALID_ARGUMENT", "Give at least one change", field="/outer_corners")
    with tx.checks():
        feature = flat_pattern_feature(tx, flat_pattern)
        manager = common.manager(tx)
    with licenses.attempt(tx, building.SHEET_METAL):
        outline = curves_of(feature, "exterior")
        before, held = measure.length(tx, outline), settings(tx, feature)
        half = min(features._flat_extents(tx, outline, None, reported=False)[:2]) / 2.0
        with (
            drawing.in_modeling(tx),
            parts.keeping_application(tx),
            builders.build(tx, manager.CreateFlatPatternBuilder, feature) as b,
        ):
            # No SetApplicationContext: NX refuses it on a feature that exists.
            if outer_corners is not None:
                _corner(tx, b.OuterCornerTreatment, outer_corners)
            if inner_corners is not None:
                _corner(tx, b.InnerCornerTreatment, inner_corners)
            if holes is not None:
                hole = b.HoleTreatment
                hole.UseGlobal = False
                hole.Treatment = building.enum(
                    tx, "HoleTreatmentBuilderTreatmentType", HOLES[holes["type"]]
                )
                if "diameter" in holes:
                    expr.drive(hole.Diameter, holes["diameter"])
            if interior_features is not None:
                b.ShowInteriorFeatureCurves = interior_features
            feature = b.commit(validate=True)
        model.update(tx)
        now = settings(tx, feature)
        after = measure.length(tx, curves_of(feature, "exterior"))
    treatments: tuple[tuple[str, Any, str], ...] = (
        ("outer_corners", outer_corners, "size"),
        ("inner_corners", inner_corners, "size"),
        ("holes", holes, "diameter"),
    )
    for name, wanted, size in treatments:
        if wanted is None:
            continue
        got = now[name]
        readback.expect(got["type"] == wanted["type"] and not got["from_preferences"], name,
                        f"NX kept {name} {got['type']}")  # fmt: skip
        if size in wanted:
            readback.expect(got[size] is not None, name, f"NX returned no {size} of {name}")
            readback.expect_close(got[size], float(wanted[size]), name)
    for name, corner in (("outer_corners", outer_corners), ("inner_corners", inner_corners)):
        if corner is not None and float(corner.get("size", 0.0)) > half:
            tx.warn("NX_NOTE", f"{name} size {float(corner['size']):g} is more than half the "
                    f"blank's shorter side ({2 * half:g}): NX cuts such corners down without "
                    "saying so")  # fmt: skip
    if now == held:
        tx.warn("NX_NO_EFFECT", "The flat pattern had these treatments already")
    if interior_features is not None:
        readback.expect(now["interior_features"] == interior_features, "interior_features")
    return {
        "feature": tx.ref(feature, "feature"),
        **now,  # type: ignore[typeddict-item]
        "exterior_length_before": before,
        "exterior_length": after,
    }
